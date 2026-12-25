"""The plan is read twice: by Encore's server (encore/plan_core.py) and in the page (ui/plan_core.js). Both must give
the same timing with a start video and the same slices of an edited video. (Since 0.42 a take never becomes
invalid; since plan v7 the prompt is composed by the server only, so the fingerprints are no longer compared.)"""
import copy
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from encore import plan_core  # noqa: E402

RAW = json.load(open(os.path.join(ROOT, "tests", "fixtures", "rue_test_v1.plan.json"), encoding="utf-8"))
PLAN = plan_core.normalize(copy.deepcopy(RAW))


# a plan that starts from a video: clip 1 continues it, its takes record the video's SHA
def with_video(**spec):
    raw = copy.deepcopy(RAW)
    raw["files"]["intro"] = {"kind": "video"}
    raw["start_video"] = {"ref": "intro", "start": 0.5, "end": 7.25, **spec}
    raw["clips"][0]["continue"] = True
    raw["clips"][0]["frames"] = 204          # 0.64: a clip that continues has a visible length multiple of 17
    return raw


VIDEO_VARIANTS = [with_video(), with_video(in_assembly=False), with_video(start=1.3, end=9.0),
                  dict(with_video(song="after_video"), mode="music_video", song={"file": "s.mp3"}),
                  dict(with_video(), mode="music_video", song={"file": "s.mp3"}),
                  dict(with_video(in_assembly=False), mode="music_video", song={"file": "s.mp3"})]


# a plan that edits a video: every clip gets its slice of the segment
def with_edit(**spec):
    raw = copy.deepcopy(RAW)
    raw["files"]["source"] = {"kind": "video"}
    total = plan_core.total_frames(plan_core.normalize(copy.deepcopy(RAW)))
    raw["edit_video"] = {"ref": "source", "start": 3.3, "end": 3.3 + total / 24 + 0.5, **spec}
    return raw


EDIT_VARIANTS = [with_edit(), with_edit(start=0.27, end=60.0, sound="h3"),
                 with_edit(end=5.0), with_edit(sound="loud"), dict(with_edit(), mode="music_video"),
                 dict(with_edit(), start_video={"ref": "source", "start": 0, "end": 4})]


def with_instruction(**spec):           # an instruction that names a subject
    raw = with_edit(**spec)
    raw["edit_video"]["instruction"] = "the footage becomes a cartoon with @rue"
    return raw


def ends_early(**spec):                 # the segment ends inside the plan: the last clips continue the video
    raw = with_edit(**spec)
    raw["edit_video"]["end"] = raw["edit_video"]["start"] + 14.0
    return raw


EDIT_VARIANTS += [with_instruction(), ends_early(), 
                  dict(with_instruction(), edit_video=dict(with_instruction()["edit_video"], instruction=None))]


# 0.62.4: the voices of a clip (only the subjects that speak, voice_use), the same in the page and on the server
def with_voices(clip_changes):
    raw = copy.deepcopy(RAW)
    for name in ("fillette", "homme", "rue"):
        raw["files"][f"v_{name}"] = {"kind": "voice"}
        raw["subjects"][name]["voice"] = f"v_{name}"
    for k, change in clip_changes.items():
        raw["clips"][k].update(change)
    return raw


VOICE_VARIANTS = [
    with_voices({}),                                                          # the fixture as it is
    with_voices({0: {"subjects": [{"name": "rue", "voice_use": "always"}]}}),   # one that does not speak, always
    with_voices({0: {"subjects": [{"name": "homme", "voice_use": "never"}]}}),  # one that speaks, never
    with_voices({0: {"dialogue": [], "description": "[Shot 1] @fillette waves. @homme (S) says <d>Bonjour</d>. @rue is empty. "
                                                   "@fillette laughs <d>Ha</d>, then <d>Encore</d>."}}),
    with_voices({0: {"dialogue": [{"speaker": "rue", "text": "Silence", "language": "French"}],
                     "description": "[Shot 1] @homme looks at @fillette. <d>Silence !</d>"}}),
    with_voices({0: {"prompt_override": "@fillette and @homme and @rue in the street."}}),  # by hand: all its voices
    with_voices({0: {"dialogue": [], "summary": "@rue (S) hums, @homme waits.", "description": "[Shot 1] @fillette sits."}}),  # marked (S)
    # 0.72: subjectless dialogue line beside a mentioned subject must NOT pull that subject's voice
    with_voices({0: {"dialogue": [{"speaker": "", "text": "Une voix lointaine", "language": "French"}],
                     "description": "[Shot 1] @fillette looks around. <d>[French] Une voix lointaine</d>"}}),
]


def voice_check():
    bad = 0
    for number, raw in enumerate(VOICE_VARIANTS, start=1):
        normal = plan_core.normalize(copy.deepcopy(raw))
        want = []
        for k, clip in enumerate(raw["clips"], start=1):
            audio = plan_core.compose_clip(normal, clip, k)["legend"]["audio"]
            want.append([a for a in audio if a != "<video sound>"])
        got = json.loads(subprocess.run(["node", "-e", "const H3=require(process.argv[1]);let s='';process.stdin.on('data',d=>s+=d);"
                                         "process.stdin.on('end',async()=>{const p=JSON.parse(s);"
                                         "process.stdout.write(JSON.stringify(p.clips.map((c,i)=>H3.clipFiles(p,c,i+1).voices)))})",
                                         os.path.join(ROOT, "ui", "plan_core.js")], input=json.dumps(raw), capture_output=True, text=True,
                                        check=True).stdout)
        if got != want:
            bad += 1; print(f"FAIL voices variant {number}: js {got} / python {want}")
        else:
            print(f"PASS voices variant {number} (clip 1: {want[0]})")
    return bad


