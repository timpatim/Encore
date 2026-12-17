"""Unit tests for refactored server routing, engine mixins, atomic writes, caches, and plan_core helpers."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from encore import engine as engine_mod, latents, plan_core, projects, server, takes  # noqa: E402


class _FakeWatch:
    def public(self):
        return {"ok": False, "epoch": 0, "for_s": 0}

    def check_now(self):
        pass


class _StubStudio:
    def __init__(self, root: Path, cfg_path: Path):
        self._root = root
        self.config_path = cfg_path
        self.config = {"projects_root": str(root), "comfy_url": "http://127.0.0.1:1", "theme": "dark"}
        self.host = "127.0.0.1"
        self.watch = _FakeWatch()
        self.engine = engine_mod.Engine(self)

    @property
    def root(self):
        return self._root

    @property
    def defaults_path(self):
        return self.config_path.parent / "defaults.json"

    def public_config(self):
        return dict(self.config, studio_version=projects.STUDIO_VERSION)


class TestAtomicAndCache(unittest.TestCase):
    def test_atomic_writes_and_threaded_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sub" / "data.json"
            takes.write_json_atomic(p, {"hello": "éàü"}, indent=2, trailing_newline=True)
            self.assertTrue(p.is_file())
            self.assertFalse(p.with_name("data.json.tmp").exists())
            self.assertEqual(json.loads(takes.read_text_cached(p)), {"hello": "éàü"})

            errors = []

            def worker(i):
                try:
                    for _ in range(20):
                        sha = takes.file_sha(p)
                        txt = takes.read_text_cached(p)
                        assert len(sha) == 64
                        assert "hello" in txt
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])

    def test_check_av_releases_file_handle(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Path(tmp) / "sample.safetensors"
            latents.write_safetensors(
                st,
                {"video": ("F16", [1, 1, 1, 1, 1], b"\x00\x00"), "audio": ("F32", [1, 1, 1], b"\x00\x00\x00\x00")},
            )
            header = latents.check_av(st)
            self.assertIn("video", header)
            st.unlink()  # fails on Windows if check_av leaked an open file handle
            self.assertFalse(st.exists())


class TestServerRoutingAndSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.studio = _StubStudio(base / "projects", base / "config.json")
        self.studio.root.mkdir(parents=True, exist_ok=True)
        handler = server.make_handler(self.studio)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            hdrs = dict(headers or {})
            data = json.dumps(body).encode("utf-8") if body is not None else None
            if data is not None and "Content-Type" not in hdrs:
                hdrs["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def test_ping_csrf_and_project_routes(self):
        status, data = self._req("GET", "/api/ping")
        self.assertEqual(status, 200)
        self.assertEqual(data["version"], projects.STUDIO_VERSION)

        # CSRF protection: POST without X-Encore: 1 must be refused
        status, _ = self._req("POST", "/api/projects", {"name": "demo", "mode": "free"})
        self.assertEqual(status, 403)

        # Bad Origin must be refused
        status, _ = self._req(
            "POST",
            "/api/projects",
            {"name": "demo", "mode": "free"},
            headers={"X-Encore": "1", "Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)

        # Valid project creation + read + plan + 404
        status, created = self._req(
            "POST", "/api/projects", {"name": "demo", "mode": "free"}, headers={"X-Encore": "1"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(created["name"], "demo")

        status, proj = self._req("GET", "/api/projects/demo")
        self.assertEqual(status, 200)
        self.assertEqual(proj["name"], "demo")

        status, plan = self._req("GET", "/api/projects/demo/plan")
        self.assertEqual(status, 200)
        self.assertEqual(plan["validation"]["errors"], [])

        status, _ = self._req("GET", "/api/projects/demo/nonexistent")
        self.assertEqual(status, 404)

        status, _ = self._req("GET", "/files/demo/%2e%2e/%2e%2e/secret.txt")
        self.assertEqual(status, 400)


class TestEngineAndPlanCore(unittest.TestCase):
    def test_engine_helpers_and_queue_grouping(self):
        self.assertEqual(engine_mod._ranges([1, 2, 3, 5]), "1 to 3, 5")
        self.assertEqual(engine_mod._branch({}), "b1")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            st = _StubStudio(base / "projects", base / "config.json")
            st.root.mkdir(parents=True, exist_ok=True)
            projects.create_project(st.root, "p1", "free")
            e = st.engine
            j1 = {"id": "j1", "project": "p1", "kind": "clip", "clip": 1, "status": "queued", "created": 1.0}
            j2 = {"id": "j2", "project": "p1", "kind": "clip", "clip": 2, "parentJob": "j1", "status": "queued", "created": 2.0}
            with e.lock:
                e.jobs["j1"] = j1
                e.jobs["j2"] = j2
                e._enqueue(j1)
                e._enqueue(j2)
                self.assertEqual(e._dependents("j1"), ["j2"])
                self.assertEqual(e._groups(), [("j1", ["j1", "j2"])])
                e._fail(j1, "boom")
                self.assertEqual(j2["status"], "error")
                self.assertEqual(e.order, [])

    def test_plan_core_validation_and_compose(self):
        plan = projects.skeleton_plan("demo", "free")
        plan["files"] = {"hero_img": {"kind": "image", "file": "refs/images/hero.png"}}
        plan["subjects"] = {"hero": {"kind": "person", "description": "a hero", "pictures": [{"file": "hero_img"}]}}
        plan["clips"][0]["summary"] = "@hero walks in."
        plan["clips"][0]["description"] = "[Shot 1] @hero (S1) says <d>[English] Hi!</d>"
        plan["clips"][0]["dialogue"] = [{"speaker": "hero", "text": "Hi!", "language": "English"}]
        errors, warnings = plan_core.validate(plan)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

        # Missing paired width/height and invalid version rejected
        bad = dict(plan, version=99, width=512)
        errors, _ = plan_core.validate(bad)
        self.assertTrue(any("'version'" in e for e in errors))
        self.assertTrue(any("'width' and 'height'" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
