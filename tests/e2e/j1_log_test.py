"""0.53.1: the error log (logs/encore.log: a generation that fails with ComfyUI's whole error, a job removed, the
connection to ComfyUI; « See the log… » on the Installation screen); an assembled video deleted into the trash
(from the side pane and from the « Assembled videos » window) and restored; a take shown in a branch and in the
copy that takes it over has its video in both cards."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8251"; M = "http://127.0.0.1:8771"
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
def wait_jobs(until=("done", "error", "cancelled"), run=True):
    for _ in range(40):
        time.sleep(0.7)
        if run: call(M, "/test/run", {})
        jobs = call(S, P + "/jobs")["jobs"]
        if jobs and all(j["status"] in until for j in jobs): break
    return call(S, P + "/jobs")["jobs"]

root = tmp("h3s_j1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8251", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("j1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"; PDIR = f"{root}/projets/rue"; LOG = f"{root}/logs/encore.log"
read_log = lambda: open(LOG, encoding="utf-8").read() if os.path.isfile(LOG) else ""  # noqa: E731
try:
    check("the log is opened beside config.json at start", "Encore " in read_log() and "started" in read_log(), read_log()[:300])
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    call(S, P + "/generate", {"clip": 1, "branch": "b1", "random": True})
    jobs = wait_jobs()
    take1 = jobs[-1]["take_id"]
    check("clip 1 made", jobs[-1]["status"] == "done", jobs[-1])
    check("…the connection to ComfyUI is in the log", "ComfyUI event connection opened" in read_log(), read_log()[-500:])
    # a generation that fails in ComfyUI: the whole error in the log, the job removed too
    j2 = call(S, P + "/generate", {"clip": 2, "branch": "b1", "random": True, "after": take1})
    for _ in range(20):
        time.sleep(0.5)
        if any(j.get("status") == "running" or j.get("prompt_id") for j in call(S, P + "/jobs")["jobs"] if j["id"] == j2["id"]): break
    call(M, "/test/fail", {})
    wait_jobs(run=False)
    time.sleep(1.5)
    text = read_log()
    check("a failed generation: its message, project, clip and take", "generation failed: " in text and "panne simulée" in text
          and "project=rue" in text and "clip=2" in text and f"job={j2['id']}" in text, text[-800:])
    check("…with what ComfyUI said: node, type, trace", "ComfyUI node 25 (MiniMaxH3ReferenceToVideo): RuntimeError" in text and 'File "execution.py"' in text, text[-800:])
    call(S, P + "/remove-job", {"id": j2["id"]})
    time.sleep(0.5)
    check("a job removed is in the log", "job removed from the list (error)" in read_log(), read_log()[-400:])
    # two assembled videos
    for _ in range(2):
        call(S, P + "/assemble", {"clip": 1, "take": take1}); time.sleep(0.5); wait_jobs()
    exps = call(S, P + "/exports")["exports"]
    check("two assembled videos", len(exps) == 2, exps)
    # API: into the trash, then back
    first = exps[0]
    out = call(S, P + f"/exports?file={urllib.parse.quote(first['file'])}", method="DELETE")
    stem = first["file"][len("exports/"):-4]
    check("deleted: gone from the list and from exports/, with its sheet and infos", len(out.get("exports", [])) == 1
          and not any(n.startswith(stem) for n in os.listdir(PDIR + "/exports")), out)
    trash = call(S, P + "/trash")["entries"]
    check("…an entry of the trash (a video)", trash and trash[0]["kind"] == "export" and trash[0]["videos"] >= 2, trash)
    call(S, P + f"/trash/{trash[0]['id']}/restore", {})
    check("…restored: back in the list", len(call(S, P + "/exports")["exports"]) == 2 and not call(S, P + "/trash")["entries"])
    check("…the takes stay", take1 in json.dumps(call(S, P + "/takes")))
    # a copy of the branch that takes clip 1 over
    dup = call(S, P + "/branches", {"how": "clips", "source": "b1", "leaf": take1, "keep": [1]})
    check("a copy with clip 1 copied", dup.get("branch", {}).get("id") == "b2" and (dup.get("copies") or {}).get("1"), dup)

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1600, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(3000)
            copy1 = (dup.get("copies") or {}).get("1")
            cards = await page.eval_on_selector_all(f".tk-card[data-take='{take1}'], .tk-card[data-take='{copy1}']", "e => e.map(x => [x.dataset.band, !!x.querySelector('video'), (x.querySelector('video') || {}).readyState || 0])")
            check("0.60: the take and its copy in the other branch each have their video", sorted(c[0] for c in cards) == ["b1", "b2"]
                  and all(c[1] and c[2] >= 2 for c in cards), cards)
            # the side pane: 🗑 on a video, confirmed
            if not await page.locator(".tk-pane:not(.folded)").count():
                await page.locator(".tk-pane.folded").click(); await page.wait_for_timeout(800)
            dels = page.locator(".tk-pane .tk-export-del")
            check("the side pane: a 🗑 on each video", await dels.count() == 2)
            await dels.first.click(); await page.wait_for_timeout(300)
            check("…it asks first", await page.locator(".h3-dlg").count() == 1 and "trash" in await page.locator(".h3-dlg-text").inner_text())
            await page.locator(".h3-dlg-buttons button.danger-fill").click(); await page.wait_for_timeout(1200)
            check("…the video is gone from the pane", await page.locator(".tk-pane .tk-pane-item:not(.tk-pane-job)").count() == 1
                  and len(call(S, P + "/exports")["exports"]) == 1)
            # the « Assembled videos » window
            await page.locator("button", has_text="Assembled videos").first.click(); await page.wait_for_timeout(800)
            check("the « Assembled videos » window: a 🗑 on the video", await page.locator(".studio-export .studio-export-del").count() == 1)
            await page.locator(".studio-export .studio-export-del").click(); await page.wait_for_timeout(300)
            await page.locator(".h3-dlg-buttons button.danger-fill").click(); await page.wait_for_timeout(1200)
            check("…deleted: no video left, two entries in the trash", not call(S, P + "/exports")["exports"]
                  and [e["kind"] for e in call(S, P + "/trash")["entries"]] == ["export", "export"])
            await page.keyboard.press("Escape")
            for _ in range(3):
                closes = page.locator(".tk-modal .tk-box-head button", has_text="Close")
                if await closes.count(): await closes.last.click(); await page.wait_for_timeout(300)
            # the log on the Installation screen
            await page.locator("text=Installation…").first.click(); await page.wait_for_timeout(1500)
            await page.locator(".setup-log-open").click(); await page.wait_for_timeout(800)
            view = await page.locator(".log-view").inner_text()
            check("« See the log… » shows its end, with the failure", "panne simulée" in view and "job removed" in view, view[-400:])
            check("…and where the file is", os.path.join(root, "logs", "encore.log") in await page.locator(".tk-modal .hint").last.inner_text())
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
