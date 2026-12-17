"""0.60: duplicating a branch copies its takes. The user's case: a master plan of 8 clips made, new takes on some
clips, a selection through them, then a duplicate keeping only some portions (1-3 and 7-8). In the new branch:
the copies are real takes of their own (new ids, own files), a click on a copy selects in the new branch only (no card
of the other branch chosen), a generation after a copied scene start does not wait for the clips left free, and the
⧉ badge lights the original, takes the view to it, and says when the original was deleted."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen, restart_mock  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8275"; M = "http://127.0.0.1:8771"; P = "/api/projects/rue"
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
    for _ in range(150):
        time.sleep(0.5); call(M, "/test/run", {})
        jobs = call(S, P + "/jobs")["jobs"]
        if jobs and all(j["status"] in ("done", "error", "cancelled") for j in jobs): break
    return call(S, P + "/jobs")["jobs"]
def record(index, take):
    try:
        return json.load(open(f"{root}/projets/rue/takes/clip_{index:03d}/{take}.json"))
    except OSError:
        return None
def selection():
    return json.load(open(f"{root}/projets/rue/selection.json"))

restart_mock()
root = tmp("h3s_y1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
os.makedirs(os.path.join(ENCORE, "tests", "e2e", "out"), exist_ok=True)
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8275", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL,
                       stderr=open(os.path.join(ENCORE, "tests", "e2e", "out", "y1_srv.log"), "w"))
time.sleep(1.5)
plan = json.load(open(fixture("rue_test_v1.plan.json")))
cont = [False, True, True, False, True, True, False, True]          # scenes 1-3 | 4-6 | 7-8
clips = []
for k, c in enumerate(cont):
    x = json.loads(json.dumps(plan["clips"][k % len(plan["clips"])])); x["name"] = f"c{k + 1}"; x["continue"] = c; x["frames"] = 119 if c else 124; clips.append(x)   # 0.64: visible lengths
plan["clips"] = clips
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=json.dumps(plan).encode(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    call(S, P + "/branches/b1/fill", {"dry_run": False, "assemble": False}); run()
    L = {c["index"]: c["takes"][0]["id"] for c in call(S, P + "/takes")["clips"]}
    check("the master plan made: 8 clips", sorted(L) == list(range(1, 9)), L)
    def gen(clip, after):
        r = call(S, P + "/generate", {"clip": clip, "after": after, "branch": "b1", "random": True, "plan_from": after}); run(); return r.get("take_id")
    R2 = gen(2, L[1]); R3 = gen(3, R2)
    R4 = gen(4, L[3]); R5 = gen(5, R4); R6 = gen(6, R5)
    check("new takes of 2-3 and 4-6", all((R2, R3, R4, R5, R6)))
    names = {v: f"L{k}" for k, v in L.items()}; names.update({R2: "R2", R3: "R3", R4: "R4", R5: "R5", R6: "R6"})

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1700, "height": 1000}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1500)
            async def click(take, band):
                await page.evaluate(f"document.querySelector(\".tk-card[data-take='{take}'][data-band='{band}']\").click()"); await page.wait_for_timeout(700)
            for t in (R3, R6, L[8]):
                await click(t, "b1")
            s = selection()
            check("the selection goes through the new takes: 1, R2, R3, R4, R5, R6, 7, 8",
                  [names.get(s.get(str(k))) for k in range(1, 9)] == ["L1", "R2", "R3", "R4", "R5", "R6", "L7", "L8"], {k: names.get(v, v) for k, v in s.items()})
            # ---------------- the duplicate: 1-3 and 7-8 kept, 4-6 left free
            dup = call(S, P + "/branches", {"how": "clips", "source": "b1", "leaf": L[8], "keep": [1, 2, 3, 7, 8]})
            C = {int(k): v for k, v in (dup.get("copies") or {}).items()}
            B = (dup.get("branch") or {}).get("id")
            src = {1: L[1], 2: R2, 3: R3, 7: L[7], 8: L[8]}
            check("five copies, new ids", sorted(C) == [1, 2, 3, 7, 8] and not set(C.values()) & set(src.values()), dup)
            recs = {k: record(k, C[k]) for k in C}
            check("…each one a take of the new branch, on its line, marked « copy of »", all(r and (r.get("studio") or {}).get("branch") == B
                  and (r.get("studio") or {}).get("line") and (r.get("studio") or {}).get("copy_of") == {"take": src[k], "branch": "b1"} for k, r in recs.items()),
                  {k: (r or {}).get("studio") for k, r in recs.items()})
            check("…its own files", all(os.path.isfile(f"{root}/projets/rue/takes/clip_{k:03d}/{C[k]}.{ext}") for k in C for ext in ("mp4", "safetensors")))
            preds = {k: (recs[k].get("studio") or {}).get("predecessor") for k in C}
            check("…the links follow the copies: 2 ← 1, 3 ← 2, 8 ← 7, nothing before 1 and 7",
                  preds[2] == C[1] and preds[3] == C[2] and preds[8] == C[7] and not preds[1] and not preds[7], preds)
            names.update({v: f"C{k}" for k, v in C.items()})
            await page.reload(); await page.wait_for_timeout(1500); await takes_screen(page); await page.wait_for_timeout(2000)
            # ---------------- clicks on the copies select in the new branch only
            await click(C[8], B)
            s = selection()
            check("click on the copy of 8: the selection is in the new branch, 7-8 from the copies",
                  s.get("branch") == B and s.get("7") == C[7] and s.get("8") == C[8], {k: names.get(v, v) for k, v in s.items()})
            await click(C[3], B)
            s = selection()
            check("click on the copy of 3: 1-3 and 7-8 chosen, all copies", s.get("branch") == B
                  and {k: s.get(str(k)) for k in (1, 2, 3, 7, 8)} == C and not any(s.get(str(k)) for k in (4, 5, 6)), {k: names.get(v, v) for k, v in s.items()})
            bands = await page.eval_on_selector_all(".tk-card.chosen[data-take]", "e => e.map(x => x.dataset.band)")
            check("…no card of the other branch is chosen (no link lit there)", bands and set(bands) == {B}, bands)
            # ---------------- the ⧉ badge
            tags = await page.eval_on_selector_all(f".tk-card[data-band='{B}'] .tk-copy-tag", "e => e.map(x => [x.closest('.tk-card').dataset.take, x.title])")
            bname = next(x["name"] for x in call(S, P)["branches"] if x["id"] == "b1")
            check("the five copies carry ⧉ with « Copied from « Branch » — click to go there »", sorted(t[0] for t in tags) == sorted(C.values())
                  and all(t[1] == f"Copied from « {bname} » — click to go there" for t in tags), tags)
            orig = lambda: page.eval_on_selector_all(".tk-card.tk-origin", "e => e.map(x => x.dataset.take)")  # noqa: E731
            await page.locator(f".tk-card[data-take='{C[2]}'][data-band='{B}'] .tk-copy-tag").hover(); await page.wait_for_timeout(300)
            lit = await orig()
            check("hovering ⧉ lights the original", lit == [R2], [names.get(x, x) for x in lit])
            await page.mouse.move(5, 5); await page.wait_for_timeout(300)
            check("…and leaving puts it out", await orig() == [])
            await page.locator(".tk-band-head[data-branch='b1'] .tk-fold").first.click(); await page.wait_for_timeout(1200)
            check("(b1 folded)", await page.locator(f".tk-card[data-take='{R2}']").count() == 0)
            await page.locator(f".tk-card[data-take='{C[2]}'][data-band='{B}'] .tk-copy-tag").click(); await page.wait_for_timeout(1800)
            seen = await page.evaluate(f"""() => {{
                const vp = document.querySelector('.tk-viewport'), c = document.querySelector(".tk-card[data-take='{R2}']");
                if (!c) return null;
                const r = c.getBoundingClientRect(), v = vp.getBoundingClientRect();
                return {{ flash: c.classList.contains('tk-flash'), inside: r.top >= v.top && r.bottom <= v.bottom && r.left >= v.left && r.right <= v.right }};
            }}""")
            check("click on ⧉: the branch of the original unfolds, the view goes to it, it flashes", seen and seen["flash"] and seen["inside"], seen)
            s = selection()
            check("…the selection is unchanged", s.get("branch") == B and s.get("2") == C[2], {k: names.get(v, v) for k, v in s.items()})
            # ---------------- generation after a copied scene start: not blocked by the clips left free
            j = call(S, P + "/generate", {"clip": 8, "branch": B, "random": True, "after": C[7], "plan_from": C[8]})
            check("a new take of 8 after the copy of 7 is accepted, waiting for nothing", j.get("take_id") and not j.get("parentJob") and "HTTP" not in j, j)
            jobs = run()
            check("…and made", any(x.get("take_id") == j.get("take_id") and x["status"] == "done" for x in jobs), [(x["clip"], x["status"], x.get("error")) for x in jobs][-3:])
            # ---------------- the original deleted: the copy stays, its badge says so
            out = call(S, P + "/takes/delete", {"take": L[8], "confirm": True})
            check("deleting the original of 8 in b1 leaves its copy", out.get("deleted") and record(8, C[8]) and os.path.isfile(f"{root}/projets/rue/takes/clip_008/{C[8]}.mp4"), out)
            await page.reload(); await page.wait_for_timeout(1500); await takes_screen(page); await page.wait_for_timeout(2000)
            tag = await page.evaluate(f"(() => {{ const t = document.querySelector(\".tk-card[data-take='{C[8]}'][data-band='{B}'] .tk-copy-tag\"); return t ? [t.classList.contains('gone'), t.title] : null; }})()")
            check("…its ⧉ greyed: « Copied from a deleted take »", tag == [True, "Copied from a deleted take"], tag)
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
