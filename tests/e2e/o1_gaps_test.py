"""0.53.9: a selection with gaps (clips without a take before a new scene made alone): « 1 → 2 ⋯ 5 → 6 ». The
selection keeps both portions (page, server, harvest, trash); the plan of the selection takes the gap from the master
plan; « assembler » on a clip after a gap assembles its portion (5–6), the labels say so; the duplicate dialog shows
the gap and leaves it free; folding goes on past the gap; ▶▶ fills the gap and assembles the whole twig. In a normal
branch and in a duplicated one."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8259"; M = "http://127.0.0.1:8771"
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
    return call(S, P + "/jobs")["jobs"]
def selected():
    rec = call(S, P + "/takes")
    return rec.get("selection_branch"), {int(c["index"]): c["selected"] for c in rec["clips"] if c.get("selected")}
def copy_of(index, take):
    try:
        return (json.load(open(f"{root}/projets/rue/takes/clip_{index:03d}/{take}.json")).get("studio") or {}).get("copy_of") or {}
    except OSError:
        return {}
def duration(rel):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          f"{root}/projets/rue/{rel}"], capture_output=True, text=True).stdout.strip()
    return float(out or 0)

root = tmp("h3s_o1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8259", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("o1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
# lengths: 1 = 209, 2 = 209, 3 = 209, 4 = 175, 5 = 175 (new scene), 6 = 107 (continues 5); 39 frames of context
PART12 = (209 + (209 - 39)) / 24
PART56 = (175 + 102) / 24                 # 0.64: visible lengths, a new scene without lead-in
WHOLE = (209 + 170 + 170 + 136 + 175 + 102) / 24
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    m = call(S, P + "/plan?branch=b1")
    six = json.loads(json.dumps(m["plan"]["clips"][4])); six.update(name="la_suite", frames=102, **{"continue": True})
    m["plan"]["clips"].append(six)
    call(S, P + "/plan", {"branch": "b1", "plan": m["plan"]}, "PUT")
    # the gap: 1 → 2, nothing for 3-4, then 5 (a new scene made alone) → 6
    ids = {}
    for k in (1, 2, 5, 6):
        r = call(S, P + "/generate", {"clip": k, "branch": "b1", "line": True, "random": True})
        ids[k] = r.get("take_id")
    jobs = run()
    check("1, 2, 5 and 6 made", all(ids.values()) and all(j["status"] == "done" for j in jobs), [(j["clip"], j["status"], j.get("error")) for j in jobs])
    t1, t2, t5, t6 = ids[1], ids[2], ids[5], ids[6]
    # 3: the harvest keeps the picks before the gap
    br, sel = selected()
    check("harvest: the selection is 1 → 2 ⋯ 5 → 6", br == "b1" and sel == {1: t1, 2: t2, 5: t5, 6: t6}, (br, sel))
    # 2: the selection saved whole keeps both portions
    call(S, P + "/selection", {"selection": {"branch": "b1", "1": t1, "2": t2, "5": t5, "6": t6}}, "PUT")
    check("save: both portions kept", selected()[1] == {1: t1, 2: t2, 5: t5, 6: t6}, selected())
    # 6 / 8: the plan of the selection: the gap from the master plan
    tw = call(S, P + f"/plan?branch=b1&leaf={t6}")
    check("plan of the selection: 6 clips, the gap 3-4 from the master plan", "HTTP" not in tw and len(tw["plan"]["clips"]) == 6
          and tw.get("chain") == [t1, t2, None, None, t5, t6] and tw.get("gaps") == [3, 4]
          and tw["plan"]["clips"][2]["summary"] == m["plan"]["clips"][2]["summary"], tw.get("error") or (tw.get("chain"), tw.get("gaps")))
    # 10: assembling a portion
    a2 = call(S, P + "/assemble", {"clip": 2, "take": t2, "branch": "b1"})
    a6 = call(S, P + "/assemble", {"clip": 6, "take": t6, "branch": "b1"})
    check("assemble on 2: clips 1-2", a2.get("first") == 1 and a2.get("clips") == 2, a2)
    check("assemble on 6: the portion 5-6 (after the gap)", a6.get("first") == 5 and a6.get("clips") == 6, a6)
    run()
    exp = {(e.get("first") or 1, e.get("clips")): e for e in call(S, P + "/exports")["exports"]}
    check("…the videos: 1-2 and 5-6, of the right lengths", (1, 2) in exp and (5, 6) in exp
          and abs(duration(exp[(1, 2)]["file"]) - PART12) < 0.3 and abs(duration(exp[(5, 6)]["file"]) - PART56) < 0.3,
          {k: duration(v["file"]) for k, v in exp.items()})
    infos = json.load(open(f"{root}/projets/rue/exports/{exp[(5, 6)]['file'].split('/')[-1][:-4]}.infos.json"))
    check("…its information: clips 5 and 6, from 0 s", [c["index"] for c in infos["clips"]] == [5, 6]
          and infos["clips"][0]["video"]["start_frame"] == 0 and infos["video"].get("first_clip") == 5, infos["clips"][:1])

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1700, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1500)
            # 1 / 11: the page resumes after the gap
            bar = await page.inner_text(".tk-selbar")
            check("selection bar: « 1 → 2 ⋯ 5 → 6 »", "1 → 2 ⋯ 5 → 6" in bar, bar)
            chosen = await page.evaluate("Object.fromEntries(Object.entries(H3Takes.state.resolved).filter(([k, v]) => v && v.chosen).map(([k, v]) => [k, v.chosen]))")
            check("…the page's selection holds 5 and 6", chosen == {"1": t1, "2": t2, "5": t5, "6": t6}, chosen)
            btns = await page.eval_on_selector_all(".tk-selbar button", "e => e.map(x => x.textContent)")
            check("…its assembly button: « assemble 5–6 »", "▶ assemble 5–6" in btns, btns)
            asm = await page.evaluate("""(ids) => ids.map((id) => { const c = document.querySelector(`.tk-card[data-take='${id}'] .tk-asm-btn`); return c ? c.textContent : null; })""", [t2, t6])
            check("take buttons: « assemble 1–2 » on 2, « assemble 5–6 » on 6", asm == ["▶ assemble 1–2", "▶ assemble 5–6"], asm)
            # 7: the duplicate dialog shows the gap; the gap is left free
            await page.evaluate("H3Branch.create({ duplicate: true, how: 'clips', source: 'b1' })"); await page.wait_for_timeout(1200)
            clips = await page.eval_on_selector_all(".br-pick .br-clip", "e => e.map(x => +x.dataset.clip)")
            gaps = await page.eval_on_selector_all(".br-pick .br-gap", "e => e.map(x => x.textContent)")
            free = await page.inner_text(".br-free") if await page.locator(".br-free").count() else ""
            check("duplicate: clips 1, 2, 5, 6 with a « ⋯ » between 2 and 5", clips == [1, 2, 5, 6] and gaps == ["⋯"], (clips, gaps))
            check("…clips 3-4 left free", "3→4" in free, free)
            await page.locator(".br-new + .tk-inline button.primary").click(); await page.wait_for_timeout(2000)
            data = call(S, P)
            dup = [x for x in data["branches"] if x["id"] != "b1"]
            check("…the duplicated branch is made", len(dup) == 1, [x["id"] for x in data["branches"]])
            b2 = dup[0]["id"] if dup else None
            # 5: folding b1, the selection goes to b2's first twig, past the gap
            await takes_screen(page); await page.wait_for_timeout(800)
            await page.locator(".tk-band-head[data-branch='b1'] .tk-fold").first.click(); await page.wait_for_timeout(2000)
            br2, sel2 = selected()
            orig = {1: t1, 2: t2, 5: t5, 6: t6}
            check("fold: the first twig of the copy goes on past the gap, on the copies of 1, 2, 5, 6", br2 == b2 and sorted(sel2) == [1, 2, 5, 6]
                  and all(sel2[k] != orig[k] and copy_of(k, sel2[k]).get("take") == orig[k] for k in orig), (br2, sel2))
            bar = await page.inner_text(".tk-selbar")
            check("…its bar: « 1 → 2 ⋯ 5 → 6 », « assemble 5–6 »", "1 → 2 ⋯ 5 → 6" in bar and "assemble 5–6" in bar, bar)
            check("no page error", not errs, errs)
            await b.close()
            return b2, sel2
    b2, cp = asyncio.run(main())
    c1, c2, c5, c6 = cp.get(1), cp.get(2), cp.get(5), cp.get(6)
    # the duplicated branch: the same things
    tw2 = call(S, P + f"/plan?branch={b2}&leaf={c6}")
    check("copy: the plan of the selection, the gap from its master plan", "HTTP" not in tw2 and tw2.get("chain") == [c1, c2, None, None, c5, c6]
          and tw2.get("gaps") == [3, 4], tw2.get("error") or (tw2.get("chain"), tw2.get("gaps")))
    a6b = call(S, P + "/assemble", {"clip": 6, "take": c6, "branch": b2})
    check("copy: assemble on 6 gives 5-6", a6b.get("first") == 5 and a6b.get("clips") == 6, a6b)
    run()
    # 9: ▶▶ fills the gap and assembles the whole twig, in the copy
    dry = call(S, P + f"/branches/{b2}/fill", {"dry_run": True, "leaf": c6})
    check("copy: ▶▶ proposes the gap (3, 4)", [i["clip"] for i in dry.get("items") or []] == [3, 4], dry)
    call(S, P + f"/branches/{b2}/fill", {"dry_run": False, "assemble": True, "leaf": c6})
    jobs = run()
    check("…made, then assembled", all(j["status"] == "done" for j in jobs), [(j["clip"], j.get("kind"), j["status"], j.get("error")) for j in jobs])
    full = [e for e in call(S, P + "/exports")["exports"] if e.get("branch") == b2 and (e.get("first") or 1) == 1 and e.get("clips") == 6]
    check("…the video of the copy holds the six clips", full and abs(duration(full[0]["file"]) - WHOLE) < 0.3, full[:1] and duration(full[0]["file"]))
    br3, sel3 = selected()
    check("…its selection: 1 → 6 without a gap", br3 == b2 and sorted(sel3) == [1, 2, 3, 4, 5, 6] and sel3[5] == c5 and sel3[6] == c6, (br3, sel3))
    # 9 in the normal branch
    call(S, P + "/selection", {"selection": {"branch": "b1", "1": t1, "2": t2, "5": t5, "6": t6}}, "PUT")
    dry = call(S, P + "/branches/b1/fill", {"dry_run": True, "leaf": t6})
    check("b1: ▶▶ proposes the gap (3, 4)", [i["clip"] for i in dry.get("items") or []] == [3, 4], dry)
    # 4: the trash removes only what goes: deleting clip 1 takes 1 and 2 (made after it), 5 → 6 stay chosen
    out = call(S, P + "/takes/delete", {"take": t1, "confirm": True})
    br4, sel4 = selected()
    check("trash: deleting 1 (and 2) keeps 5 → 6 chosen", out.get("deleted") and br4 == "b1" and sel4 == {5: t5, 6: t6}, (out.get("deleted"), br4, sel4))
    a6c = call(S, P + "/assemble", {"clip": 6, "take": t6, "branch": "b1"})
    check("…and 5-6 can still be assembled", a6c.get("first") == 5, a6c)
    run()
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
