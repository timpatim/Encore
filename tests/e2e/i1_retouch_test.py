"""0.53: « Images à retoucher ». An edited video: the exact frames of the original (first frame of each scene, last
frame of each clip, one every N s) cut at the branch size into a folder of the project and a zip; the retouched
pictures given back, placed as anchors by their names after a summary (what is refused and why), then given to H3.
Also the slice of a duplicated branch with another cut: each cell with its own branch's clip lengths."""
import asyncio, glob, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, plan_screen, takes_screen  # noqa: E402
from playwright.async_api import async_playwright
from PIL import Image, ImageChops, ImageStat
sys.path.insert(0, ENCORE); from encore import prepare, takes as takes_mod  # noqa: E402
S = "http://127.0.0.1:8249"; M = "http://127.0.0.1:8771"
OK = []
def check(name, cond, info=""):
    OK.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
def call(base, path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-Encore": "1"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r: return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}
def run_mock():
    try: call(M, "/test/run", {})
    except Exception: pass
def gen(body):
    if body.get("clip", 1) > 1 and "after" not in body:
        body = dict(body, after=call(S, P)["plan_takes"].get(str(body["clip"] - 1)))
    out = call(S, P + "/generate", body)
    for _ in range(40):
        time.sleep(0.7); run_mock()
        jobs = call(S, P + "/jobs")["jobs"]
        if jobs and jobs[-1]["status"] in ("done", "error", "cancelled"): break
    return out
def cut(plan, start, end, lens):
    plan = json.loads(json.dumps(plan)); plan["edit_video"] = {"ref": "source", "start": start, "end": end}
    c0 = plan["clips"][0]
    plan["clips"] = [{**c0, "name": f"e{i}", "frames": f, "continue": cont, "anchors": {}} for i, (f, cont) in enumerate(lens, 1)]
    for c in plan["clips"]: c.pop("anchors")
    return plan

SRC = tmp("i1_source.mp4")     # 3 shots (9 s, 12 s, 7 s) of moving patterns, with a sound
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=9", "-f", "lavfi", "-i",
                "testsrc2=size=640x360:rate=24:duration=12", "-f", "lavfi", "-i", "mandelbrot=size=640x360:rate=24", "-f", "lavfi", "-i",
                "sine=frequency=1000:duration=28", "-filter_complex", "[2:v]trim=duration=7,setpts=PTS-STARTPTS[m];[0:v][1:v][m]concat=n=3:v=1:a=0[v]",
                "-map", "[v]", "-map", "3:a", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-shortest", SRC], check=True)
root = tmp("h3s_i1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8249", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("i1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"; PDIR = f"{root}/projets/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    call(S, f"{P}/resources?kind=videos&filename=source.mp4", raw=open(SRC, "rb").read(), method="POST")
    call(S, P + "/branches/b1", {"width": 1024, "height": 576}, "PUT")
    base = call(S, P)["plan"]; base["files"]["source"] = {"kind": "video"}
    call(S, P + "/start-video", {"file": "refs/videos/source.mp4"}, "PUT")
    plan1 = cut(base, 0, 21.0, [(209, False), (192, False), (102, True)])
    r = call(S, P + "/plan", {"branch": "b1", "plan": plan1}, "PUT")
    check("an edited video, 3 clips (the 3rd continues the 2nd)", not r["validation"]["errors"], r["validation"])
    # a duplicate of the branch, cut again on another segment (9-28 s)
    out = call(S, P + "/branches", {"how": "copy", "source": "b1"}); b2 = out["branch"]["id"]
    call(S, P + "/plan", {"branch": b2, "plan": cut(base, 9.0, 28.0, [(107, False), (175, False), (158, False)])}, "PUT")
    lines = call(S, P).get("lines") or {}
    check("0.53: the project gives each branch's clip lengths", [c["frames"] for c in lines.get(b2, [])] == [107, 175, 158]
          and [c["frames"] for c in lines.get("b1", [])] == [209, 192, 102], lines)

    # ---- the API: the frames cut, exact, at the branch size, in a folder and a zip
    picks = [{"clip": 1, "kind": "first"}, {"clip": 1, "kind": "last"}, {"clip": 2, "kind": "key", "at": 4.625}, {"clip": 3, "kind": "last"}]
    ex = call(S, P + "/retouch/export", {"branch": "b1", "plan": plan1, "picks": picks})
    names = [f["name"] for f in ex.get("files", [])]
    check("export: the names say where each frame goes", names == ["clip01_debut.png", "clip01_fin.png", "clip02_04.625s.png", "clip03_fin.png"], ex)
    folder = os.path.join(PDIR, ex.get("folder", "?"))
    check("…in a folder of the project (retouche/<branch>_<time>) and a zip of the same files",
          ex.get("folder", "").startswith("retouche/") and sorted(os.listdir(folder)) == sorted(names)
          and sorted(zipfile.ZipFile(os.path.join(PDIR, ex["zip"])).namelist()) == sorted(names), ex)
    check("…at the branch size", all(Image.open(os.path.join(folder, n)).size == (1024, 576) for n in names))
    # the frames H3 gets (0.64): clip 2, a new scene, starts at 209 (no lead-in); its keyframe at 4.625 s is frame 209 + 111;
    # clip 3 continues it: generated from 401 - 39 = 362, 102 + 39 frames, its last frame 502
    want = {f["name"]: f["frame"] for f in ex["files"]}
    check("…the frames of the file: 0, 208, 320 and 502", [want[n] for n in names] == [0, 208, 320, 502], want)
    ffmpeg = shutil.which("ffmpeg")
    diffs = []
    for n in names:
        piece = prepare.video_piece(ffmpeg, __import__("pathlib").Path(PDIR), __import__("pathlib").Path(PDIR + "/refs/videos/source.mp4"), "x",
                                    want[n], 1, 1024, 576, False)
        ref = tmp(f"i1_ref_{n}")
        subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(piece), "-frames:v", "1", ref], check=True)
        a, b = Image.open(os.path.join(folder, n)).convert("RGB"), Image.open(ref).convert("RGB")
        diffs.append(round(max(ImageStat.Stat(ImageChops.difference(a, b)).mean), 1))
    check("…each one the very frame H3 receives (same as the slice's frame)", all(d < 4 for d in diffs), diffs)
    bad = call(S, P + "/retouch/export", {"branch": "b1", "plan": plan1, "picks": [{"clip": 2, "kind": "key", "at": 99}]})
    check("…a moment outside the clip is refused", bad.get("HTTP") == 400 or "error" in bad, bad)
    # retouched copies (inverted colours), named as Encore named them, plus files refused
    drop = tmp("i1_drop"); shutil.rmtree(drop, ignore_errors=True); os.makedirs(drop)
    for src, dst in (("clip01_debut.png", "clip01_debut.png"), ("clip01_fin.png", "clip01_fin_v2.png"), ("clip02_04.625s.png", "clip02_04.625s.png"),
                     ("clip03_fin.png", "clip03_debut.png")):
        img = Image.open(os.path.join(folder, src)).convert("RGB"); ImageChops.invert(img).save(os.path.join(drop, dst))
    Image.new("RGB", (64, 64), "red").save(os.path.join(drop, "photo.png"))
    Image.new("RGB", (64, 64), "red").save(os.path.join(drop, "clip09_fin.png"))

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1600, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            # the slices of the duplicated branch, with its own lengths (b1 open)
            await takes_screen(page)
            want_thumbs = {"source.mp4_216_323.mp4", "source.mp4_323_498.mp4", "source.mp4_498_656.mp4", "source.mp4_0_209.mp4", "source.mp4_209_401.mp4"}
            thumbs = []
            for _ in range(40):
                await page.wait_for_timeout(500)
                thumbs = sorted(os.path.basename(f) for f in glob.glob(PDIR + "/**/thumbs/**/*.mp4", recursive=True))
                if want_thumbs <= set(thumbs):
                    break
            check("0.53: each branch's cells cut its own clips (b2: 216-323, 323-498, 498-656; 0.64: new scenes, no lead-in)",
                  want_thumbs <= set(thumbs), thumbs)
            # the window, from the common instruction entry
            await plan_screen(page)
            await page.locator(".clipitem.instr").click(); await page.wait_for_timeout(500)
            check("the common instruction entry has « Frames to retouch… »", await page.locator("#editor .rt-entry .rt-open").count() == 1)
            await page.locator("#list .clipitem:not(.instr)").first.click(); await page.wait_for_timeout(500)
            check("…and so has an edited clip", await page.locator("#editor .sx-edit-instr .rt-open").count() == 1)
            await page.locator("#editor .sx-edit-instr .rt-open").click(); await page.wait_for_timeout(500)
            dlg = page.locator(".rt-modal")
            check("opened from clip 1: clip 1 chosen, the 3 edited clips listed", await dlg.locator(".rt-clip").count() == 3
                  and await dlg.locator(".rt-clip input:checked").count() == 1)
            await dlg.locator("button", has_text="all").first.click()
            count = await dlg.locator(".rt-count").inner_text()
            check("defaults: first frame of each scene, last frame of each clip (5)", count.startswith("5"), count)
            await dlg.locator("input[data-opt='everyOn']").check()
            count = await dlg.locator(".rt-count").inner_text()
            check("…+ one frame every 3 s in the long shots (9)", count.startswith("9"), count)
            await dlg.locator(".rt-go").click()
            await page.wait_for_selector(".rt-modal .rt-folder", timeout=30000)
            path = await dlg.locator(".rt-folder").inner_text()
            check("cut: the folder shown, a zip to download", path.startswith(os.path.normpath(os.path.join(PDIR, "retouche")) + os.sep) and len(os.listdir(path)) == 9
                  and await dlg.locator("a.rt-zip").count() == 1, path)
            # the retouched pictures back
            async with page.expect_file_chooser() as fc:
                await dlg.locator(".rt-drop button").click()
            await (await fc.value).set_files([os.path.join(drop, n) for n in sorted(os.listdir(drop))])
            await page.wait_for_timeout(500)
            rows = await dlg.locator(".rt-table tr").evaluate_all("rs => rs.map(r => [r.cells[0].textContent, r.className])")
            check("the summary: 3 placed, 3 refused (scene start on a clip that continues, no clip 9, unknown name)",
                  dict(rows) == {"clip01_debut.png": "ok", "clip01_fin_v2.png": "ok", "clip02_04.625s.png": "ok", "clip03_debut.png": "no",
                                 "clip09_fin.png": "no", "photo.png": "no"}, rows)
            why = await dlg.locator(".rt-table tr.no .rt-state").all_inner_texts()
            check("…each refusal says why", any("continues" in w for w in why) and any("no clip 9" in w for w in why) and any("not recognised" in w for w in why), why)
            await page.screenshot(path="out/i1_retouch.png")
            await dlg.locator(".rt-apply").click(); await page.wait_for_timeout(1200)
            plan = await page.evaluate("H3Editor.state.plan")
            a1, a2 = plan["clips"][0].get("anchors", {}), plan["clips"][1].get("anchors", {})
            files = plan.get("files", {})
            check("placed: clip 1 first and last frames, clip 2 a keyframe at 4.625 s",
                  a1.get("first") and a1.get("last") and [k["at"] for k in a2.get("keyframes", [])] == [4.625] and not plan["clips"][2].get("anchors"), (a1, a2))
            check("…the pictures imported into the project", files.get(a1.get("first"), {}).get("file", "").startswith("refs/images/clip01_debut")
                  and files.get(a1.get("last"), {}).get("file", "").startswith("refs/images/clip01_fin_v2"), files)
            check("…the anchors shown on the clip", await page.locator("#editor .sx-anchors img.sx-thumb").count() >= 2)
            errors = await page.evaluate("H3.validate(H3Editor.state.plan).filter((m) => m.level === 'error').map((m) => m.text)")
            check("the plan stays valid", not errors, errors)
            saved = call(S, P + "/plan", {"branch": "b1", "plan": plan}, "PUT")
            check("…and is saved", not saved.get("validation", {}).get("errors"), saved.get("validation"))
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())

    # H3 gets them: clip 1 begins and ends on them, clip 2 passes by its keyframe
    for k in (1, 2):
        call(M, "/test/cap_reset", {})
        gen({"clip": k, "branch": "b1", "random": True})
        job = call(S, P + "/jobs")["jobs"][-1]
        r2v = call(M, "/test/cap", {})["r2v"]
        prompt = r2v.get("prompt") or ""
        if k == 1:
            check("clip 1 generated with its anchors", job["status"] == "done" and "The shot begins from" in prompt and "The shot ends on" in prompt
                  and "keyframe completion" in prompt, (job["status"], job.get("error"), prompt[:400]))
        else:
            check("clip 2: its keyframe at 4.625 s", job["status"] == "done" and "the shot's keyframe corresponds to" in prompt, (job["status"], job.get("error"), prompt[:400]))
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
