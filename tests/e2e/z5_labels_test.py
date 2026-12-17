"""0.63.3: on the Takes screen the labels of the clips are each branch's (its master plan): the header shows those of
the branch at the top of the view (the first one at first), each other branch has its row above its cards; when its row
goes under the header, the header shows its labels. The cuts (dashed lines) are drawn on each branch's own height,
from its own plan."""
import asyncio, copy, json, os, shutil, subprocess, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8282"; M = "http://127.0.0.1:8771"
OK = []
def check(name, cond, info=""):
    OK.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
def call(path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(S + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-Encore": "1"})
    with urllib.request.urlopen(req, timeout=60) as r: return json.loads(r.read() or b"null")

root = tmp("h3s_z5"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8282", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z5_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
try:
    call("/api/projects", {"name": "rue", "mode": "free"})
    raw = open(fixture("rue_test_v1.plan.json"), "rb").read()
    call(P + "/import-plan?filename=rue.json&branch=b1", raw=raw, method="POST")
    other = json.loads(raw)
    for k, c in enumerate(other["clips"], start=1):
        c["name"] = f"autre_{k}"
    other["clips"][2]["continue"] = False; other["clips"][2]["frames"] = 175          # clip 3 a new scene in this branch only (clip 5 one in both)
    other["clips"][4]["continue"] = True; other["clips"][4]["frames"] = 170
    r = call(P + "/branches?how=file&filename=autre.json&name=autre", raw=json.dumps(other).encode(), method="POST")
    b2 = r["branch"]["id"]
    names1 = [c["name"] for c in json.loads(raw)["clips"]]

    async def ui():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1500, "height": 700})
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(2500)
            head = lambda: page.evaluate("[...document.querySelectorAll('.tk-head-labels .tk-col-head[data-clip]')].map(e => e.querySelector('.tk-col-name').textContent)")  # noqa: E731
            h1 = await head()
            check("the header: the first branch's clips (its names, ↪ / ✂)", len(h1) == 5 and all(names1[i] in h1[i] for i in range(5)) and "✂" in h1[4] and "↪" in h1[2], h1)
            row = await page.evaluate("[...document.querySelectorAll('.tk-band-labels .tk-col-head[data-clip]')].map(e => e.querySelector('.tk-col-name').textContent)")
            check("the second branch: its own row of labels (its names, its cut at clip 3, not at 5)",
                  len(row) == 5 and all(f"autre_{i + 1}" in row[i] for i in range(5)) and "✂" in row[2] and "↪" in row[4], row)
            cuts = await page.evaluate("""(() => { const bands = [...document.querySelectorAll('.tk-band')].map(e => [e.offsetTop, e.offsetTop + e.offsetHeight]);
                return [...document.querySelectorAll('.tk-canvas .tk-cut')].map(e => [Math.round(e.offsetLeft), e.offsetTop, e.offsetTop + e.offsetHeight, bands]); })()""")
            lefts = sorted({c[0] for c in cuts})
            check("the cuts: one per branch's own cut (clip 5 in the first, clip 3 in the second), each on its branch's height only",
                  len(cuts) == 2 and len(lefts) == 2 and all(c[2] - c[1] < 1000 for c in cuts) and cuts[0][1] < cuts[1][1], cuts)
            await page.screenshot(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "z5_labels.png"))
            # scroll the second branch's row under the header: the header shows its labels
            y = await page.evaluate("document.querySelector('.tk-band-labels').offsetTop")
            await page.evaluate(f"(() => {{ const v = document.querySelector('.tk-viewport'); v.scrollTop = {y} - 54 + 20; v.dispatchEvent(new Event('scroll')); }})()")
            await page.wait_for_timeout(500)
            h2 = await head()
            await page.screenshot(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "z5_labels_scrolled.png"))
            check("scrolled: the header shows the second branch's labels", len(h2) == 5 and all(f"autre_{i + 1}" in h2[i] for i in range(5)), h2)
            v2 = await page.evaluate("[...document.querySelectorAll('.tk-band-labels')].map((r) => getComputedStyle(r).visibility)")
            check("scrolled: its own row is hidden (not twice)", v2 == ["hidden"], v2)
            await page.evaluate("(() => { const v = document.querySelector('.tk-viewport'); v.scrollTop = 0; v.dispatchEvent(new Event('scroll')); })()")
            await page.wait_for_timeout(500)
            h3 = await head()
            check("…back up: the first one's again", all(names1[i] in h3[i] for i in range(5)), h3)
            v3 = await page.evaluate("[...document.querySelectorAll('.tk-band-labels')].map((r) => getComputedStyle(r).visibility)")
            check("…and the second branch's row is back", v3 == ["visible"], v3)
            # ≡ of a clip of the second branch: that branch's clip
            await page.click(".tk-band-labels .tk-col-head[data-clip='2'] .tk-clipplan"); await page.wait_for_timeout(800)
            txt = await page.evaluate("(document.querySelector('.tk-modal') || {}).innerText || ''")
            check("…≡ of a label of the second branch: its clip", "autre_2" in txt, txt[:200])
            await b.close()
    asyncio.run(ui())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
