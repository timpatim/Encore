"""0.55: RelayVSR. A take made ×2 (the default) or ×4 on its own: one ComfyUI run of the native nodes on its whole
video, kept in upscaled/, shown on its card; an assembled video made ×2: its takes made larger (those not made yet),
then the same assembly at twice the size, listed under the original; models missing in ComfyUI said; an older video
upscaled from its information file; the trash takes an upscaled version (alone, or with its take) and gives it back."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8264"; M = "http://127.0.0.1:8771"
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
        time.sleep(0.6); call(M, "/test/run", {})
        js = jobs()
        if js and all(j["status"] in ("done", "error", "cancelled") for j in js): break
    return jobs()
def probe(file):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height,codec_type:format=duration", "-of", "json", file],
                         capture_output=True, text=True).stdout
    d = json.loads(out or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
    return v.get("width"), v.get("height"), float((d.get("format") or {}).get("duration") or 0), any(s.get("codec_type") == "audio" for s in d.get("streams", []))

root = tmp("h3s_s1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8264", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("s1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
PR = f"{root}/projets/rue"
try:
    call(M, "/test/hide", {"names": []})
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    call(S, P + "/branches/b1", {"width": 480, "height": 272}, "PUT")
    t = {}
    for k in (1, 2, 3):
        t[k] = call(S, P + "/generate", {"clip": k, "branch": "b1", "line": True, "random": True}).get("take_id")
    run()
    st = call(S, P + "/vsr")
    check("ComfyUI can make ×2 and ×4; ×2 is the default; no take made larger yet",
          st.get("available", {}).get("2", {}).get("ok") and st["available"]["4"]["ok"] and st.get("default") == 2 and st.get("takes") == {}, st)
    # a take on its own, ×2
    j = call(S, P + "/vsr", {"take": t[2], "scale": 2})
    check("upscaling take 2: a job of its own", j.get("kind") == "vsr" and j.get("vsr") == 2 and j.get("source_take") == t[2], j)
    run()
    wf = json.load(open(tmp("mock_last_prompt.json")))
    kinds = {n["class_type"] for n in wf.values()}
    check("…the native RelayVSR nodes, the ×2 pair, 1 step", {"RelayVSRConditioning", "VSRDecode", "KSampler", "UNETLoader"} <= kinds
          and any(n["inputs"].get("unet_name") == "relayvsr_x2_lightx2v_int8_convrot.safetensors" for n in wf.values())
          and any(n["inputs"].get("vae_name") == "relayvsr_flash_vae_x2_fp32.safetensors" for n in wf.values())
          and next(n for n in wf.values() if n["class_type"] == "KSampler")["inputs"]["steps"] == 1, sorted(kinds))
    src = f"{PR}/takes/clip_002/{t[2]}.mp4"
    up = f"{PR}/upscaled/{t[2]}_x2.mp4"
    w0, h0, d0, _a = probe(src)
    w1, h1, d1, a1 = probe(up) if os.path.isfile(up) else (0, 0, 0, False)
    check("…kept in upscaled/: twice the size, as long, with its sound", w1 == 2 * w0 and h1 == 2 * h0 and abs(d1 - d0) < 0.2 and a1, (w0, h0, d0, w1, h1, d1, a1))
    check("…listed", call(S, P + "/vsr").get("takes") == {t[2]: [2]})
    again = call(S, P + "/vsr", {"take": t[2], "scale": 2})
    check("…a second time: said it is there already", "×2 version already" in (again.get("error") or ""), again)
    # an assembled video, ×2
    call(S, P + "/assemble", {"clip": 3, "take": t[3], "branch": "b1"})
    run()
    ex = call(S, P + "/exports")["exports"][0]
    a = call(S, P + "/vsr", {"export": ex["file"], "scale": 2})
    made = [x for x in jobs() if x["kind"] == "vsr" and x["status"] == "queued"]
    check("upscaling the video: takes 1 and 3 made larger (2 is there already), then its assembly",
          a.get("kind") == "assemble" and a.get("vsr") == 2 and a.get("vsr_of") == ex["name"] and sorted(x["source_take"] for x in made) == sorted([t[1], t[3]])
          and sorted(a.get("waitFor") or []) == sorted(x["id"] for x in made), (a, made))
    run()
    exps = call(S, P + "/exports")["exports"]
    big = next((e for e in exps if e.get("vsr") == 2), None)
    check("…the new video: ×2, from the original", big and big["name"] == ex["name"] + "_x2" and big.get("vsr_of") == ex["name"], [e["name"] for e in exps])
    wo, ho, do, ao = probe(f"{PR}/{ex['file']}")
    wb, hb, db, ab = probe(f"{PR}/{big['file']}") if big else (0, 0, 0, False)
    check("…twice the size, as long, with sound", (wb, hb) == (2 * wo, 2 * ho) and abs(db - do) < 0.1 and ab, (wo, ho, do, wb, hb, db, ab))
    md = open(f"{PR}/exports/{big['name']}.infos.md", encoding="utf-8").read() if big else ""
    check("…its information says so", f"Upscaled ×2 with RelayVSR from {ex['name']}.mp4" in md, md[:500])
    check("all three takes are larger now", call(S, P + "/vsr").get("takes") == {t[1]: [2], t[2]: [2], t[3]: [2]})
    no = call(S, P + "/vsr", {"export": big["file"], "scale": 2})
    check("an upscaled video is not upscaled again", "upscaled version already" in (no.get("error") or ""), no)
    # models missing
    call(M, "/test/hide", {"names": ["relayvsr_x4_int8_convrot.safetensors"]})
    time.sleep(0.2)
    x4 = call(S, P + "/vsr", {"take": t[1], "scale": 4})
    check("×4 without its model in ComfyUI: said, with the file missing", "relayvsr_x4_int8_convrot.safetensors" in (x4.get("error") or ""), x4)
    # an older video (no assembly kept in its sheet): from its information file
    sheet = f"{PR}/exports/{ex['name']}.json"
    data = json.load(open(sheet)); data.pop("assembly", None); json.dump(data, open(sheet, "w"))
    old = call(S, P + "/vsr", {"export": ex["file"], "scale": 2})
    check("an older video is upscaled from its information file", old.get("kind") == "assemble" and old.get("takes") == {"1": t[1], "2": t[2], "3": t[3]}
          and old.get("export") == ex["name"] + "_x2_2", old)
    run()
    check("…made", any(e["name"] == ex["name"] + "_x2_2" for e in call(S, P + "/exports")["exports"]))
    # a take of its own, the default scale
    fork = call(S, P + "/generate", {"clip": 2, "branch": "b1", "after": t[1], "random": True}).get("take_id")
    run()
    d = call(S, P + "/vsr", {"take": fork})
    check("without a scale: ×2", d.get("vsr") == 2, d)
    run()
    # the trash
    out = call(S, P + f"/vsr?take={t[2]}&scale=2", method="DELETE")
    check("the ×2 version of take 2 to the trash: gone from the list, the take stays", t[2] not in (out.get("takes") or {}) and not os.path.exists(up)
          and os.path.isfile(src), out)
    entries = call(S, P + "/trash")["entries"]
    ent = next((e for e in entries if e["kind"] == "upscaled"), None)
    call(S, P + f"/trash/{ent['id']}/restore", {}) if ent else None
    check("…restored", os.path.isfile(up) and call(S, P + "/vsr")["takes"].get(t[2]) == [2])
    gone = call(S, P + "/takes/delete", {"take": fork, "confirm": True})
    check("a take to the trash takes its upscaled version with it", gone.get("deleted") and not os.path.exists(f"{PR}/upscaled/{fork}_x2.mp4"), gone)
    ent = next(e for e in call(S, P + "/trash")["entries"] if e["kind"] == "take")
    call(S, P + f"/trash/{ent['id']}/restore", {})
    check("…and gives it back", os.path.isfile(f"{PR}/upscaled/{fork}_x2.mp4"))

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1600, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(2000)
            await takes_screen(page); await page.wait_for_timeout(1500)
            badge = await page.inner_text(f".tk-card[data-take='{t[2]}'] .tk-vsr-badge") if await page.locator(f".tk-card[data-take='{t[2]}'] .tk-vsr-badge").count() else ""
            check("take card: the ×2 badge", badge.strip() == "×2", badge)
            order = await page.eval_on_selector_all(".tk-pane-item[data-export]", "e => e.map(x => [x.dataset.export, x.classList.contains('tk-pane-sub')])")
            k = next((n for n, (name, _s) in enumerate(order) if name == ex["name"]), None)
            check("videos pane: the ×2 versions right under the original, set in", k is not None and order[k + 1:k + 3] == [[ex["name"] + "_x2_2", True], [ex["name"] + "_x2", True]]
                  or order[k + 1:k + 3] == [[ex["name"] + "_x2", True], [ex["name"] + "_x2_2", True]], order)
            # the dialog on take 3 (×2 there, ×4 not installed): ×2 « done already », ×4 not available
            await page.hover(f".tk-card[data-take='{t[3]}']"); await page.click(f".tk-card[data-take='{t[3]}'] .tk-vsr-btn"); await page.wait_for_timeout(600)
            radios = await page.eval_on_selector_all(".tk-vsr-scales input", "e => e.map(x => [x.value, x.disabled, x.checked])")
            check("dialog on a take with ×2 and no ×4 model: both unavailable", radios == [["2", True, False], ["4", True, False]], radios)
            rows = await page.eval_on_selector_all(".tk-vsr-row b", "e => e.map(x => x.textContent)")
            check("…it lists its ×2 version (play, download, delete)", rows == ["×2"] and await page.locator(".tk-vsr-row .tk-vsr-dl").count() == 1, rows)
            await page.keyboard.press("Escape")
            call(M, "/test/hide", {"names": []})
            # a take without version: ×2 checked by default
            fresh = call(S, P + "/generate", {"clip": 3, "branch": "b1", "after": t[2], "random": True}).get("take_id")
            run()
            await page.evaluate("H3Takes.rescan()"); await page.wait_for_timeout(1500)
            await page.evaluate("H3Takes.state.vsr && (H3Takes.state.vsr.available = {2: {ok: true, missing: []}, 4: {ok: true, missing: []}})")
            await page.hover(f".tk-card[data-take='{fresh}']"); await page.click(f".tk-card[data-take='{fresh}'] .tk-vsr-btn"); await page.wait_for_timeout(600)
            radios = await page.eval_on_selector_all(".tk-vsr-scales input", "e => e.map(x => [x.value, x.disabled, x.checked])")
            check("dialog on a new take: ×2 checked by default, ×4 offered", radios == [["2", False, True], ["4", False, False]], radios)
            await page.click(".tk-vsr-scales input[value='4']"); await page.click(".tk-vsr-go"); await page.wait_for_timeout(800)
            q = [x for x in jobs() if x["kind"] == "vsr" and x.get("source_take") == fresh]
            check("…×4 chosen there: the job is ×4", q and q[0]["vsr"] == 4, q)
            run(); await page.wait_for_timeout(3500)
            badge = await page.inner_text(f".tk-card[data-take='{fresh}'] .tk-vsr-badge") if await page.locator(f".tk-card[data-take='{fresh}'] .tk-vsr-badge").count() else ""
            check("…when made, its card shows ×4", badge.strip() == "×4", badge)
            w4, h4, _d, _a = probe(f"{PR}/upscaled/{fresh}_x4.mp4")
            w0, h0, _d, _a = probe(f"{PR}/takes/clip_003/{fresh}.mp4")
            check("…four times the size", (w4, h4) == (4 * w0, 4 * h0), (w0, h0, w4, h4))
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    call(M, "/test/hide", {"names": []})
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
