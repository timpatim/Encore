"""Unit tests for encore.merge (plan merge + launch-take plan import) and /merge-plan/* HTTP routes."""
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

from encore import engine as engine_mod, merge, plans, projects, server, takes  # noqa: E402


class _FakeWatch:
    def public(self):
        return {"ok": False, "epoch": 0, "for_s": 0}

    def check_now(self):
        pass


class _StubStudio:
    def __init__(self, root: Path, cfg_path: Path):
        self._root = root
        self.config_path = cfg_path
        self.config = {"projects_root": str(root), "comfy_url": "http://127.0.0.1:1", "theme": "dark", "language": "en"}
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


def _clip(name: str, frames: int, cont: bool, subject: str = "robot", extra: str = "") -> dict:
    return {
        "name": name,
        "frames": frames,
        "continue": cont,
        "summary": f"@{subject} moves in {name}.{extra}",
        "description": (
            f"Warm animated scene.\n[Shot 1] Wide shot of @{subject} in @beach during {name}. {extra}"
        ),
        "soundscape": "Soft breeze.",
        "music": "Beat-synced groove.",
    }


def _make_plan(clips: list, robot_desc: str = "the small orange robot", duration: float = 20.96) -> dict:
    return {
        "version": 8,
        "project": "robot",
        "mode": "music_video",
        "files": {
            "robot": {"kind": "image", "file": "refs/images/v20_robot.png"},
            "beach": {"kind": "image", "file": "refs/images/v20_beach.png"},
        },
        "subjects": {
            "robot": {"kind": "person", "description": robot_desc, "pictures": [{"file": "robot", "role": "body"}]},
            "beach": {"kind": "place", "description": "sunny beach", "pictures": [{"file": "beach", "role": ""}]},
        },
        "context_frames": 39,
        "song": {"file": "refs/songs/v20_song.wav", "duration_seconds": duration},
        "clips": clips,
    }


def _seed_take(project_dir: Path, clip_idx: int, take_id: str, clip_obj: dict, *,
               branch_id: str = "b1", raw_start: int = 0, parent: str | None = None, with_mp4: bool = True):
    st, meta, mp4 = takes.take_files(project_dir, clip_idx, take_id)
    st.parent.mkdir(parents=True, exist_ok=True)
    st.write_bytes(b"LATENT")
    if with_mp4:
        mp4.write_bytes(b"MP4")
    takes.write_json_atomic(meta, {
        "seed": 42,
        "frames": clip_obj["frames"],
        "saved_at": 1700000000 + clip_idx,
        "parent": parent,
        "studio": {
            "branch": branch_id,
            "context": 39,
            "line": True,
            "clip": clip_idx,
            "raw_start": raw_start,
            "portion": {"clip": clip_obj},
        },
    })


