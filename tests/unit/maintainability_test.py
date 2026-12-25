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

    def test_compose_launch_plan_cut_predecessor(self):
        from encore import plans
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            studio = _StubStudio(base / "projects", base / "config.json")
            studio.root.mkdir(parents=True, exist_ok=True)
            projects.create_project(studio.root, "cutdemo", "free")
            path = projects.project_dir(studio.root, "cutdemo")
            plan = {
                "version": 8, "mode": "free", "files": {}, "subjects": {},
                "clips": [
                    {"name": "c1", "frames": 107, "continue": False, "description": "One."},
                    {"name": "c2", "frames": 107, "continue": False, "description": "Two (new scene)."},
                    {"name": "c3", "frames": 102, "continue": True, "description": "Three (continues)."},
                ],
            }
            projects.save_plan(studio.root, "cutdemo", plan, "b1")

            def mk_take(clip, tid, pred, cont, line=False):
                lat, meta, _mp4 = takes.take_files(path, clip, tid)
                meta.parent.mkdir(parents=True, exist_ok=True)
                latents.write_safetensors(lat, {"video": ("F32", [1, 1, 2, 1, 1], b"\x00" * 8)})
                entry = dict(plan["clips"][clip - 1], **{"continue": cont})
                rec = {
                    "id": tid, "clip": clip, "seed": 1, "frames": entry["frames"],
                    "width": 960, "height": 544, "saved_at": 1.0,
                    "parent": pred if cont else None,
                    "studio": {
                        "branch": "b1", "predecessor": pred, "portion": {"clip": entry},
                        **({"line": True} if line else {}),
                    },
                }
                takes.write_json_atomic(meta, rec)

            mk_take(1, "s1_aaaa1111", None, False, line=True)
            mk_take(1, "s1_bbbb2222", None, False)
            mk_take(2, "s2_cccc3333", "s1_aaaa1111", False, line=True)
            mk_take(2, "s2_dddd4444", None, False)
            mk_take(3, "s3_eeee5555", "s2_cccc3333", True, line=True)

            known = plans.records_by_id(path)
            # Selection saved on disk points to s1_aaaa1111, while user forks s2_cccc3333 with after=s1_bbbb2222
            takes.write_selection(path, {"branch": "b1", 1: "s1_aaaa1111", 2: "s2_cccc3333"})
            comp, _norm, _ent = studio.engine._compose_launch_plan(
                path, "cutdemo", 2, "s1_bbbb2222", "s2_cccc3333", None, "b1", None, False, known, {}
            )
            self.assertEqual(len(comp["clips"]), 3)

            # Reverse: selection on disk points to s1_bbbb2222, while user forks s2_cccc3333 with after=s1_aaaa1111
            takes.write_selection(path, {"branch": "b1", 1: "s1_bbbb2222", 2: "s2_cccc3333"})
            comp2, _norm, _ent = studio.engine._compose_launch_plan(
                path, "cutdemo", 2, "s1_aaaa1111", "s2_cccc3333", None, "b1", None, False, known, {}
            )
            self.assertEqual(len(comp2["clips"]), 3)

            # Standalone cut take (after=None) when clip 1 already exists on master line
            comp3, _norm, _ent = studio.engine._compose_launch_plan(
                path, "cutdemo", 2, None, "s2_dddd4444", None, "b1", None, False, known, {}
            )
            self.assertEqual(len(comp3["clips"]), 3)

            # Invalid: continuation clip 3 (s3_eeee5555 -> s2_cccc3333) forked with mismatched after=s2_dddd4444 must still fail
            with self.assertRaises(projects.StudioError):
                studio.engine._compose_launch_plan(
                    path, "cutdemo", 3, "s2_dddd4444", "s3_eeee5555", None, "b1", None, False, known, {}
                )

    def test_branch_generation_settings_and_migration(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            projects.create_project(root, "branchgen", "free")
            path = projects.project_dir(root, "branchgen")

            # New project stores diffusion model, LoRAs and sampling on the branch, not in project settings
            pr = projects.read_project(root, "branchgen")
            self.assertNotIn("unet_name", pr["settings"])
            self.assertNotIn("loras", pr["settings"])
            self.assertNotIn("sampler_name", pr["settings"])
            self.assertIn("clip_name", pr["settings"])
            self.assertIn("video_vae", pr["settings"])
            b1 = pr["branches"][0]
            self.assertEqual(b1["unet_name"], projects.DEFAULT_SETTINGS["unet_name"])
            self.assertEqual(b1["steps"], projects.DEFAULT_SETTINGS["steps"])
            self.assertEqual(len(b1["loras"]), 1)

            # Updating b1 model/LoRAs/sampling is independent of b2; duplicating copies from source
            projects.update_branch(root, "branchgen", "b1", {
                "unet_name": "model_a.safetensors",
                "sampler_name": "euler",
                "scheduler": "karras",
                "steps": 6,
                "loras": [{"name": "a.safetensors", "strength": 0.8, "enabled": True}],
            })
            b2 = projects.create_branch(root, "branchgen", source="b1")["branch"]
            self.assertEqual(b2["unet_name"], "model_a.safetensors")
            self.assertEqual(b2["sampler_name"], "euler")
            self.assertEqual(b2["steps"], 6)
            self.assertEqual(b2["loras"], [{"name": "a.safetensors", "strength": 0.8, "enabled": True}])

            projects.update_branch(root, "branchgen", b2["id"], {
                "unet_name": "model_b.safetensors",
                "steps": 12,
                "loras": [{"name": "a.safetensors", "strength": 0.8, "enabled": False}, {"name": "b.safetensors", "strength": 0.5, "enabled": True}],
            })
            pr2 = projects.read_project(root, "branchgen")
            self.assertEqual(projects.find_branch(pr2["branches"], "b1")["unet_name"], "model_a.safetensors")
            self.assertEqual(projects.find_branch(pr2["branches"], b2["id"])["unet_name"], "model_b.safetensors")

            # _build_launch_settings uses branch model/sampling and lets take_loras replace the full stack
            eff, raw_l, *_rest = engine_mod.Engine._build_launch_settings(
                pr2["settings"], projects.find_branch(pr2["branches"], b2["id"]), None, None
            )
            self.assertEqual(eff["unet_name"], "model_b.safetensors")
            self.assertEqual(eff["steps"], 12)
            self.assertEqual([l["name"] for l in eff["loras"]], ["b.safetensors"])
            self.assertEqual(len(raw_l), 2)

            eff_ov, *_ = engine_mod.Engine._build_launch_settings(
                pr2["settings"], projects.find_branch(pr2["branches"], b2["id"]),
                [{"name": "a.safetensors", "strength": 1.0, "enabled": True}], None,
            )
            self.assertEqual([l["name"] for l in eff_ov["loras"]], ["a.safetensors"])

            # Legacy pre-0.74 project.json migration: project settings + branch extra LoRAs merge cleanly onto branch
            meta = json.loads((path / "project.json").read_text(encoding="utf-8"))
            meta["settings"] = dict(projects.DEFAULT_SETTINGS, unet_name="legacy_unet.safetensors", steps=9,
                                    loras=[{"name": "base.safetensors", "strength": 1.0, "enabled": True},
                                           {"name": "off.safetensors", "strength": 0.5, "enabled": False}])
            for br in meta["branches"]:
                for k in projects.BRANCH_GEN_KEYS:
                    br.pop(k, None)
            meta["branches"][0]["loras"] = [{"name": "extra.safetensors", "strength": 0.7}]
            (path / "project.json").write_text(json.dumps(meta), encoding="utf-8")

            migrated = projects.read_project(root, "branchgen")
            mb1 = migrated["branches"][0]
            self.assertEqual(mb1["unet_name"], "legacy_unet.safetensors")
            self.assertEqual(mb1["steps"], 9)
            self.assertEqual(
                [(l["name"], l["strength"], l["enabled"]) for l in mb1["loras"]],
                [("base.safetensors", 1.0, True), ("off.safetensors", 0.5, False), ("extra.safetensors", 0.7, True)],
            )
            # Saving project settings afterwards preserves migrated branch generation settings on disk
            projects.save_settings(root, "branchgen", dict(migrated["settings"], crf=16))
            reloaded = projects.read_project(root, "branchgen")
            self.assertEqual(reloaded["settings"]["crf"], 16)
            self.assertEqual(reloaded["branches"][0]["unet_name"], "legacy_unet.safetensors")
            self.assertEqual(reloaded["branches"][0]["steps"], 9)

    def test_smart_eta_mp_sampler_steps_and_draft_upscale(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "config.json"
            cfg.write_text("{}", encoding="utf-8")
            eng = engine_mod.Engine(_StubStudio(root, cfg))

            # Seed 15 runs at 0.6 MP (step=0.10 s/step/unit) and 2 runs at 0.98 MP (step=0.22 s/step/unit)
            t0 = 1000.0
            for _ in range(15):
                eng._record_timing({
                    "kind": "clip", "units": 60.0, "mp": 0.6, "steps": 8, "sampler": "euler", "attention": "sage",
                    "t_start": t0, "t_sample": t0 + 10.0, "t_sample_end": t0 + 10.0 + 0.10 * 60.0 * 8,
                    "ended": t0 + 10.0 + 0.10 * 60.0 * 8 + 0.05 * 60.0,
                })
            for _ in range(2):
                eng._record_timing({
                    "kind": "clip", "units": 100.0, "mp": 0.98, "steps": 8, "sampler": "euler", "attention": "sage",
                    "t_start": t0, "t_sample": t0 + 10.0, "t_sample_end": t0 + 10.0 + 0.22 * 100.0 * 8,
                    "ended": t0 + 10.0 + 0.22 * 100.0 * 8 + 0.08 * 100.0,
                })

            # Estimating a 4-step draft-upscale at 0.98 MP uses the 0.98 MP step rate (0.22), NOT the 15x 0.6 MP median (0.10)!
            est_du = eng._total_estimate({
                "kind": "clip", "units": 100.0, "mp": 0.98, "steps": 4, "sampler": "euler", "attention": "sage",
                "draft_upscale": True,
            })
            # Expected: prep=10 + step=0.22*100*4 (=88) + post=0.08*100 (=8) = 106s
            self.assertAlmostEqual(est_du, 106.0, places=2)

            # Different sampler (2nd-order res_2s at 2x cost) is separated from euler
            for _ in range(2):
                eng._record_timing({
                    "kind": "clip", "units": 100.0, "mp": 0.98, "steps": 8, "sampler": "res_2s", "attention": "sage",
                    "t_start": t0, "t_sample": t0 + 10.0, "t_sample_end": t0 + 10.0 + 0.44 * 100.0 * 8,
                    "ended": t0 + 10.0 + 0.44 * 100.0 * 8 + 0.08 * 100.0,
                })
            est_res2s = eng._total_estimate({
                "kind": "clip", "units": 100.0, "mp": 0.98, "steps": 4, "sampler": "res_2s", "attention": "sage",
            })
            self.assertAlmostEqual(est_res2s, 10.0 + 0.44 * 100.0 * 4 + 8.0, places=2)

            # Unseen resolution (1.5 MP) extrapolates super-linearly above the 0.98 MP step rate (0.22)
            _p, step_15, _po = eng._clip_metrics({"mp": 1.5, "sampler": "euler", "attention": "sage"})
            self.assertGreater(step_15, 0.25)

            # Live node 75 progress tracking for draft_upscale switches _remaining to real measured speed
            du_job = {
                "id": "j_du", "prompt_id": "p_du", "project": "demo", "kind": "clip", "status": "running",
                "dispatched": True, "units": 100.0, "mp": 0.98, "steps": 4, "sampler": "euler", "attention": "sage",
                "draft_upscale": True, "t_start": 2000.0,
            }
            eng.jobs["j_du"] = du_job
            eng._on_event({"type": "executing", "data": {"prompt_id": "p_du", "node": "75"}})
            self.assertIn("t_sample", du_job)
            # Simulate 2/4 steps completed in 40s => 20s/step => 40s sampling + 8s post = ~48s left
            du_job["t_sample"] = 2010.0
            du_job["t_step"] = [2, 4, 2050.0]
            rem = eng._remaining(du_job, 2050.0)
            self.assertAlmostEqual(rem, 48.0, places=2)

            # Legacy timings.json entries (no mp/sampler/steps) still produce a valid fallback estimate
            eng._timings_cache = {"clip": [{"prep": 5.0, "step": 0.15, "post": 0.04}]}
            est_legacy = eng._total_estimate({"kind": "clip", "units": 50.0, "mp": 0.98, "steps": 8, "sampler": "euler"})
            self.assertAlmostEqual(est_legacy, 5.0 + 0.15 * 50.0 * 8 + 0.04 * 50.0, places=2)


if __name__ == "__main__":
    unittest.main()
