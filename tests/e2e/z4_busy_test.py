"""0.63.2: a command the user just gave (a click) blocks the whole page until the server answers: nothing can be
clicked, typed or changed meanwhile; seen after 0.3 s (dimmed, a spinner, the button clicked marked), « the server is
working… N s » after 2 s; all unblocked at the answer."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8281"; M = "http://127.0.0.1:8771"
OK = []
def check(name, cond, info=""):
    OK.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
def call(path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(S + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-Encore": "1"})
    with urllib.request.urlopen(req, timeout=60) as r: return json.loads(r.read() or b"null")

root = tmp("h3s_z4"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8281", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z4_srv.log", "w"))
time.sleep(1.5)
try:
    call("/api/projects", {"name": "rue", "mode": "free"})
    call("/api/projects/rue/import-plan?filename=rue.json&branch=b1", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")

    async def ui():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1500, "height": 900})
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(2000)
            # the server holds its answer to « pause » for 3 s
            async def slow(route):
                await asyncio.sleep(3.0)
                await route.continue_()
            await page.route("**/api/queue/pause", slow)
            await page.click("#studioQueueBtn"); await page.wait_for_timeout(700)
            btn = page.locator("button", has_text="Pause after the running job")
            await btn.click()
            await page.wait_for_timeout(120)
            early = await page.evaluate("(() => { const b = document.querySelector('.busy-block'); return b ? [true, b.classList.contains('shown')] : [false, false]; })()")
            check("at once: the page blocked, nothing shown yet (a quick answer does not flicker)", early == [True, False], early)
            await page.wait_for_timeout(400)
            seen = await page.evaluate("(() => { const b = document.querySelector('.busy-block'); return [b.classList.contains('shown'), getComputedStyle(b.querySelector('i')).display]; })()")
            check("after 0.3 s: dimmed, a spinner", seen == [True, "block"], seen)
            # nothing can be clicked or typed: a click on the cancel-all button, typing in the page
            top = await page.evaluate("(() => { const r = document.querySelector('#studioQueueBtn').getBoundingClientRect(); const e = document.elementFromPoint(r.x + 5, r.y + 5); return e.className; })()")
            check("…what lies under the mouse is the block, not the page", "busy-block" in top, top)
            await page.keyboard.press("Escape")
            still = await page.evaluate("!!document.querySelector('.busy-block')")
            check("…the keyboard does nothing (Escape does not close the window under it)", still and await page.is_visible("button:has-text('Pause after the running job')"))
            await page.wait_for_timeout(1800)
            msg = await page.evaluate("(() => { const b = document.querySelector('.busy-block'); return b && b.classList.contains('slow') ? b.querySelector('.busy-msg').textContent : null; })()")
            check("after 2 s: « the server is working on it… N s »", msg and msg.startswith("The server is working on it…") and msg.endswith(" s"), msg)
            await page.wait_for_timeout(1500)
            gone = await page.evaluate("[!!document.querySelector('.busy-block'), !!document.querySelector('.busy-src')]")
            check("at the answer: all unblocked", gone == [False, False], gone)
            check("…the command was sent once, and done", call("/api/queue").get("paused") is True)
            await b.close()
    asyncio.run(ui())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