class TestMergeDomainAndRoutes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "projects"
        self.root.mkdir(parents=True, exist_ok=True)
        self.studio = _StubStudio(self.root, self.base / "config.json")
        self.handler = server.make_handler(self.studio)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            hdrs = {"X-Encore": "1"}
            if isinstance(body, (bytes, bytearray)):
                raw = bytes(body)
            elif body is not None:
                raw = json.dumps(body).encode("utf-8")
                hdrs["Content-Type"] = "application/json"
            else:
                raw = None
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_split_keep_takes_rename_subjects_and_apply_routes(self):
        self._req("POST", "/api/projects", {"name": "demo", "mode": "music_video"})
        p1 = _make_plan([
            _clip("intro", 175, False),
            _clip("middle", 175, False),
            _clip("outro", 158, False),
        ], duration=21.17)
        projects.import_plan(self.root, "demo", json.dumps(p1).encode("utf-8"), filename="v1.json")
        proj_dir = projects.project_dir(self.root, "demo")
        _seed_take(proj_dir, 1, "s1_00000001", p1["clips"][0], raw_start=0)
        _seed_take(proj_dir, 3, "s3_00000003", p1["clips"][2], raw_start=350)
        takes.save_selection(proj_dir, None, {"branch": "b1", 1: "s1_00000001", 3: "s3_00000003"}, fits=plans.fits_map(proj_dir))

        # Split middle (175f) into mid_a (90f, 17k+5) + mid_b (85f, 17k continue) AND change @robot description
        p2 = _make_plan([
            _clip("intro", 175, False),
            _clip("mid_a", 90, False, extra=" Part A."),
            _clip("mid_b", 85, True, extra=" Part B."),
            _clip("outro", 158, False),
        ], robot_desc="tall silver futuristic robot", duration=21.17)

        st, analysis = self._req("POST", "/api/projects/demo/merge-plan/analyze?branch=b1&filename=v2.json",
                                 json.dumps(p2).encode("utf-8"))
        self.assertEqual(st, 200)
        self.assertEqual([b["kind"] for b in analysis["blocks"]], ["same", "split", "same"])
        self.assertEqual(analysis["default_old_keep"], {"1": True, "3": True})

        clip_source = {"1": "old:1", "2": "new", "3": "new", "4": "old:3"}
        st, val = self._req("POST", "/api/projects/demo/merge-plan/validate", {
            "branch": "b1", "new_plan": p2, "blocks": analysis["blocks"],
            "old_keep": analysis["default_old_keep"], "clip_source": clip_source, "keep_media": True,
        })
        self.assertEqual(st, 200)
        self.assertEqual(val["blockers"], [])
        self.assertEqual(val["renamed_subjects"], {"robot": "robot_2"})

        st, applied = self._req("POST", "/api/projects/demo/merge-plan/apply", {
            "branch": "b1", "name": "v2 merged", "new_plan": p2, "blocks": analysis["blocks"],
            "old_keep": analysis["default_old_keep"], "clip_source": clip_source, "keep_media": True,
        })
        self.assertEqual(st, 200)
        self.assertEqual(applied["copied"], 2)
        self.assertEqual(applied["renamed_subjects"], {"robot": "robot_2"})

        b2 = applied["branch"]["id"]
        m2 = plans.master(proj_dir, b2)
        self.assertEqual([c["name"] for c in m2["clips"]], ["intro", "mid_a", "mid_b", "outro"])
        self.assertEqual(m2["subjects"]["robot"]["description"], "the small orange robot")
        self.assertEqual(m2["subjects"]["robot_2"]["description"], "tall silver futuristic robot")
        self.assertIn("@robot_2", m2["clips"][1]["summary"])
        self.assertIn("@robot", m2["clips"][0]["summary"])

        # Copied takes must live in clips 1 and 4 on the new branch
        listed = takes.list_takes(proj_dir)
        b2_c1 = [r for r in listed.get(1, []) if plans.branch_of(r) == b2]
        b2_c4 = [r for r in listed.get(4, []) if plans.branch_of(r) == b2]
        self.assertEqual(len(b2_c1), 1)
        self.assertEqual(len(b2_c4), 1)
        self.assertEqual(b2_c4[0]["studio"]["raw_start"], 350)

    def test_continuity_cascade_duration_mismatch_and_deletion_warning(self):
        self._req("POST", "/api/projects", {"name": "blk", "mode": "music_video"})
        p1 = _make_plan([
            _clip("c1", 175, False),
            _clip("c2", 170, True),
            _clip("c3", 158, False),
        ], duration=20.96)
        projects.import_plan(self.root, "blk", json.dumps(p1).encode("utf-8"), filename="v1.json")
        proj_dir = projects.project_dir(self.root, "blk")
        _seed_take(proj_dir, 1, "s1_00000001", p1["clips"][0], raw_start=0)
        _seed_take(proj_dir, 2, "s2_00000002", p1["clips"][1], raw_start=175, parent="s1_00000001")
        _seed_take(proj_dir, 3, "s3_00000003", p1["clips"][2], raw_start=345)

        # Replace c1 (not keeping c1), try keeping c2 -> continuity blocker; also drop c3 -> deletion warning
        p2 = _make_plan([
            _clip("c1_new", 175, False),
            _clip("c2", 170, True),
        ], duration=20.96)
        analysis = merge.analyze(self.root, "blk", "b1", json.dumps(p2).encode("utf-8"), "v2.json")
        _, blockers, warnings, _ = merge.validate_merge(
            proj_dir, "b1", p2, analysis["blocks"], {"2": True}, {"1": "new", "2": "old:2"}, keep_media=True
        )
        self.assertTrue(any(b["kind"] == "continuity" and b["old_clip"] == 2 for b in blockers), blockers)
        self.assertTrue(any("1" in w and "1" in w for w in warnings), warnings)

        # Musical duration mismatch before kept clip 3: c2 shrinks from 170 to 153 -> delta -17
        p3 = _make_plan([
            _clip("c1", 175, False),
            _clip("c2", 153, False),
            _clip("c3", 158, False),
        ], duration=20.96)
        analysis3 = merge.analyze(self.root, "blk", "b1", json.dumps(p3).encode("utf-8"), "v3.json")
        _, blockers3, _, _ = merge.validate_merge(
            proj_dir, "b1", p3, analysis3["blocks"], {"1": True, "3": True}, {"1": "old:1", "2": "new", "3": "old:3"}
        )
        dur_blockers = [b for b in blockers3 if b["kind"] == "duration"]
        self.assertEqual(len(dur_blockers), 1)
        self.assertEqual(dur_blockers[0]["delta"], -17)

    def test_launch_clip_import_matching_blocker_and_adapt(self):
        self._req("POST", "/api/projects", {"name": "lnch", "mode": "music_video"})
        p1 = _make_plan([
            _clip("intro", 175, False),
            _clip("verse", 170, True),
            _clip("outro", 158, False),
        ], duration=20.96)
        projects.import_plan(self.root, "lnch", json.dumps(p1).encode("utf-8"), filename="v1.json")

        # Plan with matching label "verse" but wrong frames (85 instead of 170) & extra subject @hero
        p_ext = _make_plan([
            _clip("verse", 85, False, subject="hero", extra=" Variation!"),
        ], duration=10.0)
        p_ext["subjects"]["hero"] = {"kind": "person", "description": "new hero character", "pictures": []}
        raw_ext = json.dumps(p_ext).encode("utf-8")

        st, res = self._req(
            "POST",
            "/api/projects/lnch/merge-plan/clip?branch=b1&clip=2&name=verse&expected_frames=170&expected_continue=1&filename=alt.json",
            raw_ext,
        )
        self.assertEqual(st, 200)
        self.assertFalse(res["needs_pick"])
        self.assertEqual(len(res["blockers"]), 2)  # frames AND continue mismatch

        # Retry with adapt=1
        st, adapted = self._req(
            "POST",
            "/api/projects/lnch/merge-plan/clip?branch=b1&clip=2&name=verse&expected_frames=170&expected_continue=1&adapt=1&filename=alt.json",
            raw_ext,
        )
        self.assertEqual(st, 200)
        self.assertEqual(adapted["blockers"], [])
        self.assertEqual(adapted["entry"]["frames"], 170)
        self.assertTrue(adapted["entry"]["continue"])
        self.assertIn("hero", adapted["entry"]["defs"]["subjects"])

        # Missing target name returns choices picker
        st, pick = self._req(
            "POST",
            "/api/projects/lnch/merge-plan/clip?branch=b1&clip=2&name=missing&expected_frames=170&expected_continue=1&filename=alt.json",
            raw_ext,
        )
        self.assertEqual(st, 200)
        self.assertTrue(pick["needs_pick"])
        self.assertEqual([c["name"] for c in pick["choices"]], ["verse"])


if __name__ == "__main__":
    unittest.main()
