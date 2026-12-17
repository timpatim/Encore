"""0.54: « adoucir la fin du débruitage », a setting of the branch: Encore computes the noise levels (« simple », the
last ones lifted) and sends them with ManualSigmas; off, with the latent upscale or another scheduler, BasicScheduler
as before. Each take records what it used (its plan window, the assembled video's information); a new branch takes
the setting of the one it comes from; the branch window shows it, and says when it has no effect."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
sys.path.insert(0, ENCORE); from encore import sigmas  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8260"; M = "http://127.0.0.1:8771"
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
    return r, json.load(open(tmp("mock_last_prompt.json")))
def levels(wf):
    return [float(x) for x in wf["24"]["inputs"]["sigmas"].split(",")] if wf["24"]["class_type"] == "ManualSigmas" else None
def same(a, b):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) < 1e-5 for x, y in zip(a, b))

root = tmp("h3s_p1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8260", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("p1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    settings = call(S, P)["settings"]
    want = [v for v in sigmas.tail(sigmas.simple_sigmas(float(settings["shift_video"]), int(settings["steps"])), 3, 0.5)]
    br = call(S, P)["branches"][0]
    check("a branch starts with the setting off (3 levels, strength 0.5)", br.get("sigma_tail") == {"enabled": False, "steps": 3, "strength": 0.5}, br.get("sigma_tail"))
    r0, wf = make({"line": True})
    check("off: BasicScheduler, as before", wf["24"]["class_type"] == "BasicScheduler", wf["24"])
    out = call(S, P + "/branches/b1", {"sigma_tail": {"enabled": True}}, "PUT")
    check("switched on", out.get("branch", {}).get("sigma_tail", {}).get("enabled") is True, out)
    r1, wf = make({})
    check("on: ManualSigmas with the softened levels", same(levels(wf), want), (wf["24"], want))
    check("…the sampler takes them", wf["25"]["inputs"]["sigmas"] == ["24", 0])
    rec = call(S, P + "/takes")
    take = next(t for c in rec["clips"] for t in c["takes"] if t["id"] == r1["take_id"])
    st = take["record"]["studio"]["models"].get("sigma_tail") if "record" in take else take["studio"]["models"].get("sigma_tail")
    check("the take records it (levels, strength)", st and st["steps"] == 3 and st["strength"] == 0.5 and same(st["sigmas"], want), st)
    tp = call(S, P + f"/takes/1/{r1['take_id']}/plan")
    check("…its plan window gets it", ((tp.get("generation") or {}).get("models") or {}).get("sigma_tail", {}).get("steps") == 3, tp.get("generation"))
    call(S, P + "/branches/b1", {"sigma_tail": {"steps": 2, "strength": 1.0}}, "PUT")
    r2, wf = make({})
    want2 = [v for v in sigmas.tail(sigmas.simple_sigmas(float(settings["shift_video"]), int(settings["steps"])), 2, 1.0)]
    check("2 levels, strength 1: those levels", same(levels(wf), want2), (levels(wf), want2))
    # no effect with the latent upscale, or another scheduler
    call(S, P + "/branches/b1", {"upscale": {"enabled": True, "model": "minimax_h3_latent_upscaler_3d_fp16.safetensors"}}, "PUT")
    r3, wf = make({})
    check("with the latent upscale: no ManualSigmas in node 24 (the upscale's own schedule)", wf["24"]["class_type"] == "BasicScheduler" and "60" in wf, wf["24"])
    take3 = [t for c in call(S, P + "/takes")["clips"] for t in c["takes"] if t["id"] == r3.get("take_id")]
    check("…and the take does not claim it", take3 and not ((take3[0].get("record") or take3[0]).get("studio", {}).get("models") or {}).get("sigma_tail"), take3[:1])
    call(S, P + "/branches/b1", {"upscale": {"enabled": False}}, "PUT")
    call(S, P + "/settings", dict(settings, scheduler="karras"), "PUT")
    r4, wf = make({})
    check("with the « karras » scheduler: BasicScheduler, karras", wf["24"]["class_type"] == "BasicScheduler" and wf["24"]["inputs"]["scheduler"] == "karras", wf["24"])
    call(S, P + "/settings", dict(settings, scheduler="simple"), "PUT")
    # the assembled video's information
    a = call(S, P + "/assemble", {"clip": 1, "take": r1["take_id"], "branch": "b1"})
    run()
    exp = call(S, P + "/exports")["exports"]
    name = exp[0]["file"].split("/")[-1][:-4] if exp else ""
    infos = json.load(open(f"{root}/projets/rue/exports/{name}.infos.json")) if exp else {}
    md = open(f"{root}/projets/rue/exports/{name}.infos.md", encoding="utf-8").read() if exp else ""
    check("the video's information: the setting of its take", "id" in a and (infos.get("clips") or [{}])[0].get("generation", {}).get("models", {}).get("sigma_tail", {}).get("steps") == 3
          and "end of denoising softened (3 levels, strength 0.5)" in md, (a, md[-400:]))
    # a new branch takes the setting of the one it comes from
    nb = call(S, P + "/branches", {"how": "copy", "source": "b1"})
    check("a copy of the branch keeps the setting", (nb.get("branch") or {}).get("sigma_tail") == {"enabled": True, "steps": 2, "strength": 1.0}, nb.get("branch"))

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1500, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1000)
            await page.evaluate("H3Branch.settings('b1'); 0"); await page.wait_for_timeout(1500)
            on = await page.eval_on_selector(".br-tail-on", "e => e.checked")
            vals = await page.evaluate("[document.querySelector('.br-tail-steps').value, document.querySelector('.br-tail-strength').value]")
            check("branch window: the setting on, 2 levels, strength 1", on and vals == ["2", "1"], (on, vals))
            await page.fill(".br-tail-steps", "4"); await page.dispatch_event(".br-tail-steps", "change"); await page.wait_for_timeout(1200)
            br = call(S, P)["branches"][0]
            check("…changed there, saved", br["sigma_tail"]["steps"] == 4, br["sigma_tail"])
            await page.uncheck(".br-tail-on"); await page.wait_for_timeout(1200)
            check("…switched off there", call(S, P)["branches"][0]["sigma_tail"]["enabled"] is False)
            await page.check(".br-tail-on"); await page.wait_for_timeout(1200)
            await page.keyboard.press("Escape"); await page.wait_for_timeout(500)
            call(S, P + "/branches/b1", {"upscale": {"enabled": True}}, "PUT")
            await page.reload(); await page.wait_for_timeout(1500)
            await page.evaluate("H3Branch.settings('b1'); 0"); await page.wait_for_timeout(1500)
            why = await page.inner_text(".br-tail-why") if await page.locator(".br-tail-why").count() else ""
            check("…with the latent upscale on, it says it has no effect", "latent upscale" in why, why)
            await page.screenshot(path="out/p1_branch.png") if os.path.isdir("out") else None
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
