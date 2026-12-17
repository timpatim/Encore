"""0.53.3: editing a video shorter than the default segment (5 s, segment 0 to 10 s): the segment is brought back
inside the video (when the video is chosen, when the plan is saved, in the page as soon as the length is known), « Cut
on the shots » never cuts past its end, and a clip whose piece goes past the end is refused before ComfyUI."""
import asyncio, json, os, shutil, subprocess, sys, time, types, urllib.request, urllib.error
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, plan_screen  # noqa: E402
from playwright.async_api import async_playwright
sys.path.insert(0, ENCORE); from encore import engine, previews  # noqa: E402
from encore.projects import StudioError  # noqa: E402
S = "http://127.0.0.1:8252"; M = "http://127.0.0.1:8771"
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

SRC = tmp("k1_source.mp4")     # 5 s: two shots of 2.5 s
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=2.5", "-f", "lavfi", "-i",
                "testsrc2=size=640x360:rate=24:duration=2.5", "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                "-c:v", "libx264", "-preset", "veryfast", SRC], check=True)
# the helpers alone
plan = {"edit_video": {"ref": "v", "start": 0, "end": 10}}
check("fit_segment: an end after the video back to its last frame", previews.fit_segment(plan, 5.0) == {"start": 0, "end": 5.0, "duration": 5.0}
      and plan["edit_video"]["end"] == 5.0)
plan = {"edit_video": {"ref": "v", "start": 7, "end": 10}}
check("…a start after that end back to 0", previews.fit_segment(plan, 5.0) and plan["edit_video"] == {"ref": "v", "start": 0, "end": 5.0})
check("…a segment inside the video untouched", previews.fit_segment({"edit_video": {"start": 1, "end": 4}}, 5.0) is None)
stub = types.SimpleNamespace(studio=types.SimpleNamespace(config={}))
try:
    engine.Engine._inside_video(stub, Path(SRC), 200, 2); refused = None
except StudioError as exc:
    refused = str(exc)
check("generation: a clip whose piece goes past the end of the video is refused", refused and "2" in refused, refused)
try:
    engine.Engine._inside_video(stub, Path(SRC), 120, 1); ok = True
except StudioError:
    ok = False
check("…one that ends on its last frame is not", ok)

root = tmp("h3s_k1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8252", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("k1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/court"
try:
    call(S, "/api/projects", {"name": "court", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    call(S, f"{P}/resources?kind=videos&filename=court.mp4", raw=open(SRC, "rb").read(), method="POST")
    plan = call(S, P)["plan"]
    plan["files"]["source"] = {"kind": "video"}
    plan["edit_video"] = {"ref": "source", "start": 0, "end": 10.0}      # the default, longer than the video
    plan["clips"] = plan["clips"][:1]
    call(S, P + "/plan", plan, "PUT")
    call(S, P + "/start-video", {"file": "refs/videos/court.mp4"}, "PUT")
    check("the video chosen: the segment of 0-10 s becomes 0-5 s", call(S, P)["plan"]["edit_video"]["end"] == 5.0, call(S, P)["plan"]["edit_video"])
    check("the server measures the video", abs((call(S, P + "/resources/duration?path=refs/videos/court.mp4").get("seconds") or 0) - 5.0) < 0.05)
    plan = call(S, P)["plan"]; plan["edit_video"]["end"] = 12.0
    out = call(S, P + "/plan", {"branch": "b1", "plan": plan}, "PUT")
    check("a plan saved with a segment past the end: brought back, and said", out["plan"]["edit_video"]["end"] == 5.0
          and (out.get("segment_fitted") or {}).get("end") == 5.0, out.get("segment_fitted"))

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1600, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','court')"); await page.reload(); await page.wait_for_timeout(1500)
            await plan_screen(page)
            await page.evaluate("H3Editor.state.plan.edit_video.end = 10")       # a segment past the end in the page (older project)
            await page.click("text=Plan settings"); await page.wait_for_timeout(1500)
            box = page.locator(".start-video")
            note = await box.locator(".sv-fitted").inner_text() if await box.locator(".sv-fitted:not([hidden])").count() else ""
            check("the settings: the segment brought back to the video, and said", "5.00" in note
                  and await page.evaluate("H3Editor.state.plan.edit_video.end") == 5
                  and await box.locator(".sv-range input[type=number]").nth(1).input_value() == "5", note)
            await page.evaluate("H3Editor.state.plan.edit_video.end = 10")       # and again, right before cutting
            await box.locator(".ev-split").click(); await page.wait_for_timeout(500)
            # 0.53.4: the plan's example clip (8.7 s, after the segment) is not kept unless asked
            dlg = page.locator(".h3-dlg")
            check("0.53.4: before cutting, the clips after the segment are not kept by default", await dlg.locator(".h3-dlg-check input").count() == 1
                  and not await dlg.locator(".h3-dlg-check input").is_checked())
            await page.keyboard.press("Enter")
            for _ in range(50):
                if (await page.evaluate("H3Editor.state.plan.clips[0].name")).startswith("edit_"): break
                await page.wait_for_timeout(200)
            got = await page.evaluate("""() => { const p = H3Editor.state.plan;
                return { ev: p.edit_video.end, clips: p.clips.map((c, i) => [c.frames, !!c.continue, H3.editSlice(p, i + 1)]) }; }""")
            slices = [c[2] for c in got["clips"] if c[2]]
            check("cut on the shots: only inside the 5 s of the video", slices and all(s[0] + s[1] <= 120 for s in slices), got)
            check("…a new scene at the change of shot (2.5 s), and nothing after", [[c[0], c[1]] for c in got["clips"]] == [[56, False], [56, False]], got)   # 0.64: no lead-in
            note = await box.locator(".sv-fitted").inner_text()
            check("0.53.4: the segment ends where the clips end (4.667 s), and it is said", abs(got["ev"] - 112 / 24) < 1e-4 and "4.67" in note and "0.33" in note, (got["ev"], note))
            # a clip added after the segment, then a new cut: kept when asked
            await page.evaluate("H3Editor.state.plan.clips.push({ ...H3Editor.state.plan.clips[1], name: 'after', frames: 102, continue: true })")
            await box.locator(".ev-split").click(); await page.wait_for_timeout(500)
            await dlg.locator(".h3-dlg-check input").check()
            await page.keyboard.press("Enter"); await page.wait_for_timeout(1500)
            names = await page.evaluate("H3Editor.state.plan.clips.map((c) => c.name)")
            check("…a clip after the segment is kept when asked", names == ["edit_01", "edit_02", "after"], names)
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
