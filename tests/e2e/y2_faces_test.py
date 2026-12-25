"""0.61: faces refined (ComfyUI-H3-FaceRefine). A take's faces clicked (a point on one of its frames each, a strength
each): one ComfyUI run, one pass per face (track and crop on a 512 canvas from the click, regenerate at low denoise with
the take's prompt, pictures and sound held, stitch back), chained; kept in faces/ with the take's own sound, its list of
faces and a detection video per face. Adding a face: one pass more on the refined version; changing one: all again from
the take. The pack or the detector missing: said. The assembly and the ×2 start from the refined version; a ×2 made
before goes to the trash; the trash takes and gives back a refined version; a duplicated branch copies it. The page: ☺ on
a card, the window (click on the picture, a numbered dot, a strength, « Refine »), the badge, before / after."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen, restart_mock  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8276"; M = "http://127.0.0.1:8771"; P = "/api/projects/rue"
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
def jobs():
    return call(S, P + "/jobs")["jobs"]
def run():
    for _ in range(150):
        time.sleep(0.5); call(M, "/test/run", {})
        js = jobs()
        if js and all(j["status"] in ("done", "error", "cancelled") for j in js): break
    return jobs()
def probe(file):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height,codec_type:format=duration", "-of", "json", file],
                         capture_output=True, text=True).stdout
    d = json.loads(out or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
    return v.get("width"), v.get("height"), float((d.get("format") or {}).get("duration") or 0), any(s.get("codec_type") == "audio" for s in d.get("streams", []))
def saturation(file, at=0.2, half=None):
    """The mean saturation of a frame, or of its left or right half (the mock's refined videos are grey: 0, and its
    mask of the faces is the left half)."""
    crop = {"left": "crop=iw/2:ih:0:0,", "right": "crop=iw/2:ih:iw/2:0,"}.get(half, "")
    err = subprocess.run(["ffmpeg", "-v", "info", "-ss", str(at), "-i", file, "-frames:v", "1", "-vf", crop + "signalstats,metadata=print",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    for line in err.splitlines():
        if "lavfi.signalstats.SATAVG=" in line:
            return float(line.split("=")[-1])
    return None
def sound_sha(file):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", file, "-map", "0:a:0", "-c", "copy", "-f", "hash", "-hash", "md5", "-"],
                          capture_output=True, text=True).stdout.strip()

restart_mock()
root = tmp("h3s_y2"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en",
                                        "mobile_page": True, "mobile_port": 8278}, open(cfg, "w"))
MOB = "http://127.0.0.1:8278"
os.makedirs(os.path.join(ENCORE, "tests", "e2e", "out"), exist_ok=True)
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8276", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL,
                       stderr=open(os.path.join(ENCORE, "tests", "e2e", "out", "y2_srv.log"), "w"))
time.sleep(1.5)
PR = f"{root}/projets/rue"
try:
    call(M, "/test/hide", {"names": []})
    call(S, "/api/config", {"faces_plus": False})
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    call(S, P + "/branches/b1", {"width": 480, "height": 272}, "PUT")
    t = {}
    for k in (1, 2):
        t[k] = call(S, P + "/generate", {"clip": k, "branch": "b1", "line": True, "random": True}).get("take_id")
    run()
    take1 = f"{PR}/takes/clip_001/{t[1]}.mp4"
    st = call(S, P + "/faces")
    check("ComfyUI can refine faces (pack, MultiRef, detector); nothing refined yet",
          (st.get("available") or {}).get("ok") and st["available"].get("detector") == "face_yolov8m.pt" and st.get("takes") == {}
          and st.get("strength") == 0.9, st)
    # what is missing, said
    call(M, "/test/hide", {"names": ["H3FaceTrackCrop", "H3FaceStitch"]})
    no = call(S, P + "/faces", {"take": t[1], "faces": [{"x": 100, "y": 80, "frame": 10, "strength": 0.9}]})
    check("without the FaceRefine pack: refused, its nodes named", no.get("HTTP") == 400 and "H3FaceTrackCrop" in (no.get("error") or ""), no)
    call(M, "/test/hide", {"names": ["face_yolov8m.pt"]})
    no = call(S, P + "/faces", {"take": t[1], "faces": [{"x": 100, "y": 80, "frame": 10, "strength": 0.9}]})
    check("without the face detector: refused, the file named", no.get("HTTP") == 400 and "face_yolov8m.pt" in (no.get("error") or ""), no)
    call(M, "/test/hide", {"names": []})
    for bad, why in (([], "none"), ([{"x": 5000, "y": 80, "frame": 10}], "outside the picture"), ([{"x": 10, "y": 10, "frame": 5000}], "after the take"),
                     ([{"x": 10, "y": 10, "frame": 1, "strength": 1.5}], "too strong"), ([{"x": 10, "y": 10, "frame": 1, "strength": 0.1}], "too weak")):
        r = call(S, P + "/faces", {"take": t[1], "faces": bad})
        check(f"a wrong list refused ({why})", r.get("HTTP") == 400, r)
    # ---------------- one face
    j = call(S, P + "/faces", {"take": t[1], "faces": [{"x": 100, "y": 80, "frame": 10, "strength": 0.9}]})
    check("one face: a job of its own, one pass", j.get("kind") == "faces" and j.get("source_take") == t[1] and j.get("faces") == 1, j)
    run()
    w0, h0, d0, _ = probe(take1)
    rw = 960            # the size of the take's record (the mock's video is smaller): the clicks are scaled to the video
    sx = lambda x: int(round(x * w0 / rw))  # noqa: E731
    cap = call(M, "/test/cap", {}).get("faces_run") or {}
    wf = json.load(open(tmp("mock_last_prompt.json")))
    kinds = {n["class_type"] for n in wf.values()}
    p1 = (cap.get("passes") or [{}])[0]
    check("…the pass: from the click (closest_to_xy, X, Y, frame), a 512 canvas, followed by its own face (no reference image)",
          len(cap.get("passes") or []) == 1 and p1.get("X") == sx(100) and p1.get("Y") == int(round(80 * h0 / 544)) and p1.get("frame") == 10 and p1.get("select") == "closest_to_xy"
          and p1.get("canvas") == [512, 512, "manual"] and not p1.get("identity_reference") and p1.get("detector") == "face_yolov8m.pt", cap)
    v = (cap.get("v2v") or [{}])[0]
    sched = [n["inputs"] for n in wf.values() if n["class_type"] == "BasicScheduler"]
    check("…MultiRef's mask gives the strength (mode spatial, a mask video per face, as many frames as the crops), the take's sound held, 4 steps at denoise 1.0",
          v.get("mode") == "spatial" and v.get("has_mask") and v.get("audio_strength") == 0.0 and v.get("has_audio")
          and len(cap.get("strength_videos") or []) == 1 and str(cap["strength_videos"][0]).endswith(".mp4") and isinstance((cap.get("strength_caps") or [0])[0], list)
          and sched == [{"model": sched[0]["model"], "scheduler": "simple", "steps": 4, "denoise": 1.0}], (v, sched, cap.get("strength_videos"), cap.get("strength_caps")))
    r2v = cap.get("r2v") or {}
    check("…the take's prompt and its pictures", "<Picture 1>" in (r2v.get("prompt") or "") and len(r2v.get("images") or []) == 2, r2v)
    check("…MultiRef's V2V, FaceRefine's track and stitch, the take's models", {"H3V2VGranularFractionalDenoise", "H3FaceTrackCrop", "H3FaceStitch",
          "LoraLoaderModelOnly", "MiniMaxH3SigmaShift"} <= kinds, sorted(kinds))
    check("…the video sent with its sound followed by a little silence (.mkv)", str(cap.get("video") or "").endswith(".mkv"), cap.get("video"))
    ref = f"{PR}/faces/{t[1]}.mp4"
    w1, h1, d1, a1 = probe(ref) if os.path.isfile(ref) else (0, 0, 0, False)
    check("…kept in faces/: same size, as long, with the take's own sound", (w1, h1) == (w0, h0) and abs(d1 - d0) < 0.15 and a1
          and sound_sha(ref) == sound_sha(take1), (w0, h0, d0, w1, h1, d1, a1))
    check("…its detection video", os.path.isfile(f"{PR}/faces/{t[1]}_detect1.mp4"))
    # 0.61.1: only the faces change
    check("…the mask of the faces pasted: the same stitch, white crops on a black picture of the take's size, no colour match",
          cap.get("stitch") == [{"colour_match": 1.0, "on_black": False}, {"colour_match": 0.0, "on_black": True}]
          and {"width": w0, "height": h0, "color": 0} in (cap.get("empty") or []) and {"width": 512, "height": 512, "color": 0xFFFFFF} in (cap.get("empty") or [])
          and os.path.isfile(f"{PR}/faces/{t[1]}_mask.mp4"), (cap.get("stitch"), cap.get("empty"), w0, h0, os.path.isfile(f"{PR}/faces/{t[1]}_mask.mp4")))
    check("…only the faces change: the mask's area from ComfyUI (grey in the mock), the rest is the take's own pixels",
          saturation(ref, 0.5, "left") is not None and saturation(ref, 0.5, "left") < 1 and abs((saturation(ref, 0.5, "right") or 0) - (saturation(take1, 0.5, "right") or 0)) < 1.5,
          (saturation(ref, 0.5, "left"), saturation(ref, 0.5, "right"), saturation(take1, 0.5, "right")))
    dil = sorted({n["inputs"]["mask_dilation"] for n in wf.values() if n["class_type"] == "H3FaceStitch" and n["inputs"]["paste_region"] == "face_only"})
    check("…0.62.2: the margin around the face's box (80 canvas px by default), the same for the picture and its mask", dil == [80], dil)
    cm = call(S, "/api/config", {"faces_margin": 120}); cm2 = call(S, "/api/config", {"faces_margin": 999})
    check("…the margin's setting: kept, held in its bounds (0 to 256)", cm.get("faces_margin") == 120 and cm2.get("faces_margin") == 256,
          (cm.get("faces_margin"), cm2.get("faces_margin")))
    call(S, "/api/config", {"faces_margin": 80})
    check("…the references at the take's size setting (max by default)", r2v.get("ref_image_size") == "max", r2v.get("ref_image_size"))
    # 0.62: an analysis first, then the refinement with a strength mask per face
    runs = call(M, "/test/cap", {}).get("faces_runs") or []
    check("…two runs: the analysis (no H3), then the refinement", runs[-2:] == ["analyse", "refine"], runs)
    sheet1 = call(S, P + "/faces")["takes"][t[1]]
    curve = (sheet1.get("curves") or [{}])[0]
    total1 = sum(1 for _ in range(int(sheet1.get("frames") or 0)))
    check("…its curves kept, one value per frame: small faces (the mock's crop window, 20 to 130 px), full strength 0.90, whole paste",
          len(curve.get("strength") or []) == total1 > 0 and set(curve["strength"]) == {0.9} and set(curve.get("weight") or []) == {1.0},
          (total1, (curve.get("strength") or [])[:5], (curve.get("weight") or [])[:5]))
    sys.path.insert(0, ENCORE)
    from encore import faces as F
    flat = lambda side, k=0: F.curves([side] * 30, 0.9)[k][15]  # noqa: E731
    check("the curves: full strength while the crop is magnified twice or more, 0.30 once it is not, the log in between; the paste gone under ×0.9",
          flat(200) == 0.9 and flat(256) == 0.9 and abs(flat(362) - 0.6) < 0.01 and flat(512) == 0.3 and flat(700) == 0.3
          and flat(400, 1) == 1.0 and flat(512, 1) == 0.5 and flat(600, 1) == 0.0, [flat(x) for x in (200, 256, 362, 512, 700)] + [flat(x, 1) for x in (400, 512, 600)])
    near = lambda side, n, s=0.9: F.curves([side] * 30, s, n)[0][15]  # noqa: E731
    check("…the strength near set face by face: 0.50 once the crop is not magnified, the full strength kept on a small face, never above the strength",
          near(700, 0.5) == 0.5 and near(200, 0.5) == 0.9 and near(700, 0.8, 0.6) == 0.6, [near(700, 0.5), near(200, 0.5), near(700, 0.8, 0.6)])
    sm = F.curves([100] * 20 + [700] * 20, 0.9)
    check("…smoothed in time (no jump from one frame to the next)", max(abs(a - b) for a, b in zip(sm[0], sm[0][1:])) < 0.1, sm[0][15:25])
    check("…its colour tags kept", "bt709" not in subprocess.run(["ffmpeg", "-hide_banner", "-i", take1], capture_output=True, text=True).stderr
          or "bt709" in subprocess.run(["ffmpeg", "-hide_banner", "-i", ref], capture_output=True, text=True).stderr)
    st = call(S, P + "/faces")
    check("…listed with its face (0.62.3: its strength near, 0.30 by default)",
          (st.get("takes") or {}).get(t[1], {}).get("faces") == [{"x": 100, "y": 80, "frame": 10, "strength": 0.9, "near": 0.3}], st.get("takes"))
    # 0.62.6: the mobile page's ⓘ Infos of the refinement: the take it refines, its prompt, its faces
    fj = next((f for f in call(S, "/api/queue").get("finished") or [] if f.get("kind") == "faces" and f.get("status") == "done"), {})
    inf = call(MOB, "/api/info/" + fj.get("id", "x"))
    check("mobile ⓘ Infos of a refinement: the take refined, its prompt, its face (strength, near)",
          inf.get("take") == t[1] and "<Picture" in (inf.get("prompt") or "") and (inf.get("faces") or [{}])[0].get("near") == 0.3, inf)
    check("…its sizes kept with its curves (0.62.3: the values shown in before / after)",
          len(curve.get("sizes") or []) == total1 and all(isinstance(v, (int, float)) for v in curve["sizes"]), (curve.get("sizes") or [])[:5])
    same = call(S, P + "/faces", {"take": t[1], "faces": [{"x": 100, "y": 80, "frame": 10, "strength": 0.9, "near": 0.3}]})
    check("the same list again: nothing to do", same.get("HTTP") == 400, same)
    # ---------------- a face added: one pass on the refined version
    two = [{"x": 100, "y": 80, "frame": 10, "strength": 0.9, "near": 0.3}, {"x": 300, "y": 120, "frame": 40, "strength": 0.8, "near": 0.3}]
    j = call(S, P + "/faces", {"take": t[1], "faces": two})
    run()
    cap = call(M, "/test/cap", {}).get("faces_run") or {}
    check("…its mask still there (both faces)", os.path.isfile(f"{PR}/faces/{t[1]}_mask.mp4"))
    check("a face added: one pass, on the refined version, its own detection video (2)", [(p["X"], p["frame"]) for p in cap.get("passes") or []] == [(sx(300), 40)]
          and os.path.isfile(f"{PR}/faces/{t[1]}_detect2.mp4") and os.path.isfile(f"{PR}/faces/{t[1]}_detect1.mp4")
          and cap.get("video") != None, cap)
    check("…the list: both faces", call(S, P + "/faces")["takes"][t[1]]["faces"] == two)
    # ---------------- a face changed: all again from the take
    changed = [dict(two[0], strength=0.6), two[1]]
    # 0.62.3: the strength near: in its bounds, brought down to the strength
    low = call(S, P + "/faces", {"take": t[1], "faces": [dict(two[0], near=0.05)]})
    check("the strength near: out of its bounds (0.05), refused", low.get("HTTP") == 400, low)
    call(S, P + "/faces", {"take": t[1], "faces": changed})
    run()
    cap = call(M, "/test/cap", {}).get("faces_run") or {}
    check("a face changed: both passes again, chained (the 2nd on the 1st's video)", [(p["X"], p["on"]) for p in cap.get("passes") or []] == [(sx(100), 0), (sx(300), 1)], cap)
    # ---------------- a run that fails keeps the version there
    call(S, P + "/faces", {"take": t[1], "faces": changed + [{"x": 1, "y": 5, "frame": 3, "strength": 0.9}]})
    js = run()
    check("a run that fails: an error, the refined version stays", any(x["kind"] == "faces" and x["status"] == "error" for x in js)
          and os.path.isfile(ref) and call(S, P + "/faces")["takes"][t[1]]["faces"] == changed, [(x["kind"], x["status"]) for x in js])
    # ---------------- the ×2 from the refined version; refined again: the old ×2 to the trash
    call(S, P + "/vsr", {"take": t[1], "scale": 2})
    run()
    up = f"{PR}/upscaled/{t[1]}_x2.mp4"
    check("×2 of a refined take: made from its refined version", os.path.isfile(up) and saturation(up, 0.5, "left") is not None and saturation(up, 0.5, "left") < 1
          and (saturation(take1, 0.5, "left") or 0) > 5, (saturation(up, 0.5, "left"), saturation(take1, 0.5, "left")))
    call(S, P + "/faces", {"take": t[1], "faces": [changed[0]]})
    run()
    ent = next((e for e in call(S, P + "/trash")["entries"] if e["kind"] == "upscaled"), None)
    check("refined again: the ×2 made before goes to the trash", not os.path.exists(up) and ent is not None, ent)
    # ---------------- the assembly takes the refined version
    call(S, P + "/assemble", {"clip": 2, "take": t[2], "branch": "b1"})
    run()
    ex = call(S, P + "/exports")["exports"][0]
    exf = f"{PR}/{ex['file']}"
    check("the assembly shows the refined take 1 (its faces grey in the mock), take 2 as it is", saturation(exf, 0.5, "left") is not None and saturation(exf, 0.5, "left") < 1
          and (saturation(exf, 0.5, "right") or 0) > 5 and (saturation(exf, d0 + 1.0, "left") or 0) > 5,
          (saturation(exf, 0.5, "left"), saturation(exf, 0.5, "right"), saturation(exf, d0 + 1.0, "left")))
    # 0.62.1: at the cut with clip 2 (which continues it), the faces blended over 8 frames: the same moments on both sides
    cut = int(call(S, P + "/faces")["takes"][t[1]].get("frames") or 0)
    def sat(file, frame):
        """The saturation of the left half of one frame (picked by its number, not by seeking)."""
        err = subprocess.run(["ffmpeg", "-v", "info", "-i", file, "-vf", f"select=eq(n\\,{int(frame)}),crop=iw/2:ih:0:0,signalstats,metadata=print",
                              "-f", "null", "-"], capture_output=True, text=True).stderr
        found = [float(x.split("=")[-1]) for x in err.splitlines() if "lavfi.signalstats.SATAVG=" in x]
        return found[0] if found else None
    check("the faces blended at the cut with the clip that continues it: refined 9 frames before, mostly the next take's face on the last one",
          cut > 20 and (sat(exf, cut - 10) or 99) < 1 and (sat(exf, cut - 1) or 0) > 0.6 * (sat(exf, cut + 2) or 99) > 0,
          (cut, sat(exf, cut - 10), sat(exf, cut - 5), sat(exf, cut - 1), sat(exf, cut + 2)))
    c0 = call(S, "/api/config", {"faces_blend": 0})
    call(S, P + "/assemble", {"clip": 2, "take": t[2], "branch": "b1"}); run()
    ex0 = f"{PR}/{call(S, P + '/exports')['exports'][0]['file']}"
    check("blend set to 0: a plain cut (the last frame before it still refined)", c0.get("faces_blend") == 0 and ex0 != exf
          and (sat(ex0, cut - 1) if sat(ex0, cut - 1) is not None else 99) < 1, (c0.get("faces_blend"), sat(ex0, cut - 1)))
    check("…the length unchanged by the blend", abs(probe(exf)[2] - probe(ex0)[2]) < 0.02, (probe(exf)[2], probe(ex0)[2]))
    call(S, "/api/config", {"faces_blend": 8})
    # ---------------- a duplicate copies it
    dup = call(S, P + "/branches", {"how": "clips", "source": "b1", "leaf": t[2], "keep": [1, 2]})
    c1 = (dup.get("copies") or {}).get("1")
    check("a duplicated branch: the copy of take 1 has its refined version", c1 and os.path.isfile(f"{PR}/faces/{c1}.mp4")
          and call(S, P + "/faces")["takes"].get(c1, {}).get("faces") == [changed[0]], dup.get("copies"))

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1600, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(2000)
            await takes_screen(page); await page.wait_for_timeout(1500)
            card1, card2 = f".tk-card[data-take='{t[1]}'][data-band='b1']", f".tk-card[data-take='{t[2]}'][data-band='b1']"
            check("take card: the ☺ badge on the refined take only", await page.locator(card1 + " .tk-faces-badge").count() == 1
                  and await page.locator(card2 + " .tk-faces-badge").count() == 0)
            # the window on take 2: click a face, a dot, a strength, refine
            await page.hover(card2); await page.click(card2 + " .tk-faces-btn"); await page.wait_for_timeout(1200)
            check("☺ opens the window, nothing chosen yet, « Refine » greyed", await page.locator(".tk-faces-box").count() == 1
                  and await page.locator(".tk-faces-dot").count() == 0 and await page.locator(".tk-faces-go").is_disabled())
            await page.evaluate("() => { const s = document.querySelector('.tk-faces-seek'); s.value = 12; s.dispatchEvent(new Event('input')); }")
            await page.wait_for_timeout(500)
            box = await page.locator(".tk-faces-stage").bounding_box()
            await page.mouse.click(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.5); await page.wait_for_timeout(400)
            dots = await page.eval_on_selector_all(".tk-faces-dot", "e => e.map(x => [x.textContent, x.classList.contains('here')])")
            note = await page.inner_text(".tk-faces-note")
            check("a click: dot 1, on this frame; « 1 face(s): every pass… »", dots == [["1", True]] and "1 face(s)" in note
                  and not await page.locator(".tk-faces-go").is_disabled(), (dots, note))
            await page.evaluate("() => { const r = document.querySelector('.tk-faces-strength'); r.value = 0.5; r.dispatchEvent(new Event('input')); }")
            nears = await page.evaluate("() => { const r = document.querySelector('.tk-faces-near'); const a = r.value; r.value = 0.8; r.dispatchEvent(new Event('input'));"
                                        " const b = r.value; r.value = 0.4; r.dispatchEvent(new Event('input')); return [a, b, r.value]; }")
            check("the strength near: 0.30, brought down to the strength (0.5), then 0.40", nears == ["0.3", "0.5", "0.4"], nears)
            await page.click(".tk-faces-go"); await page.wait_for_timeout(800)
            q = [x for x in jobs() if x["kind"] == "faces" and x["status"] == "queued"]
            check("« Refine »: the job queued", len(q) == 1 and q[0]["source_take"] == t[2], q)
            run()
            for _ in range(20):
                await page.wait_for_timeout(500)
                if await page.locator(card2 + " .tk-faces-badge").count():
                    break
            sheet = call(S, P + "/faces")["takes"].get(t[2]) or {}
            f = (sheet.get("faces") or [{}])[0]
            check("…made: the click where it was (a quarter across, half down), frame 12, strength 0.5",
                  abs(f.get("x", -99) - 240) <= 4 and abs(f.get("y", -99) - 272) <= 4 and f.get("frame") == 12 and f.get("strength") == 0.5
                  and f.get("near") == 0.4, sheet)
            check("…the badge on its card", await page.locator(card2 + " .tk-faces-badge").count() == 1,
                  [(x["kind"], x["status"], x.get("phase"), x.get("error")) for x in jobs() if x["kind"] == "faces"][-2:])
            # the window again: the dot there; a second click = one pass more
            await page.hover(card2); await page.click(card2 + " .tk-faces-btn"); await page.wait_for_timeout(1200)
            check("the window again: its face there (dot 1), nothing changed", await page.locator(".tk-faces-dot").count() == 1
                  and "Nothing changed" in await page.inner_text(".tk-faces-note") and await page.locator(".tk-faces-go").is_disabled())
            await page.mouse.click(box["x"] + box["width"] * 0.75, box["y"] + box["height"] * 0.3); await page.wait_for_timeout(400)
            check("…a second face: « 1 more face(s): one pass more »", "1 more face(s)" in await page.inner_text(".tk-faces-note"))
            await page.click(".tk-faces-row:nth-child(2) .tk-faces-remove"); await page.wait_for_timeout(300)
            check("…removed: nothing changed again", "Nothing changed" in await page.inner_text(".tk-faces-note"))
            # before / after
            await page.click(".tk-faces-open-cmp"); await page.wait_for_timeout(1500)
            modes = await page.eval_on_selector_all(".tk-faces-compare .tk-cmp-modes button", "e => e.map(x => x.textContent)")
            srcs = await page.evaluate("() => [...document.querySelectorAll('.tk-faces-compare video')].map(v => v.currentSrc || v.src)")
            check("before / after: refined, side by side, curtain; the refined version and the take", modes == ["Refined", "Side by side", "Curtain"]
                  and any(f"/faces/{t[2]}.mp4" in s for s in srcs) and any(f"/takes/clip_002/{t[2]}.mp4" in s for s in srcs), (modes, srcs))
            await page.click(".tk-faces-compare .tk-cmp-modes button[data-mode='curtain']"); await page.wait_for_timeout(300)
            check("…the curtain", await page.get_attribute(".tk-faces-compare .tk-cmp", "data-mode") == "curtain")
            vals = await page.inner_text(".tk-faces-compare .tk-faces-values")
            check("…the values of the frame shown: its number, the face's strength, paste and magnification (0.62.3)",
                  "Frame " in vals and "Face 1: strength 0.50 · paste 1.00 · magnified " in vals, vals)
            await page.keyboard.press("Escape"); await page.wait_for_timeout(300)
            # to the trash from the window, and back
            await page.click(".tk-faces-del"); await page.wait_for_timeout(500)
            await page.click(".h3-dlg .h3-dlg-buttons .danger-fill")
            await page.wait_for_timeout(1500)
            check("🗑 in the window: the refined version to the trash, the badge gone, the take stays",
                  not os.path.exists(f"{PR}/faces/{t[2]}.mp4") and os.path.isfile(f"{PR}/takes/clip_002/{t[2]}.mp4")
                  and await page.locator(card2 + " .tk-faces-badge").count() == 0)
            ent = next((e for e in call(S, P + "/trash")["entries"] if e["kind"] == "faces"), None)
            call(S, P + f"/trash/{ent['id']}/restore", {}) if ent else None
            check("…given back by the trash", ent and os.path.isfile(f"{PR}/faces/{t[2]}.mp4") and call(S, P + "/faces")["takes"].get(t[2]), ent)
            # 0.71: ComfyUI-H3-FaceRefine-Plus (Stitch Plus + Flow Lock + Tone Match + VHS_LoadVideoFFmpeg)
            call(S, "/api/config", {"faces_plus": True, "faces_tonematch": True})
            st_plus = call(S, P + "/faces")
            av_plus = st_plus.get("available") or {}
            check("0.71: FaceRefine Plus detected automatically (Stitch Plus, Flow Lock, Tone Match, FFmpeg loader)",
                  av_plus.get("ok") and av_plus.get("plus") and av_plus.get("plus_tonematch") and av_plus.get("plus_ffmpeg")
                  and st_plus.get("plus_enabled") is True and st_plus.get("tonematch_enabled") is True, st_plus)
            # Re-open Faces dialog on clip 2 and verify FaceRefine Plus active indicator is shown
            await page.evaluate("H3Takes.rescan()"); await page.wait_for_timeout(1200)
            await page.hover(card2); await page.click(card2 + " .tk-faces-btn"); await page.wait_for_timeout(1000)
            plus_txt = await page.inner_text(".tk-faces-plus-status")
            check("0.71: Faces dialog displays FaceRefine Plus active badge", "FaceRefine Plus" in plus_txt and "Tone Match" in plus_txt, plus_txt)
            await page.keyboard.press("Escape"); await page.wait_for_timeout(300)
            # Run a FaceRefine Plus refinement on clip 1 (changed strength so it re-runs from take 1)
            jp = call(S, P + "/faces", {"take": t[1], "faces": [{"x": 100, "y": 80, "frame": 10, "strength": 0.85}]})
            check("0.71: FaceRefine Plus job queued", jp.get("kind") == "faces", jp)
            run()
            wf_plus = json.load(open(tmp("mock_last_prompt.json")))
            kinds_plus = {n["class_type"] for n in wf_plus.values()}
            cap_plus = call(M, "/test/cap", {}).get("faces_run") or {}
            sheet_plus = call(S, P + "/faces")["takes"].get(t[1]) or {}
            check("0.71: FaceRefine Plus workflow wires H3FaceStitchPlus (freq_sep), H3FaceFlowLock, H3FaceToneMatch & VHS_LoadVideoFFmpeg",
                  {"H3FaceStitchPlus", "H3FaceFlowLock", "H3FaceToneMatch", "VHS_LoadVideoFFmpeg"} <= kinds_plus
                  and "H3FaceStitch" not in kinds_plus
                  and cap_plus.get("stitch_plus") == [{"tone_mode": "freq_sep", "mask_dilation": 80, "on_black": False},
                                                      {"tone_mode": "none", "mask_dilation": 80, "on_black": True}]
                  and len(cap_plus.get("flowlock") or []) == 1
                  and cap_plus.get("tonematch") == [{"lip_fix": True, "face_detector": "face_yolov8m.pt"}]
                  and sheet_plus.get("plus") is True and sheet_plus.get("tonematch") is True,
                  (sorted(kinds_plus), cap_plus.get("stitch_plus"), cap_plus.get("flowlock"), cap_plus.get("tonematch"), sheet_plus.get("plus")))
            # Config toggles faces_plus / faces_tonematch work via /api/config
            cp1 = call(S, "/api/config", {"faces_plus": False, "faces_tonematch": False})
            cp2 = call(S, "/api/config", {"faces_plus": True, "faces_tonematch": True})
            check("0.71: faces_plus and faces_tonematch settings persist in /api/config",
                  cp1.get("faces_plus") is False and cp1.get("faces_tonematch") is False
                  and cp2.get("faces_plus") is True and cp2.get("faces_tonematch") is True, (cp1, cp2))
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
    # a take to the trash takes its refined version with it
    gone = call(S, P + "/takes/delete", {"take": t[2], "confirm": True})
    check("a take to the trash takes its refined version", gone.get("deleted") and not os.path.exists(f"{PR}/faces/{t[2]}.mp4"), gone)
    ent = next(e for e in call(S, P + "/trash")["entries"] if e["kind"] == "take")
    call(S, P + f"/trash/{ent['id']}/restore", {})
    check("…and gives it back", os.path.isfile(f"{PR}/faces/{t[2]}.mp4") and os.path.isfile(f"{PR}/faces/{t[2]}.json"))
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
