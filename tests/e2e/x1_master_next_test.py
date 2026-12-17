"""0.59: « clip suivant » past the end of the master plan: the clip launched (as set in the launch panel) becomes the
master plan's next clip, and the master line gets its empty cell. Only then: a next clip the master plan already has
is not added again; nothing is added when the panel is closed without launching; the line's own launch is untouched."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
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
    for _ in range(120):
        time.sleep(0.6); call(M, "/test/run", {})
        jobs = call(S, P + "/jobs")["jobs"]
        if jobs and all(j["status"] in ("done", "error", "cancelled") for j in jobs): break
def master():
    return call(S, P + "/plan?branch=b1&leaf=").get("plan") or {}

root = tmp("h3s_x1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8262", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("x1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    out = call(S, P + "/branches/b1/fill", {"dry_run": False, "assemble": False}); run()
    takes = {c["index"]: [t["id"] for t in c["takes"]] for c in call(S, P + "/takes")["clips"]}
    check("the master line made: clips 1 to 5", all(takes.get(k) for k in range(1, 6)), out)
    check("the master plan: 5 clips", len(master().get("clips") or []) == 5)

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1500, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1500)
            cell0 = await page.locator(".tk-cell[data-cell='b1:6']").count()
            last = takes[5][0]
            # the panel opened then closed: nothing added
            await page.evaluate(f"document.querySelector(\".tk-card[data-take='{last}'] .tk-next\").click()"); await page.wait_for_timeout(1500)
            msg = await page.inner_text("#launchPanel .warnline")
            check("« next clip » after clip 5: a new clip (the master plan has none)", await page.locator("#launchPanel").count() == 1, msg)
            await page.evaluate("H3Launch.close(); 0"); await page.wait_for_timeout(600)
            check("closed without launching: the master plan unchanged", len(master().get("clips") or []) == 5)
            # launched, changed in the panel: it becomes the master plan's clip 6
            await page.evaluate(f"document.querySelector(\".tk-card[data-take='{last}'] .tk-next\").click()"); await page.wait_for_timeout(1500)
            await page.evaluate("(() => { const p = H3Editor.state.plan; p.clips[5].summary = 'Changed in the launch panel.'; })()")
            await page.click("#launchPanel button.primary"); await page.wait_for_timeout(2000)
            m = master()
            c6 = (m.get("clips") or [None] * 6)[5] if len(m.get("clips") or []) > 5 else None
            check("launched: the master plan gets it as clip 6", len(m.get("clips") or []) == 6 and c6 is not None, len(m.get("clips") or []))
            check("…as it was launched (the panel's change), with a name of its own, no seed", c6 and c6.get("summary") == "Changed in the launch panel."
                  and c6.get("name") not in [c.get("name") for c in m["clips"][:5]] and "seed" not in c6 and c6.get("continue") is True, c6)
            await page.wait_for_timeout(1500)
            line = await page.evaluate("H3Studio.state.lines.b1.length")
            check("…the master line knows it (6 clips) without a reload", line == 6, line)
            run(); await page.wait_for_timeout(2500)
            cell = await page.evaluate("(() => { const c = document.querySelector(\".tk-cell[data-cell='b1:6']\"); const t5 = document.querySelector('.tk-card[data-take=\"%s\"]'); return c && t5 ? [c.style.top, t5.style.top] : null; })()" % last)
            check("…and its master line shows an empty cell for it (on the line's row)", cell0 == 0 and cell and cell[0] == cell[1], (cell0, cell))
            # once more: the master plan has clip 6 now -> taken from it, nothing added
            t6 = [t["id"] for c in call(S, P + "/takes")["clips"] if c["index"] == 6 for t in c["takes"]]
            await page.evaluate(f"document.querySelector(\".tk-card[data-take='{last}'] .tk-next\").click()"); await page.wait_for_timeout(1500)
            msg = " | ".join(await page.locator("#launchPanel .warnline").all_inner_texts())
            await page.click("#launchPanel button.primary"); await page.wait_for_timeout(2000)
            check("a next clip the master plan has: taken from it, not added again", len(master().get("clips") or []) == 6, (msg, len(master().get("clips") or [])))
            run()
            # after the new clip 6: clip 7 is new again -> added
            if t6:
                await page.reload(); await page.wait_for_timeout(1500); await takes_screen(page); await page.wait_for_timeout(1500)
                await page.evaluate(f"document.querySelector(\".tk-card[data-take='{t6[0]}'] .tk-next\").click()"); await page.wait_for_timeout(1500)
                await page.click("#launchPanel button.primary"); await page.wait_for_timeout(2000)
                check("then clip 7 after it: added in turn", len(master().get("clips") or []) == 7, len(master().get("clips") or []))
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
