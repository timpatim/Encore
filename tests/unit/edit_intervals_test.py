"""0.67: multi-interval edit_video logic — per-clip edit_start, interleaved edit=False, chronological non-overlapping
validation, manual continue=True on jumps, v8 take_fingerprint backward compatibility, JS/Python parity, and
assembler multi-interval audio span merging."""
import hashlib
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from encore import assembler, plan_core, plans, previews, projects, takes  # noqa: E402

OK = []


def check(name, cond, info=""):
    OK.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name, "" if cond else info)


def base_plan(clips, edit_video=None):
    return {
        "version": 8,
        "project": "demo",
        "mode": "free",
        "context_frames": 39,
        "files": {"src": {"kind": "video"}},
        "subjects": {},
        "edit_video": edit_video if edit_video is not None else {"ref": "src", "start": 0, "end": 10},
        "clips": clips,
    }


def clip(name, frames=124, cont=False, desc="[Shot 1] Everything the edit does not change stays as in <Video 1>.", **extra):
    return {"name": name, "frames": frames, "continue": cont, "summary": "", "description": desc, **extra}


# 1. Legacy v8 backward compatibility: single contiguous segment + trailing generated clip + exact fingerprint match
legacy = base_plan([
    clip("c1", 124, False),
    clip("c2", 102, True),
    clip("c3", 102, True, desc="[Shot 1] Continues freely."),
], {"ref": "src", "start": 5.0, "end": 15.0})
errs, warns = plan_core.validate(legacy)
check("legacy v8 plan validates cleanly", not errs, errs)
norm_legacy = plan_core.normalize(legacy)
check("legacy edit_slice clip 1 matches start_frame+raw_start", plan_core.edit_slice(norm_legacy, 1) == (120, 124), plan_core.edit_slice(norm_legacy, 1))
check("legacy edit_slice clip 2 matches start_frame+raw_start", plan_core.edit_slice(norm_legacy, 2) == (205, 141), plan_core.edit_slice(norm_legacy, 2))
check("legacy edit_slice clip 3 after end is None", plan_core.edit_slice(norm_legacy, 3) is None)
check("legacy edit_clip_count == 2", plan_core.edit_clip_count(norm_legacy) == 2)