# 0.64: visible lengths: the same timing and the same verdict on both sides (a continuation 17k, a new scene 17k + 5)
def timing(changes, **header):
    raw = dict(copy.deepcopy(RAW), **header)
    for index, values in changes.items():
        raw["clips"][index - 1].update(values)
    return raw


TIMING_VARIANTS = [timing({}), timing({3: {"continue": False, "frames": 158}}),
                   timing({2: {"frames": 175}}),                                  # a continuation of 17k + 5: refused
                   timing({5: {"frames": 170}}),                                  # a new scene of 17k: refused
                   timing({2: {"frames": 34}, 3: {"frames": 17}}),
                   dict(with_video(), clips=[dict(RAW["clips"][0], frames=209, **{"continue": False})] + RAW["clips"][1:]),
                   with_video(), timing({}, context_frames=90)]


def timing_check():
    bad = 0
    keys = ("context", "raw_start", "visible", "end", "frames")
    for number, raw in enumerate(TIMING_VARIANTS, start=1):
        errors, _w = plan_core.validate(copy.deepcopy(raw))
        frame_errors = [e for e in errors if "'frames'" in e]
        want = {"legal": not frame_errors}
        if not frame_errors:
            want["rows"] = [[r[k] for k in keys] for r in plan_core.timeline(plan_core.normalize(copy.deepcopy(raw)))]
        got = json.loads(subprocess.run(["node", "-e", "const H3=require(process.argv[1]);let s='';process.stdin.on('data',d=>s+=d);"
                                         "process.stdin.on('end',async()=>{const p=JSON.parse(s);const f={legal:H3.framesLegal(p)};"
                                         "if(f.legal)f.rows=H3.timeline(p).map(r=>[r.context,r.raw_start,r.visible,r.end,r.frames]);"
                                         "process.stdout.write(JSON.stringify(f))})",
                                         os.path.join(ROOT, "ui", "plan_core.js")], input=json.dumps(raw), capture_output=True, text=True,
                                        check=True).stdout)
        if got != want:
            bad += 1; print(f"FAIL timing variant {number}: js {got} / python {want} {frame_errors[:1]}")
        else:
            print(f"PASS timing variant {number} ({'legal' if want['legal'] else 'refused: ' + frame_errors[0]})")
    return bad


def main():
    bad = timing_check()
    for number, raw in enumerate(VIDEO_VARIANTS, start=1):     # start video: fingerprints and timing
        normal = plan_core.normalize(copy.deepcopy(raw))
        want = {"final_start": plan_core.final_start(normal), "song_offset": plan_core.song_offset(normal)}
        got = json.loads(subprocess.run(["node", "-e", "const H3=require(process.argv[1]);let s='';process.stdin.on('data',d=>s+=d);"
                                         "process.stdin.on('end',async()=>{const p=JSON.parse(s);const f={};"
                                         "f.final_start=H3.finalStart(p);f.song_offset=H3.songOffset(p);process.stdout.write(JSON.stringify(f))})",
                                         os.path.join(ROOT, "ui", "plan_core.js")], input=json.dumps(raw), capture_output=True, text=True,
                                        check=True).stdout)
        if got != want:
            bad += 1; print(f"FAIL start video variant {number}: js {got} / python {want}")
        else:
            print(f"PASS start video variant {number} (final start {want['final_start']}, song offset {want['song_offset']})")
    for number, raw in enumerate(EDIT_VARIANTS, start=1):     # edited video: fingerprints, slices, number of errors
        errors, _warnings = plan_core.validate(copy.deepcopy(raw))
        if errors:          # the variants made to be refused (too short, unknown sound, music video, start video too)
            print(f"PASS edit video variant {number} (refused: {errors[0]})")
            continue
        normal = plan_core.normalize(copy.deepcopy(raw))
        want = {"slices": [list(x) if (x := plan_core.edit_slice(normal, c["index"])) else None for c in normal["clips"]]}
        got = json.loads(subprocess.run(["node", "-e", "const H3=require(process.argv[1]);let s='';process.stdin.on('data',d=>s+=d);"
                                         "process.stdin.on('end',async()=>{const p=JSON.parse(s);"
                                         "const f={slices:p.clips.map((c,i)=>H3.editSlice(p,i+1))};process.stdout.write(JSON.stringify(f))})",
                                         os.path.join(ROOT, "ui", "plan_core.js")], input=json.dumps(raw), capture_output=True, text=True,
                                        check=True).stdout)
        if got != want:
            bad += 1; print(f"FAIL edit video variant {number}: js {got} / python {want}")
        else:
            print(f"PASS edit video variant {number}")
    bad += voice_check()
    total = len(TIMING_VARIANTS) + len(VIDEO_VARIANTS) + len(EDIT_VARIANTS) + len(VOICE_VARIANTS)
    print(f"\n{total - bad}/{total} passed (timing {len(TIMING_VARIANTS)} variants + start video {len(VIDEO_VARIANTS)} variants + edited video {len(EDIT_VARIANTS)} variants"
          f" + voices {len(VOICE_VARIANTS)} variants)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
