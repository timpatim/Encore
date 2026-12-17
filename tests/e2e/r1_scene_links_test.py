"""0.54.2: a new scene (✂) depends on nothing of the take it was timed after. 🗑 on a take takes only the takes that
continue it: the new scene after it stays, alone (its plan, the selection, the assembly of its portion); a branch
that took the deleted take over gets a free clip there instead of losing what follows; a new scene waiting in the
queue neither blocks the deletion of the take before it nor is cancelled with the generation before it; the takes of
the master line launched in any order stay on one row."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8263"; M = "http://127.0.0.1:8771"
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
    for _ in range(100):
        time.sleep(0.6); call(M, "/test/run", {})
        js = jobs()
        if js and all(j["status"] in ("done", "error", "cancelled") for j in js): break
def gen(body):
    r = call(S, P + "/generate", dict({"random": True}, **body))
    return r.get("take_id"), r
def selected():
    rec = call(S, P + "/takes")
    return rec.get("selection_branch"), {int(c["index"]): c["selected"] for c in rec["clips"] if c.get("selected")}
def take_ids():
    return {t["id"] for c in call(S, P + "/takes")["clips"] for t in c["takes"]}

root = tmp("h3s_r1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8263", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("r1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    m = call(S, P + "/plan?branch=b1")
    six = json.loads(json.dumps(m["plan"]["clips"][4])); six.update(name="la_suite", frames=102, **{"continue": True})
    m["plan"]["clips"].append(six)
    call(S, P + "/plan", {"branch": "b1", "plan": m["plan"]}, "PUT")
    # the line: 1 ↪ 2 ↪ 3 ↪ 4, 5 a new scene timed after 4, 6 ↪ 5
    t = {}
    for k in range(1, 7):
        t[k], _ = gen({"clip": k, "branch": "b1", "line": True})
    run()
    check("the line 1-6 made", all(t.values()) and all(j["status"] == "done" for j in jobs()), [(j["clip"], j["status"], j.get("error")) for j in jobs()])
    dup = call(S, P + "/branches", {"how": "clips", "source": "b1", "leaf": t[6]})
    b2 = (dup.get("branch") or {}).get("id")
    cp = {int(k): v for k, v in (dup.get("copies") or {}).items()}
    check("a copy of the branch copies the six clips", b2 and sorted(cp) == [1, 2, 3, 4, 5, 6] and not set(cp.values()) & set(t.values()), dup.get("copies"))
    call(S, P + "/selection", {"selection": {"branch": "b1", **{str(k): t[k] for k in t}}}, "PUT")
    # 🗑 on clip 4
    ask = call(S, P + "/takes/delete", {"take": t[4]})
    check("🗑 on 4: only 4 goes (5 is a new scene: it does not continue it)", [x[1] for x in ask.get("takes") or []] == [t[4]], ask.get("takes"))
    out = call(S, P + "/takes/delete", {"take": t[4], "confirm": True})
    ids = take_ids()
    check("…deleted: 5 and 6 stay", out.get("deleted") and t[4] not in ids and t[5] in ids and t[6] in ids, out)
    check("…the copies in the other branch are untouched", all(cp[k] in ids for k in cp), [k for k in cp if cp[k] not in ids])
    twc = call(S, P + f"/plan?branch={b2}&leaf={cp[6]}")
    check("…the copy's chain is whole", twc.get("chain") == [cp[k] for k in range(1, 7)], twc.get("chain"))
    br, sel = selected()
    check("the selection keeps 5 → 6 after the gap", br == "b1" and sel == {1: t[1], 2: t[2], 3: t[3], 5: t[5], 6: t[6]}, (br, sel))
    tw = call(S, P + f"/plan?branch=b1&leaf={t[6]}")
    check("the plan of 6: clip 4 from the master plan", "HTTP" not in tw and tw.get("chain") == [t[1], t[2], t[3], None, t[5], t[6]] and tw.get("gaps") == [4],
          tw.get("error") or tw.get("chain"))
    a = call(S, P + "/assemble", {"clip": 6, "take": t[6], "branch": "b1"})
    a2 = call(S, P + "/assemble", {"clip": 6, "take": cp[6], "branch": b2})
    check("assembling 6 gives the portion 5-6 in the branch, the whole line in the copy", a.get("first") == 5 and (a2.get("first") or 1) == 1, (a, a2))
    run()
    # the line goes on: 4 again, then the twig is whole again
    t4b, _ = gen({"clip": 4, "branch": "b1", "line": True})
    run()
    tw = call(S, P + f"/plan?branch=b1&leaf={t[6]}")
    check("a new take of 4 on the line: the plan of 6 goes through it", tw.get("chain") == [t[1], t[2], t[3], t4b, t[5], t[6]], tw.get("chain"))
    # the queue: a new scene waiting after a take neither blocks its deletion nor waits for its generation
    r4, _ = gen({"clip": 4, "branch": "b1", "after": t[3]})
    run()
    s5, s5r = gen({"clip": 5, "branch": "b1", "after": r4})
    check("a new scene queued after a take does not wait for it", s5 and not s5r.get("parentJob"), s5r)
    out = call(S, P + "/takes/delete", {"take": r4, "confirm": True})
    check("…that take can be deleted while the scene waits", out.get("deleted"), out)
    check("…the scene still waits", any(j["take_id"] == s5 and j["status"] == "queued" for j in jobs()))
    p4, _ = gen({"clip": 4, "branch": "b1", "after": t[3]})
    s5b, s5br = gen({"clip": 5, "branch": "b1", "after": p4})
    pj = next(j for j in jobs() if j["take_id"] == p4)
    call(S, P + "/cancel", {"ids": [pj["id"]]})
    st = {j["take_id"]: j["status"] for j in jobs()}
    check("cancelling the generation before it does not cancel the new scene", st.get(p4) in (None, "cancelled") and st.get(s5b) == "queued", st)
    run()
    check("…the scene is made, alone", s5b in take_ids())

    # the screenshot's case: on a copy of the master plan, the new scene launched first, then the clips before it
    cp = call(S, P + "/branches", {"how": "copy", "source": "b1"})
    b3 = cp["branch"]["id"]
    order = [5, 1, 2, 3, 4, 6]
    for k in order:
        gen({"clip": k, "branch": b3, "line": True})

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1700, "height": 1000}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(2000)
            await takes_screen(page); await page.wait_for_timeout(1500)
            ys = await page.evaluate(f"""(() => {{
                const g = H3Takes.state.graph; const out = {{}};
                for (const n of Object.values(g.byKey)) if ((n.kind === 'ghost') && (n.job.branch === '{b3}') && n.line) out[n.index] = n.y;
                return out; }})()""")
            check("launched in any order, the master line stays on one row", len(ys) == 6 and len(set(ys.values())) == 1, ys)
            ys1 = await page.evaluate(f"""(() => {{
                const g = H3Takes.state.graph; const out = {{}};
                for (const id of {json.dumps([t[1], t[3], t4b, t[5], t[6]])}) {{ const n = g.byKey['t:' + id]; if (n) out[n.index] = n.y; }}
                return out; }})()""")
            check("…and after a take deleted, the line of b1 too", len(ys1) == 5 and len(set(ys1.values())) == 1, ys1)
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
