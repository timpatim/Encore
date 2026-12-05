"""0.53.5: projects kept apart and requests kept in order.
- A delayed save carries the page's id and a growing number: one that arrives after a later one is ignored.
- Changes of one project never cross (one at a time per project); two projects do not wait for each other.
- In the page: a LoRA added then chosen while the first save is held up still ends with the file chosen on the server
  (the saves leave one at a time); « Saved ✓ »; the settings window shows what the server holds.
- An answer of project A that comes back once project B is open changes nothing in B."""
import asyncio, json, os, shutil, subprocess, sys, threading, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import ENCORE, CHROME  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8254"; M = "http://127.0.0.1:8771"
OK = []
def check(name, cond, info=""):
    OK.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
def call(path, body=None, method=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(S + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-Encore": "1", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r: return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}

root = "/tmp/h3s_l1"; shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8254", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("l1_srv.log", "w"))
time.sleep(1.5)
LOG = f"{root}/logs/encore.log"
try:
    for n in ("alpha", "beta"):
        call("/api/projects", {"name": n, "mode": "free"})
    A, B = "/api/projects/alpha", "/api/projects/beta"
    # ---- the server: order of the delayed saves
    st = call(A)["settings"]
    newer = dict(st, steps=12); older = dict(st, steps=3)
    call(A + "/settings", newer, "PUT", {"X-Encore-Page": "pg1", "X-Encore-Seq": "5"})
    out = call(A + "/settings", older, "PUT", {"X-Encore-Page": "pg1", "X-Encore-Seq": "4"})
    check("a save older than one already applied (same page) is ignored, and said", out.get("stale") is True and call(A)["settings"]["steps"] == 12, out)
    check("…and logged", "save ignored" in open(LOG, encoding="utf-8").read())
    call(A + "/settings", dict(st, steps=7), "PUT", {"X-Encore-Page": "pg2", "X-Encore-Seq": "1"})
    check("another page has its own numbers", call(A)["settings"]["steps"] == 7)
    call(A + "/settings", dict(st, steps=9), "PUT")
    check("a save without numbers is applied as before", call(A)["settings"]["steps"] == 9)
    # ---- changes of the same project at the same moment: none lost (settings and the branch's name, 25 times)
    lost = []
    for i in range(25):
        cur = call(A)["settings"]
        t1 = threading.Thread(target=call, args=(A + "/settings", dict(cur, steps=20 + i), "PUT"))
        t2 = threading.Thread(target=call, args=(A + "/branches/b1", {"name": f"branche {i}"}, "PUT"))
        t1.start(); t2.start(); t1.join(); t2.join()
        pr = call(A)
        if pr["settings"]["steps"] != 20 + i or pr["branches"][0]["name"] != f"branche {i}":
            lost.append((i, pr["settings"]["steps"], pr["branches"][0]["name"]))
    check("two changes of one project at once: both kept, 25 times out of 25", not lost, lost)
    # ---- a change refused is logged
    call(A + "/branches/zz", {"name": "x"}, "PUT")
    check("a change refused is in the log", "refused: PUT /api/projects/alpha/branches/zz" in open(LOG, encoding="utf-8").read())
    st_b = call(B)["settings"]; st_b["loras"] = [{"name": "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors", "strength": 1.0, "enabled": False}]
    call(B + "/settings", st_b, "PUT")

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1600, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','beta')"); await page.reload(); await page.wait_for_timeout(1500)
            # the first save of the settings held up 1.5 s on its way (a busy server): the second must not pass it
            held = {"n": 0}
            async def slow(route):
                if route.request.method == "PUT":
                    held["n"] += 1
                    if held["n"] == 1:
                        await asyncio.sleep(1.5)
                await route.continue_()
            await page.route("**/api/projects/beta/settings", slow)
            await page.locator("button", has_text="Project settings").first.click(); await page.wait_for_timeout(1200)
            box = page.locator(".studio-loras").first
            await box.locator("button", has_text="Add a LoRA").click(); await page.wait_for_timeout(700)      # 1st save (an empty line)
            await box.locator(".studio-lora select").nth(1).select_option("feu.safetensors"); await page.wait_for_timeout(100)  # 2nd save
            await page.locator(".tk-modal .tk-box-head button").last.click()
            await page.wait_for_timeout(2600)
            loras = call(B)["settings"]["loras"]
            check("a LoRA unchecked, a second one added then chosen while the first save is held up: the server has it",
                  [(l["name"], l["enabled"]) for l in loras] == [("minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors", False), ("feu.safetensors", True)], loras)
            await page.unroute("**/api/projects/beta/settings")
            # the window shows what the server holds, and « Saved ✓ »
            st2 = call(B)["settings"]; st2["steps"] = 17; call(B + "/settings", st2, "PUT")          # changed from outside the page
            await page.locator("button", has_text="Project settings").first.click(); await page.wait_for_timeout(1200)
            steps = await page.evaluate("H3Studio.state.settings.steps")
            check("the settings window reads the server when it opens", steps == 17, steps)
            await page.locator(".studio-loras .studio-lora input[type=number]").first.fill("0.8")
            await page.locator(".studio-loras .studio-lora input[type=number]").first.dispatch_event("change"); await page.wait_for_timeout(900)
            check("« Saved ✓ » after a save", "Saved" in await page.locator(".tk-modal .settings-saved").inner_text())
            await page.locator(".tk-modal .tk-box-head button").last.click(); await page.wait_for_timeout(500)
            # an answer of beta coming back once alpha is open changes nothing in alpha
            async def late(route):
                await asyncio.sleep(1.5); await route.continue_()
            await page.route("**/api/projects/beta/branches/b1", late)
            await page.evaluate("H3Studio.kit.putBranch('b1', { name: 'beta renamed' }).catch(() => {})")
            await page.wait_for_timeout(200)
            await page.evaluate("localStorage.setItem('h3studio.project','alpha')")
            opened = await page.evaluate("(async () => { await H3Studio.openProject('alpha'); return H3Studio.state.name; })()")
            await page.wait_for_timeout(2200)
            names = await page.evaluate("H3Studio.state.branches.map((b) => b.name)")
            check("beta's late answer is not applied to alpha (its branches stay)", opened == "alpha" and names == [call(A)["branches"][0]["name"]], (opened, names))
            check("…and beta's change is saved in beta", call(B)["branches"][0]["name"] == "beta renamed")
            dialogs = await page.locator(".h3-dlg").count()
            check("…without any message", dialogs == 0)
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
