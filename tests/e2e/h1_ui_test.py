"""0.52.2: typing a note of a subject in a clip keeps the focus (the list is drawn again when the composed prompt comes
back), and the thumbnails of pictures show the whole picture and show it large when hovered (subject window, library,
picture picker, files of the project, chips)."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, plan_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8257"; M = "http://127.0.0.1:8771"; P = "/api/projects/rue"
OK = []
def check(name, cond, info=""):
    OK.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
def call(path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(S + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-Encore": "1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}
root = tmp("h3s_h1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8257", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL,
                       stderr=open(os.path.join(ENCORE, "tests", "e2e", "out", "h1_srv.log"), "w"))
time.sleep(1.5)
call("/api/projects", {"name": "rue", "mode": "free"})
call(P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
for f in (fixture("fillette.png"), fixture("rue.png"), fixture("v20_beach.png")):
    call(f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
FIT = "e => getComputedStyle(e).objectFit"
try:
    async def main():
        async with async_playwright() as pw:
            b = await pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1680, "height": 1050}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await plan_screen(page, master=True, wait=1500)
            # ---------------- the note of a subject in the clip keeps the focus while typing
            note = page.locator("#sxUses .sx-note").first
            subject = await page.locator("#sxUses .sx-use").first.get_attribute("data-subject")
            await note.click()
            for ch in "close-up":
                await page.keyboard.type(ch); await page.wait_for_timeout(450)       # more than the 300 ms of the redraw
            focused = await page.evaluate("() => { const a = document.activeElement; return a && a.classList.contains('sx-note') ? a.closest('.sx-use').dataset.subject : null; }")
            value = await page.locator(f"#sxUses .sx-use[data-subject='{subject}'] .sx-note").input_value()
            check("typing a note: the field keeps the focus, all the letters are there", focused == subject and value == "close-up", (focused, value))
            await page.keyboard.press("Home"); await page.keyboard.type("a "); await page.wait_for_timeout(700)
            value = await page.locator(f"#sxUses .sx-use[data-subject='{subject}'] .sx-note").input_value()
            check("…and the caret stays where it was", value == "a close-up", value)

            async def zooms(loc, what):
                await page.mouse.move(5, 5); await page.wait_for_timeout(150)
                await loc.hover(); await page.wait_for_timeout(500)
                ok = await page.evaluate("""() => { const z = document.querySelector('.tk-zoom'); if (!z) return false;
                    const over = [...document.querySelectorAll('.h3-dlg, .tk-modal, .modal-back, dialog')].map((d) => Number(getComputedStyle(d).zIndex) || 0);
                    return getComputedStyle(z).visibility === 'visible' && Number(getComputedStyle(z).zIndex) > Math.max(0, ...over); }""")
                check(f"{what}: hovered, the picture is shown large, above everything", ok)
                await page.mouse.move(5, 5); await page.wait_for_timeout(200)
            # ---------------- library: subjects, files of the project
            await zooms(page.locator("#side .sx-lib-subject .sx-mini").first, "library subject (small picture)")
            await zooms(page.locator("#side .sx-files .sx-file img").first, "file of the project")
            await zooms(page.locator("#sxUses .sx-chip img").first, "chip of a subject in the clip")
            # ---------------- the subject window
            await page.locator("#side .sx-lib-subject:has(img.sx-mini) .sx-edit").first.click(); await page.wait_for_timeout(700)
            pic = page.locator(".sx-pic .sx-pic-thumb").first
            check("subject window: the whole picture (contain)", await pic.count() == 1 and await pic.evaluate(FIT) == "contain")
            await zooms(pic, "picture of the subject window")
            await pic.click(); await page.wait_for_timeout(600)
            item = page.locator(".sx-picker-item .sx-thumb").first
            check("picture picker: the whole picture", await item.count() >= 1 and await item.evaluate(FIT) == "contain")
            await zooms(item, "picture picker")
            check("the « + picture… » menu stays in its column", await page.evaluate(
                "() => { const s = document.querySelector('.sx-pic-add .sx-addpic'); return !s || s.getBoundingClientRect().width <= 126; }"))
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
