"""0.56: « tampon de fin » (Geiru drop), a setting of the branch: each clip is generated 17 frames longer (the last one
too), the take records it (studio.tail, studio.context); the clip after it continues from the end of its planned part:
the latent sent to it is cut back (video and audio steps of the planned length). The take's file keeps everything (the
« long version »); the assembly takes the planned part only; thumbnails and the viewer show the planned part (the
« short version »), the viewer's « Long version » button shows the whole file with its parts marked. A take made
without it is never cut; a branch copied keeps the setting; the song gets silence after its end (music video)."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
sys.path.insert(0, ENCORE); from encore import latents, prepare, workflows  # noqa: E402
from pathlib import Path  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8262"; M = "http://127.0.0.1:8771"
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
        jobs = call(S, P + "/jobs")["jobs"]
        if jobs and all(j["status"] in ("done", "error", "cancelled") for j in jobs): break
    return call(S, P + "/jobs")["jobs"]
def make(body):
    r = call(S, P + "/generate", dict({"clip": 1, "branch": "b1", "random": True}, **body))
    run()
    return r, json.load(open(tmp("mock_last_prompt.json"))), call(M, "/test/cap", {})
def record(take_id):
    for c in call(S, P + "/takes")["clips"]:
        for t in c["takes"]:
            if t["id"] == take_id:
                return t.get("record") or t
    return {}
def frames_of(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", "stream=nb_read_frames",
                          "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip()
    return int(out or 0)
def mask_values(path, frames):
    """The red value of each picture of a mask video (0..255)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    size = len(raw) // max(1, frames)
    return [raw[k * size] for k in range(frames)] if raw else []
def expected_mask(frames, context, tail):
    values = prepare._audio_mask(frames, context, tail, 8, prepare.SILENT_FADE_FRAMES)
    total = frames + tail
    return [round(255 * values[min(len(values) - 1, max(0, int(round((f + 0.5) * len(values) / total - 0.5))))]) for f in range(total)]
