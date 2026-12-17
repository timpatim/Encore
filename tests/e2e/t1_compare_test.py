"""0.55.1: the large viewer of an edit take: « Edited » alone, « Side by side » (the original passage left, the edited
right) or « Curtain » (a bar to drag). The passage is the take's own (segment start + where the take stood, lead-in
included), made once by the server at the take's size and framing; the original follows the edited video, without
sound; the mode is remembered; no modes for a take that edits nothing."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8266"; M = "http://127.0.0.1:8771"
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
def run():
    for _ in range(80):
        time.sleep(0.6); call(M, "/test/run", {})
        js = call(S, P + "/jobs")["jobs"]
        if js and all(j["status"] in ("done", "error", "cancelled") for j in js): break
def probe(file):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=width,height,nb_read_frames",
                          "-of", "json", file], capture_output=True, text=True).stdout
    st = (json.loads(out or "{}").get("streams") or [{}])[0]
    return int(st.get("width") or 0), int(st.get("height") or 0), int(st.get("nb_read_frames") or 0)
def frame_mean(file, at_frame, w, h, framed=False):
    """The mean colour of one frame (24 fps), framed like the take when asked."""
    vf = f"fps=24,select=eq(n\\,{at_frame})" + (f",scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}" if framed else "")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", file, "-vf", vf + ",scale=32:18", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True).stdout
    return [sum(raw[k::3]) / max(1, len(raw) // 3) for k in range(3)]

SRC = tmp("t1_source.mp4")     # 3 shots (9 s, 12 s, 7 s) of different colours, 4:3 so that framing matters
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:size=640x480:rate=24:duration=9", "-f", "lavfi", "-i",
                "color=c=blue:size=640x480:rate=24:duration=12", "-f", "lavfi", "-i", "color=c=green:size=640x480:rate=24:duration=7", "-f", "lavfi", "-i",
                "sine=frequency=1000:duration=28", "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
                "-map", "[v]", "-map", "3:a", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-shortest", SRC], check=True)

root = tmp("h3s_t1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8266", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("t1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
PR = f"{root}/projets/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    call(S, f"{P}/resources?kind=videos&filename=source.mp4", raw=open(SRC, "rb").read(), method="POST")
    call(S, P + "/branches/b1", {"width": 512, "height": 288}, "PUT")
    plan = call(S, P)["plan"]
    plan["files"]["source"] = {"kind": "video"}
    plan["edit_video"] = {"ref": "source", "start": 2.0, "end": 21.0}     # from 2 s: clip 1 red, clip 2 starts on red then blue
    for c in plan["clips"][:2]:
        c["description"] = "[Shot 1] Everything the edit does not change stays as in <Video 1>."
    plan["clips"][0].update(frames=175, **{"continue": False})
    plan["clips"][1].update(frames=170, **{"continue": True})
    plan["clips"] = plan["clips"][:3]
    plan["clips"][2].update(frames=136, **{"continue": True})
    out = call(S, P + "/plan", plan, "PUT")
    call(S, P + "/start-video", {"file": "refs/videos/source.mp4"}, "PUT")
    t1 = call(S, P + "/generate", {"clip": 1, "branch": "b1", "line": True, "random": True}).get("take_id")
    t2 = call(S, P + "/generate", {"clip": 2, "branch": "b1", "line": True, "random": True}).get("take_id")
    run()
    rec = {t["id"]: t.get("record") or t for c in call(S, P + "/takes")["clips"] for t in c["takes"]}
    r2 = rec.get(t2) or {}
    raw2 = (r2.get("studio") or {}).get("raw_start")
    check("two edit takes made", t1 and t2 and raw2 is not None, (t1, t2, raw2))
    start2 = 48 + raw2                                   # segment from 2 s = frame 48

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
            page = await b.new_page(viewport={"width": 1600, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue'); localStorage.removeItem('encore.compareMode')")
            await page.reload(); await page.wait_for_timeout(2000)
            await takes_screen(page); await page.wait_for_timeout(1500)
            await page.dblclick(f".tk-card[data-take='{t2}'] img, .tk-card[data-take='{t2}'] video"); await page.wait_for_timeout(800)
            modes = await page.eval_on_selector_all(".tk-cmp-modes button", "e => e.map(x => [x.dataset.mode, x.classList.contains('active')])")
            check("viewer of an edit take: three modes, « edited » first", modes == [["edited", True], ["side", False], ["curtain", False]], modes)
            check("…« edited »: the original hidden", not await page.locator(".tk-cmp-left").is_visible())
            await page.click(".tk-cmp-modes button[data-mode='side']")
            for _ in range(60):
                if await page.evaluate("document.querySelector('.tk-cmp-orig').dataset.state === 'ready'"): break
                await page.wait_for_timeout(300)
            src = await page.evaluate("document.querySelector('.tk-cmp-orig').getAttribute('src')")
            check("« side by side »: the original passage is made (the take's own, at its size)", src and f"_{start2}_{start2 + 209}_512x288.mp4" in src, src)
            files = [os.path.join(dp, n) for dp, _d, ns in os.walk(PR) for n in ns if n.endswith(f"_{start2}_{start2 + 209}_512x288.mp4")]
            w, hh, n = probe(files[0]) if files else (0, 0, 0)
            check("…its file: the take's size, its frame count", (w, hh, n) == (512, 288, 209), (files, w, hh, n))
            first = frame_mean(files[0], 0, 512, 288) if files else None
            want = frame_mean(SRC, start2, 512, 288, framed=True)
            late = frame_mean(files[0], 208, 512, 288) if files else None
            want_late = frame_mean(SRC, start2 + 208, 512, 288, framed=True)
            check("…frame for frame the source from the take's start (red, then blue)", first and all(abs(a - b) < 6 for a, b in zip(first, want))
                  and all(abs(a - b) < 6 for a, b in zip(late, want_late)) and first[0] > 150 and late[2] > 150, (first, want, late, want_late))
            boxes = await page.evaluate("""[...document.querySelectorAll('.tk-cmp-pane')].map(p => { const r = p.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.width)]; })""")
            check("…the original on the left, the edited on the right, side by side", len(boxes) == 2 and boxes[0][0] < boxes[1][0] and abs(boxes[0][1] - boxes[1][1]) <= 2
                  and boxes[0][0] + boxes[0][1] <= boxes[1][0] + 1, boxes)
            await page.evaluate("document.querySelector('.tk-cmp-edit').play()"); await page.wait_for_timeout(1500)
            sync = await page.evaluate("[document.querySelector('.tk-cmp-edit').currentTime, document.querySelector('.tk-cmp-orig').currentTime, document.querySelector('.tk-cmp-orig').paused, document.querySelector('.tk-cmp-orig').muted]")
            check("…played together, the original silent", sync[0] > 0.5 and abs(sync[0] - sync[1]) < 0.15 and not sync[2] and sync[3], sync)
            await page.evaluate("const v = document.querySelector('.tk-cmp-edit'); v.pause(); v.currentTime = 5.0"); await page.wait_for_timeout(700)
            sync = await page.evaluate("[document.querySelector('.tk-cmp-edit').currentTime, document.querySelector('.tk-cmp-orig').currentTime, document.querySelector('.tk-cmp-orig').paused]")
            check("…paused and moved together", abs(sync[0] - 5.0) < 0.05 and abs(sync[1] - 5.0) < 0.1 and sync[2], sync)
            # the curtain
            await page.click(".tk-cmp-modes button[data-mode='curtain']"); await page.wait_for_timeout(400)
            check("« curtain »: the bar and the play controls", await page.locator(".tk-cmp-bar").is_visible() and await page.locator(".tk-cmp-controls").is_visible())
            stage = await page.locator(".tk-cmp-stage").bounding_box()
            bar = await page.locator(".tk-cmp-bar").bounding_box()
            await page.mouse.move(bar["x"] + bar["width"] / 2, bar["y"] + bar["height"] / 2); await page.mouse.down()
            await page.mouse.move(stage["x"] + stage["width"] * 0.25, bar["y"] + bar["height"] / 2, steps=5); await page.mouse.up()
            split = await page.evaluate("getComputedStyle(document.querySelector('.tk-cmp-stage')).getPropertyValue('--split')")
            check("…the bar dragged to a quarter", split.strip().endswith("%") and abs(float(split.strip()[:-1]) - 25) < 2, split)
            clip = await page.evaluate("getComputedStyle(document.querySelector('.tk-cmp-left')).clipPath")
            check("…the original shows left of it only", "inset" in clip, clip)
            await page.click(".tk-cmp-play"); await page.wait_for_timeout(800)
            check("…its ▶ plays both", await page.evaluate("!document.querySelector('.tk-cmp-edit').paused && !document.querySelector('.tk-cmp-orig').paused"))
            await page.screenshot(path="out/t1_curtain.png") if os.path.isdir("out") else None
            await page.keyboard.press("Escape"); await page.wait_for_timeout(400)
            await page.dblclick(f".tk-card[data-take='{t1}'] img, .tk-card[data-take='{t1}'] video"); await page.wait_for_timeout(800)
            mode = await page.evaluate("document.querySelector('.tk-cmp').dataset.mode")
            check("reopened: the last mode (« curtain »)", mode == "curtain", mode)
            await page.keyboard.press("Escape")
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
