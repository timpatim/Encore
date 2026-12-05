"""0.53.6: a clip that starts a scene is launched at any time, before the clips ahead of it; a clip that continues
one still needs the clip before. The master plan freezes only the clips launched on its line: the others stay
editable (in a timed plan, their length stays before the last clip launched). ▶▶ then fills what is missing and the
assembly takes the scene made first."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import ENCORE, CHROME, fixture, plan_screen, takes_screen, launch_go  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8256"; M = "http://127.0.0.1:8771"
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

root = "/tmp/h3s_m1"; shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8256", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("m1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
try:
    # rue: 1 (scene) ↪ 2 ↪ 3 ↪ 4, then 5 a new scene
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    r2 = call(S, P + "/generate", {"clip": 2, "branch": "b1", "line": True, "random": True})
    check("a clip that continues the one before still needs it", "continues clip 1" in (r2.get("error") or ""), r2)

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1600, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1500)
            active = await page.eval_on_selector_all(".tk-cell", "e => e.map(x => [x.dataset.cell, x.classList.contains('active')])")
            check("the master line: clip 1 and clip 5 (a new scene) can be launched, not 2-4 (they continue)",
                  active == [["b1:1", True], ["b1:2", False], ["b1:3", False], ["b1:4", False], ["b1:5", True]], active)
            await page.locator(".tk-cell[data-cell='b1:5']").click(); await page.wait_for_timeout(800)
            await launch_go(page)
            jobs = run()
            check("clip 5 generated alone, before clips 1-4", [(j["clip"], j["status"]) for j in jobs] == [(5, "done")], jobs)
            await page.wait_for_timeout(2500)
            take5 = jobs[0]["take_id"]
            cards = await page.eval_on_selector_all(".tk-card[data-take], .tk-cell", "e => e.map(x => x.dataset.take || x.dataset.cell)")
            check("…its take is on the line, after the box of clip 4", take5 in cards and "b1:4" in cards and "b1:5" not in cards, cards)
            # the master plan: only clip 5 frozen
            await plan_screen(page, master=True); await page.wait_for_timeout(800)
            locks = await page.eval_on_selector_all("#list .clipitem:not(.instr)", "e => e.map(x => x.classList.contains('locked'))")
            check("the master plan: only clip 5 is locked", locks == [False, False, False, False, True], locks)
            await page.locator("#list .clipitem:not(.instr)").nth(2).click(); await page.wait_for_timeout(400)
            ro = await page.evaluate("[...document.querySelectorAll('#editor textarea')].filter((t) => !t.disabled).length")
            check("…clip 3 can be edited", ro > 0, ro)
            await page.evaluate("H3Editor.state.plan.clips[2].summary = 'clip 3 rewritten'; H3Editor.state.dirty = true")
            await takes_screen(page); await page.wait_for_timeout(1200)
            saved = call(S, P + "/plan?branch=b1")
            check("…and saved while clip 5 is made", saved["plan"]["clips"][2]["summary"] == "clip 3 rewritten" and saved["frozen"]["launched"] == [5], saved.get("frozen"))
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
    # the user's case: a clip that continues the scene made first, while clips 1-4 still have no take
    m = call(S, P + "/plan?branch=b1")
    six = json.loads(json.dumps(m["plan"]["clips"][4])); six.update(name="la_suite", frames=107, **{"continue": True})
    m["plan"]["clips"].append(six)
    r = call(S, P + "/plan", {"branch": "b1", "plan": m["plan"]}, "PUT")
    check("a clip 6 added after the scene (it continues it)", "HTTP" not in r, r)
    take5 = [j for j in call(S, P + "/jobs")["jobs"] if j["clip"] == 5][0]["take_id"]
    tw = call(S, P + f"/plan?branch=b1&leaf={take5}")
    check("the plan from the scene made first: clips 1-4 from the master plan, then its take", "HTTP" not in tw
          and tw.get("locked") == 5 and tw.get("chain") == [None, None, None, None, take5] and len(tw["plan"]["clips"]) == 6, tw.get("error") or (tw.get("locked"), tw.get("chain")))
    r6 = call(S, P + "/generate", {"clip": 6, "branch": "b1", "line": True, "random": True})
    check("clip 6, which continues it, is launched before clips 1-4", "take_id" in r6, r6)
    fork = call(S, P + "/generate", {"clip": 5, "branch": "b1", "random": True})
    check("…and a new take of the scene, without a take before it", "take_id" in fork, fork)
    jobs = run()
    check("…both made", all(j["status"] == "done" for j in jobs), [(j["clip"], j["status"], j.get("error")) for j in jobs])
    a6 = call(S, P + "/assemble", {"clip": 6, "take": r6.get("take_id"), "branch": "b1"})
    check("0.53.9: while clips 1-4 have no take, the portion 5-6 is assembled", a6.get("first") == 5 and a6.get("clips") == 6, a6)
    run()
    part = call(S, P + "/exports")["exports"]
    pdur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 f"{root}/projets/rue/{part[0]['file']}"], capture_output=True, text=True).stdout.strip() or 0) if part else 0
    check("…its video holds clips 5 and 6 only", part and part[0].get("first") == 5 and abs(pdur - ((175 - 39) + (107 - 39)) / 24) < 0.3,
          (pdur, part[:1]))
    # ▶▶: clips 1-4, then the whole video with the scene made first
    dry = call(S, P + "/branches/b1/fill", {"dry_run": True})
    check("▶▶ proposes what is missing (clips 1-4)", [i["clip"] for i in dry["items"]] == [1, 2, 3, 4], dry)
    out = call(S, P + "/branches/b1/fill", {"dry_run": False, "assemble": True})
    jobs = run()
    check("…all made, then assembled", all(j["status"] == "done" for j in jobs) and any(j.get("kind") == "assemble" for j in jobs), jobs)
    exp = [e for e in call(S, P + "/exports")["exports"] if (e.get("first") or 1) == 1]
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                f"{root}/projets/rue/{exp[0]['file']}"], capture_output=True, text=True).stdout.strip() or 0) if exp else 0
    # the five clips one after the other, less 39 frames of context after clip 1 (continued, or the hidden lead-in
    # of the new scene)
    want = (209 + (209 - 39) + (209 - 39) + (175 - 39) + (175 - 39) + (107 - 39)) / 24
    check("…the video holds the six clips, clips 5 and 6 included", exp and abs(dur - want) < 0.3, (dur, want))
    rec = call(S, P + "/takes")
    check("the line: a take for every clip", sorted(int(c["index"]) for c in rec["clips"] if c["takes"]) == [1, 2, 3, 4, 5, 6])
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