# Verify bit-for-bit take_fingerprint match with legacy formula
row2 = plan_core.timeline(norm_legacy)[1]
c2_norm = norm_legacy["clips"][1]
expected_payload = {
    "frames": c2_norm["frames"], "continue": c2_norm["continue"], "refs": c2_norm["refs"],
    "prompt": c2_norm["prompt"], "raw_start": row2["raw_start"], "context": row2["context"],
    "mode": "free", "edit_video": ["src", 120],
}
expected_fp = hashlib.sha256(json.dumps(expected_payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]
check("legacy take_fingerprint bit-for-bit identical", plan_core.take_fingerprint(norm_legacy, 2) == expected_fp)

# 2. Multi-interval plan with interleaved pure-generated clip (edit=False) + jump (edit_start) + auto-follow
multi = base_plan([
    clip("c1", 124, False, edit_start=2.0),           # vis [48..172]
    clip("c2", 102, True),                            # follows: vis [172..274], gen [133..274]
    clip("c3", 124, False, edit=False, desc="[Shot 1] Pure generated cutaway."),
    clip("c4", 124, False, edit_start=20.0),          # jump: vis [480..604]
    clip("c5", 102, True),                            # follows c4: vis [604..706], gen [565..706]
], {"ref": "src", "start": 0, "end": 10})
errs, warns = plan_core.validate(multi)
check("multi-interval + interleaved edit=False validates cleanly", not errs, errs)
norm_m = plan_core.normalize(multi)
check("c1 slice = (48, 124)", plan_core.edit_slice(norm_m, 1) == (48, 124), plan_core.edit_slice(norm_m, 1))
check("c2 slice = (133, 141)", plan_core.edit_slice(norm_m, 2) == (133, 141), plan_core.edit_slice(norm_m, 2))
check("c3 (edit=False) slice is None", plan_core.edit_slice(norm_m, 3) is None)
check("c4 (jump to 20s) slice = (480, 124)", plan_core.edit_slice(norm_m, 4) == (480, 124), plan_core.edit_slice(norm_m, 4))
check("c5 (follows c4) slice = (565, 141)", plan_core.edit_slice(norm_m, 5) == (565, 141), plan_core.edit_slice(norm_m, 5))
ivs = plan_core.edit_intervals(norm_m)
check("edit_intervals groups into 2 intervals", len(ivs) == 2 and ivs[0]["clips"] == [1, 2] and ivs[1]["clips"] == [4, 5], ivs)

# Fingerprints differ when edit_start moves
multi_shifted = json.loads(json.dumps(multi))
multi_shifted["clips"][3]["edit_start"] = 22.0
check("moving edit_start changes take_fingerprint",
      plan_core.take_fingerprint(norm_m, 4) != plan_core.take_fingerprint(plan_core.normalize(multi_shifted), 4))

# 3. Manual continue=True on a non-contiguous jump: allowed when vis_start >= context, refused when vis_start < context
jump_cont = base_plan([
    clip("c1", 124, False, edit_start=0.0),           # vis [0..124]
    clip("c2", 102, True, edit_start=15.0),           # jump to 360 with continue=True -> gen [321..462]
])
errs, _ = plan_core.validate(jump_cont)
check("manual continue=True on non-contiguous jump is allowed", not errs, errs)
norm_jc = plan_core.normalize(jump_cont)
check("jump continue=True slice uses vis_start - context", plan_core.edit_slice(norm_jc, 2) == (360 - 39, 102 + 39), plan_core.edit_slice(norm_jc, 2))

early_cont = base_plan([
    clip("c1", 124, False, edit=False, desc="[Shot 1] Pure."),
    clip("c2", 102, True, edit_start=0.5),            # vis=12 < ctx=39 -> impossible
])
errs, _ = plan_core.validate(early_cont)
check("continue=True with vis_start < context is refused", any("too early" in e for e in errs), errs)

# 4. Chronological non-overlapping enforcement
overlap = base_plan([
    clip("c1", 124, False, edit_start=10.0),          # vis [240..364] (10.0..15.17s)
    clip("c2", 124, False, edit_start=12.0),          # vis [288..412] -> overlaps!
])
errs, _ = plan_core.validate(overlap)
check("overlapping intervals are refused", any("without overlapping" in e for e in errs), errs)

backwards = base_plan([
    clip("c1", 124, False, edit_start=10.0),
    clip("c2", 124, False, edit_start=2.0),           # backwards!
])
errs, _ = plan_core.validate(backwards)
check("backwards intervals are refused", any("without overlapping" in e for e in errs), errs)

# 5. Unedited clip cannot use <Video 1>
bad_tag = base_plan([
    clip("c1", 124, False, edit_start=0.0),
    clip("c2", 124, False, edit=False, desc="[Shot 1] Uses <Video 1> wrongly."),
])
errs, _ = plan_core.validate(bad_tag)
check("edit=False clip using <Video 1> is refused", any("<Video 1>" in e for e in errs), errs)

# 6. Assembler multi-interval original audio span grouping
# multi has: c1 [0..124] -> src [48..172], c2 [124..226] -> src [172..274] (contiguous!),
#            c3 [226..350] -> unedited (skipped),
#            c4 [350..474] -> src [480..604], c5 [474..576] -> src [604..706] (contiguous!)
spans = assembler._edit_audio_spans(norm_m, 5, 0, 576)
check("assembler merges contiguous clips into 2 audio spans and skips edit=False",
      spans == [(0, 226, 48, 274), (350, 576, 480, 706)], spans)

# 7. Exact Python / JS parity for editSlices, editSlice, editIntervals, editClipCount
js_script = r"""
const H3 = require(process.argv[1]);
const plans = JSON.parse(process.argv[2]);
const out = plans.map((p) => ({
    slices: p.clips.map((_, i) => H3.editSlice(p, i + 1)),
    count: H3.editClipCount(p),
    intervals: H3.editIntervals(p).map((iv) => [iv.start_frame, iv.end_frame, iv.clips]),
    errors: H3.validate(p).filter((m) => m.level === "error").length,
}));
process.stdout.write(JSON.stringify(out));
"""
test_plans = [legacy, multi, jump_cont, early_cont, overlap, backwards]
res = subprocess.run(["node", "-e", js_script, os.path.join(ROOT, "ui", "plan_core.js"), json.dumps(test_plans)],
                     capture_output=True, text=True, check=True)
js_out = json.loads(res.stdout)
for idx, (p, jres) in enumerate(zip(test_plans, js_out)):
    py_errs, _ = plan_core.validate(p)
    check(f"parity plan {idx}: error presence matches", (len(py_errs) > 0) == (jres["errors"] > 0), (py_errs, jres))
    if not py_errs:
        np = plan_core.normalize(p)
        py_slices = [list(s) if (s := plan_core.edit_slice(np, i + 1)) else None for i in range(len(p["clips"]))]
        py_ivs = [[iv["start_frame"], iv["end_frame"], iv["clips"]] for iv in plan_core.edit_intervals(np)]
        check(f"parity plan {idx}: slices & intervals identical",
              py_slices == jres["slices"] and py_ivs == jres["intervals"] and plan_core.edit_clip_count(np) == jres["count"],
              (py_slices, jres["slices"], py_ivs, jres["intervals"]))

# 8. Regression test: batch makeEditClips never creates duplicate clip names when earlier names are taken
batch_js = r"""
global.H3 = require(process.argv[1]);
const FS = require(process.argv[2]);
const plan = { clips: [{ name: "edit_01" }, { name: "edit_03" }] };
const made = FS.makeEditClips(plan, [
    { frames: 124, continue: false },
    { frames: 102, continue: true },
    { frames: 102, continue: true },
], 1);
process.stdout.write(JSON.stringify(made.map((c) => c.name)));
"""
bres = subprocess.run(["node", "-e", batch_js, os.path.join(ROOT, "ui", "plan_core.js"), os.path.join(ROOT, "ui", "plan_filmstrip.js")],
                      capture_output=True, text=True, check=True)
bnames = json.loads(bres.stdout)
check("batch makeEditClips produces strictly unique names skipping existing ones",
      len(bnames) == 3 and len(set(bnames)) == 3 and not (set(bnames) & {"edit_01", "edit_03"}), bnames)

# 9. Auto-calibrated macro-scene detection (0.67.3)
p_short = previews.auto_scene_params(30.0)
p_long = previews.auto_scene_params(1800.0)
check("auto_scene_params scales min_scene and max_scenes with duration",
      p_short["min_scene"] < p_long["min_scene"] and p_short["max_scenes"] < p_long["max_scenes"], (p_short, p_long))

# Synthetic 60s video at 1 fps: 0..20s solid red, 20..40s solid blue, 40..60s solid green -> 3 distinct scenes!
f_red = bytes([220, 20, 20]) * (32 * 18)
f_blue = bytes([20, 40, 220]) * (32 * 18)
f_green = bytes([20, 210, 30]) * (32 * 18)
raw_60s = f_red * 20 + f_blue * 20 + f_green * 20
detected = previews._find_scenes_from_frames(raw_60s, 1.0, 60.0, min_scene=10.0, max_scenes=6, sensitivity=0.5)
check("macro-scene detector finds all 3 color scenes near 20s and 40s",
      len(detected) == 3 and abs(detected[0]["end"] - 20.0) <= 2.0 and abs(detected[1]["end"] - 40.0) <= 2.0, detected)

# Test JS planAutoSceneInterval in BOTH modes (by clips & by duration)
auto_js = r"""
global.H3 = require(process.argv[1]);
const FS = require(process.argv[2]);
const scene = { start: 20.0, end: 50.0, duration: 30.0, mid: 35.0 };
const byClips = FS.planAutoSceneInterval(scene, { sizing: "clips", clipsPerScene: 2, clipFrames: 158 }, 39, 1440, 0);
const byDur = FS.planAutoSceneInterval(scene, { sizing: "duration", extractSec: 16, maxClipFrames: 243 }, 39, 1440, 0);
process.stdout.write(JSON.stringify({ byClips, byDur }));
"""
ares = subprocess.run(["node", "-e", auto_js, os.path.join(ROOT, "ui", "plan_core.js"), os.path.join(ROOT, "ui", "plan_filmstrip.js")],
                      capture_output=True, text=True, check=True)
aout = json.loads(ares.stdout)
bc, bd = aout["byClips"], aout["byDur"]
check("planAutoSceneInterval (by clips) centers 2 clips around scene midpoint (35s)",
      bc and len(bc["specs"]) == 2 and abs((bc["startFrame"] + bc["endFrame"]) / 2 / 24 - 35.0) < 1.5, bc)
check("planAutoSceneInterval (by duration) centers ~16s excerpt around scene midpoint",
      bd and len(bd["specs"]) >= 2 and abs((bd["endFrame"] - bd["startFrame"]) / 24 - 16.0) < 2.0
      and abs((bd["startFrame"] + bd["endFrame"]) / 2 / 24 - 35.0) < 1.5, bd)

# 10. In-place clip insertion before generated takes (0.69) + locked_timing_clips
import shutil, tempfile
from pathlib import Path
tmp_root = Path(tempfile.mkdtemp(prefix="enc_ins_"))
try:
    projects.create_project(tmp_root, "insdemo", "free")
    pdir = tmp_root / "insdemo"
    p_init = base_plan([
        clip("late_01", 124, False, edit_start=20.0),
    ], {"ref": "src", "start": 0, "end": 10})
    plans.set_master(pdir, "b1", p_init)
    # Create a real take on b1 clip 1 AND an unrelated take on b2 clip 1
    d1 = pdir / "takes" / "clip_001"
    d1.mkdir(parents=True, exist_ok=True)
    tid1 = "s100_aabbccdd"
    (d1 / f"{tid1}.safetensors").write_bytes(b"lat1")
    (d1 / f"{tid1}.mp4").write_bytes(b"vid1")
    takes.write_json_atomic(d1 / f"{tid1}.json", {
        "clip": 1, "seed": 100, "frames": 124, "saved_at": 1000,
        "studio": {"branch": "b1", "line": True, "raw_start": 0, "portion": {"clip": p_init["clips"][0]}},
    })
    tid_other = "s200_11223344"
    (d1 / f"{tid_other}.safetensors").write_bytes(b"lat2")
    takes.write_json_atomic(d1 / f"{tid_other}.json", {
        "clip": 1, "seed": 200, "frames": 124, "saved_at": 1001,
        "studio": {"branch": "b2", "line": True, "raw_start": 0},
    })
    plans.set_suite(pdir, tid1, 1, p_init)
    takes.write_selection(pdir, {"branch": "b1", 1: tid1})

    # Insert 2 clips BEFORE b1's generated clip 1 (at 2s..11s)
    new_two = [
        clip("early_01", 124, False, edit_start=2.0),
        clip("early_02", 102, True),
    ]
    res_ins = projects.insert_branch_clips(tmp_root, "insdemo", "b1", 0, new_two)
    check("insert_branch_clips reports 2 inserted and 1 take shifted", res_ins["inserted"] == 2 and res_ins["shifted"] == 1, res_ins)
    check("b1 take moved from clip_001 to clip_003 on disk",
          not (pdir / "takes" / "clip_001" / f"{tid1}.json").exists()
          and (pdir / "takes" / "clip_003" / f"{tid1}.json").is_file()
          and (pdir / "takes" / "clip_003" / f"{tid1}.mp4").is_file())
    check("other branch b2 take stayed untouched in clip_001", (pdir / "takes" / "clip_001" / f"{tid_other}.json").is_file())
    rec3 = json.loads((pdir / "takes" / "clip_003" / f"{tid1}.json").read_text(encoding="utf-8"))
    check("shifted take updated clip=3 and raw_start=226", rec3["clip"] == 3 and rec3["studio"]["raw_start"] == 226, rec3)
    check("suite 'after' shifted from 1 to 3", plans.load(pdir)["suites"][tid1]["after"] == 3)
    sel_after = takes.read_selection(pdir)
    check("selection shifted clip 1 -> clip 3", sel_after.get(3) == tid1 and 1 not in sel_after, sel_after)

    # Verify locked_timing_clips leaves newly inserted clips 1 & 2 FREE because clip 3 has explicit edit_start=20.0!
    frz = plans.frozen_of(pdir, "b1")
    check("frozen_of sees launched=[3], clips=3", frz and frz["clips"] == 3 and frz["launched"] == [3], frz)
    lt = plans.locked_timing_clips(res_ins["plan"], frz)
    check("clips 1 & 2 before anchored clip 3 stay free to resize/move", lt == set(), lt)

    # Verify inserting inside a generated continue=True chain is refused cleanly
    d4 = pdir / "takes" / "clip_004"
    d4.mkdir(parents=True, exist_ok=True)
    tid_child = "s300_55667788"
    (d4 / f"{tid_child}.safetensors").write_bytes(b"lat4")
    takes.write_json_atomic(d4 / f"{tid_child}.json", {
        "clip": 4, "seed": 300, "frames": 141, "parent": tid1, "saved_at": 1002,
        "studio": {"branch": "b1", "line": True, "raw_start": 311},
    })
    m_cur = plans.master(pdir, "b1")
    m_cur["clips"].append(clip("late_02", 102, True))
    plans.set_master(pdir, "b1", m_cur)
    try:
        projects.insert_branch_clips(tmp_root, "insdemo", "b1", 3, [clip("mid", 124, False, edit_start=25.0)])
        refused_chain = False
    except projects.StudioError:
        refused_chain = True
    check("inserting inside a generated continue chain is refused", refused_chain)

    # 11. Remove the 2 newly inserted clips before the generated chain -> shifts clip_003->clip_001 & clip_004->clip_002!
    res_rm = projects.remove_branch_clips(tmp_root, "insdemo", "b1", 0, 2)
    check("remove_branch_clips reports 2 removed and 2 takes shifted back", res_rm["removed"] == 2 and res_rm["shifted"] == 2, res_rm)
    check("takes shifted cleanly back to clip_001 and clip_002",
          (pdir / "takes" / "clip_001" / f"{tid1}.json").is_file()
          and (pdir / "takes" / "clip_002" / f"{tid_child}.json").is_file()
          and not (pdir / "takes" / "clip_003" / f"{tid1}.json").exists())
    check("b2 take still untouched in clip_001 after b1 shift-back", (pdir / "takes" / "clip_001" / f"{tid_other}.json").is_file())
    rec1_back = json.loads((pdir / "takes" / "clip_001" / f"{tid1}.json").read_text(encoding="utf-8"))
    check("shifted-back take updated clip=1 and raw_start=0", rec1_back["clip"] == 1 and rec1_back["studio"]["raw_start"] == 0, rec1_back)
    check("selection shifted back clip 3 -> clip 1", takes.read_selection(pdir).get(1) == tid1)
    try:
        projects.remove_branch_clips(tmp_root, "insdemo", "b1", 0, 1)
        refused_rm_taken = False
    except projects.StudioError:
        refused_rm_taken = True
    check("removing a clip that has takes is refused", refused_rm_taken)
finally:
    shutil.rmtree(tmp_root, ignore_errors=True)

print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