def duration_of(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip()
    return float(out or 0)

root = tmp("h3s_u1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8262", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("u1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
PROJ = root + "/projets/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    br = call(S, P)["branches"][0]
    check("a branch starts with the end buffer off", br.get("geiru") is False, br)
    out = call(S, P + "/branches/b1", {"geiru": True}, "PUT")
    check("switched on", out.get("branch", {}).get("geiru") is True, out)

    # clip 1 (a scene start): 209 planned frames, generated 226
    r1, wf, cap = make({"line": True})
    # 0.58: free mode: the buffer's sound is kept silent (a silence encoded in place of the target's sound, a mask)
    sil = (cap.get("clip_info") or {}).get("silent_tail") or {}
    check("free mode: the buffer is silent — a silence encoded and a mask on the sound", sil.get("silence") and sil.get("mask") and sil.get("mask_frames") == 226
          and wf["25"]["inputs"]["latent_image"] == ["86", 0] and wf["86"]["inputs"]["latent"] == ["83", 0], (sil, wf["25"]["inputs"]["latent_image"]))
    wav = prepare._cache(Path(PROJ), ("silence", latents.audio_steps(226)), ".wav")
    check("…the silence lasts the whole clip with its buffer (377 audio steps)", abs(duration_of(str(wav)) - 377 * 800 / 32000) < 0.002, duration_of(str(wav)))
    mk = prepare._cache(Path(PROJ), ("silent_tail_mask", 209, 0, 17, 8, prepare.SILENT_FADE_FRAMES), ".mp4")
    got, want = mask_values(str(mk), 226), expected_mask(209, 0, 17)
    check("…the mask: the planned part generated, a 2-frame fade, the 17 frames of the buffer kept",
          len(got) == 226 and all(abs(a - b) <= 2 for a, b in zip(got, want)) and got[0] == 255 and got[205] == 255 and got[209:] == [0] * 17, (got[200:], want[200:]))
    check("clip 1 generated 17 frames longer (209 + 17)", wf["20"]["inputs"]["length"] == 226, wf["20"]["inputs"]["length"])
    rec1 = record(r1["take_id"])
    st1 = rec1.get("studio") or {}
    check("…the take records its planned frames, its tail and no context", rec1.get("frames") == 209 and st1.get("tail") == 17 and st1.get("context") == 0, (rec1.get("frames"), st1.get("tail"), st1.get("context")))
    mp4_1 = f"{PROJ}/takes/clip_001/{r1['take_id']}.mp4"
    lat_1 = f"{PROJ}/takes/clip_001/{r1['take_id']}.safetensors"
    check("…its file keeps everything (the long version: 226 frames)", os.path.isfile(mp4_1) and frames_of(mp4_1) == 226, frames_of(mp4_1) if os.path.isfile(mp4_1) else None)
    h1 = latents.check_av(lat_1)
    check("…and its latent too (226 frames)", h1["video"]["shape"][2] == latents.video_steps(226) and h1["audio"]["shape"][-1] == latents.audio_steps(226), (h1["video"]["shape"], h1["audio"]["shape"]))
    tp = call(S, P + f"/takes/1/{r1['take_id']}/plan")
    check("…its plan window says so", (tp.get("generation") or {}).get("tail") == 17, tp.get("generation"))

    # clip 2 continues it: the latent sent is cut back to 209 frames
    r2, wf, cap = make({"clip": 2, "line": True})
    loaded = ((cap.get("clip_info") or {}).get("loaded")) or {}
    sil = (cap.get("clip_info") or {}).get("silent_tail") or {}
    check("clip 2: the mask is set after the context (it holds the context's own release)", sil.get("after_context") is True
          and wf["19"]["inputs"]["latent"] == ["83", 0] and wf["86"]["inputs"]["latent"] == ["19", 0], (sil, wf.get("19", {}).get("inputs", {}).get("latent")))
    mk = prepare._cache(Path(PROJ), ("silent_tail_mask", 209, 39, 17, 8, prepare.SILENT_FADE_FRAMES), ".mp4")
    got, want = mask_values(str(mk), 226), expected_mask(209, 39, 17)
    check("…its mask: the context kept then released (as MultiRef does), the planned part generated, the buffer kept",
          len(got) == 226 and all(abs(a - b) <= 2 for a, b in zip(got, want)) and got[:30] == [0] * 30 and 0 < got[36] < 255 and got[60] == 255 and got[209:] == [0] * 17,
          (got[:45], want[:45]))
    check("clip 2 continues clip 1 from the end of its planned part: video steps of 209 frames",
          loaded.get("video", [0, 0, 0])[2] == latents.video_steps(209), loaded)
    check("…audio steps of 209 frames (what a take of 209 frames holds)", (loaded.get("audio") or [0])[-1] == latents.audio_steps(209), loaded)
    check("…a copy named _cut (the take's own latent is untouched)", "_cut.safetensors" in str((cap.get("ctx") or [None, None, ""])[2])
          and latents.check_av(lat_1)["video"]["shape"][2] == latents.video_steps(226), cap.get("ctx"))
    check("…clip 2 generated 17 frames longer too", wf["20"]["inputs"]["length"] == 226, wf["20"]["inputs"]["length"])
    st2 = record(r2["take_id"]).get("studio") or {}
    check("…it records its context (39) and its tail", st2.get("context") == 39 and st2.get("tail") == 17, st2)

    # off: clip 3 has no tail, but continues clip 2 (made with it) from its planned end
    call(S, P + "/branches/b1", {"geiru": False}, "PUT")
    r3, wf, cap = make({"clip": 3, "line": True})
    loaded = ((cap.get("clip_info") or {}).get("loaded")) or {}
    check("off: clip 3 generated at its length", wf["20"]["inputs"]["length"] == 209, wf["20"]["inputs"]["length"])
    check("…no silent buffer either", "86" not in wf and not (cap.get("clip_info") or {}).get("silent_tail"), sorted(wf))
    check("…it still continues clip 2 (made with a tail) from its planned end", loaded.get("video", [0, 0, 0])[2] == latents.video_steps(209), loaded)
    st3 = record(r3["take_id"]).get("studio") or {}
    check("…and records no tail", "tail" not in st3 and st3.get("context") == 39, st3)
    r4, wf, cap = make({"clip": 4, "line": True})
    check("a take made without it is never cut: clip 4 loads clip 3's own latent", "_cut" not in str((cap.get("ctx") or [None, None, ""])[2])
          and ((cap.get("clip_info") or {}).get("loaded") or {}).get("video", [0, 0, 0])[2] == latents.video_steps(209), cap.get("ctx"))

    # the assembly takes the planned parts only
    a = call(S, P + "/assemble", {"clip": 4, "take": r4["take_id"], "branch": "b1"})
    run()
    exp = call(S, P + "/exports")["exports"]
    name = exp[0]["file"].split("/")[-1][:-4] if exp else ""
    video = f"{PROJ}/exports/{name}.mp4"
    want = 209 + 3 * 0 + (209 - 39) + (209 - 39) + (175 - 39)
    check("the assembly: the planned parts only (685 frames)", os.path.isfile(video) and abs(frames_of(video) - want) <= 1, (a, frames_of(video) if os.path.isfile(video) else None))
    md = open(f"{PROJ}/exports/{name}.infos.md", encoding="utf-8").read() if exp else ""
    check("…its information mentions the buffer of the takes made with it", md.count("end buffer (17 extra frames generated") == 2, md[-600:])

    # a copied branch keeps the setting
    call(S, P + "/branches/b1", {"geiru": True}, "PUT")
    nb = call(S, P + "/branches", {"how": "copy", "source": "b1"})
    check("a copy of the branch keeps the setting", (nb.get("branch") or {}).get("geiru") is True, nb.get("branch"))

    # music video: silence after the song's end for a take made longer
    song = fixture("v20_song.wav")
    padded = prepare.shifted_song("ffmpeg", __import__("pathlib").Path(root), __import__("pathlib").Path(song), "sha_u1", 0, pad_frames=17)
    plain = prepare.shifted_song("ffmpeg", __import__("pathlib").Path(root), __import__("pathlib").Path(song), "sha_u1", 0)
    check("music video: the song gets a second of silence after its end", abs(duration_of(str(padded)) - duration_of(song) - 1.0) < 0.05 and str(plain) == song,
          (duration_of(str(padded)), duration_of(song)))

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
            page = await b.new_page(viewport={"width": 1500, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1500)
            # the branch window
            await page.evaluate("H3Branch.settings('b1'); 0"); await page.wait_for_timeout(1500)
            check("branch window: the setting on", await page.eval_on_selector(".br-geiru-on", "e => e.checked"))
            await page.uncheck(".br-geiru-on"); await page.wait_for_timeout(1200)
            check("…switched off there, saved", call(S, P)["branches"][0].get("geiru") is False)
            await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1500)
            # the thumbnail of clip 2 rests inside its planned part
            t2 = await page.evaluate(f"""(() => {{ const c = document.querySelector(".tk-card[data-take='{r2['take_id']}'] video");
                return c ? [c.currentTime, c.__span && c.__span.start, c.__span && c.__span.end] : null; }})()""")
            check("the thumbnail of clip 2 shows its planned part (after its 39 frames of context)", t2 and t2[1] and abs(t2[1] - 39 / 24) < 1e-6 and t2[0] >= t2[1] and abs(t2[2] - 209 / 24) < 1e-6, t2)
            # the viewer: short version, then the long one
            await page.dblclick(f".tk-card[data-take='{r2['take_id']}'] video"); await page.wait_for_timeout(1500)
            opened = True
            check("the viewer opens with its own controls", opened and await page.locator(".tk-modal .tk-span-controls").count() == 1)
            check("…and a « Long version » button", await page.locator(".tk-modal .tk-span-long").count() == 1)
            await page.wait_for_timeout(1500)
            t = await page.evaluate("(() => { const v = document.querySelector('.tk-modal video'); return [v.currentTime, v.__span && v.__span.start, v.__span && v.__span.end, v.controls]; })()")
            check("short version: it plays from the end of the context, within the planned part", t[1] and t[0] >= t[1] - 0.05 and t[0] <= t[2] + 0.1 and t[3] is False, t)
            zones = await page.evaluate("[...document.querySelectorAll('.tk-modal .tk-span-zones i')].map(e => e.className)")
            check("…one part on its bar", zones == ["tk-zone-edit"], zones)
            await page.click(".tk-modal .tk-span-long"); await page.wait_for_timeout(600)
            zones = await page.evaluate("[...document.querySelectorAll('.tk-modal .tk-span-zones i')].map(e => e.className)")
            check("long version: context, planned part and buffer marked on the bar", zones == ["tk-zone-context", "tk-zone-edit", "tk-zone-tail"], zones)
            span = await page.evaluate("document.querySelector('.tk-modal video').__span")
            check("…the whole file plays", span is None, span)
            await page.evaluate("(() => { const v = document.querySelector('.tk-modal video'); v.pause(); v.currentTime = 9.0; })()"); await page.wait_for_timeout(500)
            label = await page.inner_text(".tk-modal .tk-span-time")
            check("…the time says it is in the buffer past the planned end", "buffer" in label, label)
            await page.screenshot(path="out/u1_long.png") if os.path.isdir("out") else None
            await page.click(".tk-modal .tk-span-long"); await page.wait_for_timeout(600)
            t = await page.evaluate("(() => { const v = document.querySelector('.tk-modal video'); return [v.currentTime, v.__span && v.__span.start, v.__span && v.__span.end]; })()")
            check("back to the short version: back inside the planned part", t[1] and t[1] - 0.05 <= t[0] <= t[2] + 0.05, t)
            await page.keyboard.press("Escape"); await page.wait_for_timeout(400)
            # a take of clip 3 (no tail, a context): the button too; clip 1 (no context, a tail): the button too
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
