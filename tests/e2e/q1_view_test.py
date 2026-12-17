"""0.54.1: the takes screen keeps its view and its thumbnails. Deleting a take (🗑) reads the takes again without
starting the screen afresh: the other thumbnails stay (the same <video>), the view stays where it was; going to the
master plan and back puts the view back; at start-up the plan screen never shows before the takes screen."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen, plan_screen  # noqa: E402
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

root = tmp("h3s_q1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8262", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("q1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    ids = []
    t1 = call(S, P + "/generate", {"clip": 1, "branch": "b1", "line": True, "random": True})["take_id"]
    t2 = call(S, P + "/generate", {"clip": 2, "branch": "b1", "line": True, "random": True})["take_id"]
    forks = [call(S, P + "/generate", {"clip": 2, "branch": "b1", "after": t1, "random": True})["take_id"] for _ in range(4)]
    t3 = call(S, P + "/generate", {"clip": 3, "branch": "b1", "line": True, "random": True})["take_id"]
    run()
    gone = forks[-1]

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 760, "height": 560}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')")
            # start-up: record whether the plan screen is ever shown before the takes screen
            await page.add_init_script("""
                window._planSeen = false;
                const look = () => {
                    const pv = document.getElementById('planView'), tv = document.getElementById('takesView');
                    if (pv && !pv.hidden && pv.style.display !== 'none' && getComputedStyle(pv).visibility !== 'hidden'
                        && (!tv || tv.hidden)) window._planSeen = true;
                    if (!(tv && !tv.hidden)) requestAnimationFrame(look);
                };
                requestAnimationFrame(look);""")
            await page.reload(); await page.wait_for_timeout(2000)
            check("start-up: the plan screen never shows before the takes screen", not await page.evaluate("window._planSeen"))
            await takes_screen(page); await page.wait_for_timeout(1500)
            pos = lambda: page.evaluate("(() => { const vp = document.querySelector('#takesView .tk-viewport'); return vp ? [vp.scrollLeft, vp.scrollTop] : null; })()")
            await page.evaluate("(() => { const vp = document.querySelector('#takesView .tk-viewport'); vp.scrollLeft = 200; vp.scrollTop = 150; })()")
            await page.wait_for_timeout(500)
            here = await pos()
            check("the view is scrolled (the graph is larger than the window)", here and here[0] > 0 and here[1] > 0, here)
            await page.evaluate(f"""window._keep = Object.fromEntries({json.dumps([t1, t2, t3] + forks[:-1])}.map((id) => [id, document.querySelector(`.tk-card[data-take='${{id}}'] video`)]))""")
            # 🗑 on a take, confirmed
            await page.evaluate(f"H3Trash.deleteTake(2, '{gone}'); 0"); await page.wait_for_timeout(800)
            await page.locator(".h3-dlg-buttons button.danger-fill, .h3-dlg-buttons button.primary").first.click(); await page.wait_for_timeout(2500)
            check("the take is deleted", not await page.locator(f".tk-card[data-take='{gone}']").count())
            check("…the view stays where it was", await pos() == here, (await pos(), here))
            kept = await page.evaluate("Object.entries(window._keep).filter(([id, v]) => v && v === document.querySelector(`.tk-card[data-take='${id}'] video`)).length")
            check("…the other thumbnails are the same (not made again)", kept == 6, kept)
            # the master plan and back
            await plan_screen(page, master=True); await page.wait_for_timeout(1200)
            await takes_screen(page); await page.wait_for_timeout(2000)
            check("back from the master plan: the view where it was", await pos() == here, (await pos(), here))
            kept = await page.evaluate("Object.entries(window._keep).filter(([id, v]) => v && v === document.querySelector(`.tk-card[data-take='${id}'] video`)).length")
            check("…the thumbnails too", kept == 6, kept)
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
