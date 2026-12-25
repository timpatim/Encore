"""0.73.0: Draft-to-target latent upscale branch (pass 2 only) — full E2E test:
- Duplicate branch dialog: 'upscale to a new resolution' option, clip picker, target size, locked upscale settings
- New branch shows pending draft cells with draft preview video, amber 'to regenerate' badge, and resolution pill
- Clip 1 active, continuing clip 2 locked until clip 1 finishes; non-draft clip 3 stays a regular cell
- Branch size and upscale settings locked (API refuses resize, launch panel shows locked banner & no upscale editor)
- Clip 1 generation runs ONLY pass-2 sampler ('75', no '25') on draft latent with LBH 3D + ManualSigmas + locked audio mask
- Regenerated Clip 1 replaces the draft cell in-place; forking Clip 1 re-runs pass-2 from the same draft latent
- ▶▶ fill chains Clip 2 (draft upscale with Clip 1 high-res context + Clip 2 draft latent) then Clip 3 (normal high-res gen)
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CHROME, ENCORE, launch_go, restart_mock, takes_screen, tmp  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

S = "http://127.0.0.1:8269"
M = "http://127.0.0.1:8771"
OK = []


def check(name, cond, info=""):
    OK.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name, "" if cond else info)


def call(base, path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(
        base + path, data=data, method=method or ("POST" if data is not None else "GET"),
        headers={"Content-Type": "application/json", "X-Encore": "1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}


P = "/api/projects/draftup"


def drain_one():
    """Runs one pending job in mock ComfyUI and captures its clip_info."""
    for _ in range(120):
        time.sleep(0.25)
        try:
            call(M, "/test/run", {})
        except Exception:
            pass
        jobs = call(S, P + "/jobs")["jobs"]
        if not any(j["status"] in ("queued", "running", "harvest") for j in jobs):
            break
    time.sleep(0.4)
    return call(M, "/test/cap", {})


restart_mock()
root = tmp("h3s_z12")
shutil.rmtree(root, ignore_errors=True)
os.makedirs(root)
cfg = root + "/config.json"
json.dump(
    {"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"},
    open(cfg, "w", encoding="utf-8"),
)
srv = subprocess.Popen(
    [sys.executable, "-m", "encore", "--port", "8269", "--no-browser", "--config", cfg],
    cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z12_srv.log", "w"),
)
time.sleep(1.5)

try:
    call(S, "/api/projects", {"name": "draftup", "mode": "free"})
    # 3-clip continuous plan at 0.5 MP (960x544); generate clips 1 & 2 only on b1
    plan = {
        "version": 8,
        "mode": "free",
        "files": {},
        "subjects": {},
        "clips": [
            {"name": "intro", "frames": 107, "continue": False, "description": "Opening shot."},
            {"name": "middle", "frames": 102, "continue": True, "description": "Second shot continuing."},
            {"name": "finale", "frames": 102, "continue": True, "description": "Third shot added after drafts."},
        ],
    }
    res = call(S, P + "/plan?branch=b1", {"plan": plan}, method="PUT")
    check("3-clip plan saved", not res.get("error"), res)

    j1 = call(S, P + "/generate", {"clip": 1, "branch": "b1", "line": True, "seed": 1111})
    check("draft clip 1 queued", not j1.get("error"), j1)
    drain_one()
    j2 = call(S, P + "/generate", {"clip": 2, "branch": "b1", "line": True, "seed": 2222})
    check("draft clip 2 queued", not j2.get("error"), j2)
    drain_one()

    takes_b1 = {c["index"]: c["takes"] for c in call(S, P + "/takes")["clips"]}
    check("b1 has 2 draft takes ready", len(takes_b1.get(1) or []) == 1 and len(takes_b1.get(2) or []) == 1, takes_b1)
    t2_id = takes_b1[2][0]["id"]

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1600, "height": 1000})
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/")
            await page.evaluate("localStorage.setItem('h3studio.project','draftup')")
            await page.reload()
            await page.wait_for_timeout(1200)
            await takes_screen(page)
            await page.wait_for_timeout(1000)

            # Select clip 2 take so the selection covers clips 1 & 2
            await page.locator(f".tk-card[data-take='{t2_id}']").click()
            await page.wait_for_timeout(600)

            # Open Duplicate branch modal and choose 'upscale to a new resolution'
            await page.locator(".tk-band-head[data-branch='b1'] .tk-dup").click()
            await page.wait_for_selector(".br-new", timeout=10000)
            await page.wait_for_timeout(500)
            up_opt = page.locator(".br-opt", has_text="upscale to a new resolution")
            check("duplicate modal offers 'upscale to a new resolution'", await up_opt.count() == 1)
            await up_opt.click()
            await page.wait_for_timeout(500)
            check("draft upscale editor and lock audio checkbox shown",
                  await page.locator(".br-du-box").count() == 1 and await page.locator(".br-du-lock-audio").is_checked())
            # Verify target resolution defaulted larger than 960x544
            tgt_w = int(await page.locator(".br-du-w").input_value())
            tgt_h = int(await page.locator(".br-du-h").input_value())
            check("default target resolution is strictly larger than 960x544", tgt_w > 960 and tgt_h > 544, (tgt_w, tgt_h))

            # Create the upscaled branch b2
            await page.locator(".tk-modal button.primary", has_text="Create").click()
            await page.wait_for_timeout(1500)

            # Verify b2 draft cells in DOM
            c1 = page.locator(".tk-cell-draft[data-cell='b2:1']")
            c2 = page.locator(".tk-cell-draft[data-cell='b2:2']")
            c3 = page.locator(".tk-cell[data-cell='b2:3']")
            check("b2 shows 2 pending draft cells + 1 regular cell for clip 3",
                  await c1.count() == 1 and await c2.count() == 1 and await c3.count() == 1
                  and await page.locator(".tk-cell-draft[data-cell='b2:3']").count() == 0)
            check("clip 1 draft cell is active, clip 2 draft cell is locked until clip 1 finishes",
                  "active" in (await c1.get_attribute("class") or "")
                  and "active" not in (await c2.get_attribute("class") or ""))
            check("draft cell displays preview video and 'to regenerate' badge",
                  await c1.locator("video").count() == 1 and await c1.locator(".tk-draft-tag").count() == 1)
            check("branch header shows '2 to regenerate' pill",
                  "2" in (await page.locator(".tk-band-head[data-branch='b2'] .tk-draft-pill").inner_text()))

            # API refuses resizing a draft-upscale branch even before any high-res take exists
            bad_resize = call(S, P + "/branches/b2", {"width": 1024, "height": 576}, method="PUT")
            check("API refuses changing resolution of a draft-upscale branch", bad_resize.get("HTTP") == 400, bad_resize)

            # Branch settings shows locked size + draft upscale summary banner
            await page.locator(".tk-band-head[data-branch='b2'] .tk-brsettings").click()
            await page.wait_for_selector(".br-settings", timeout=10000)
            await page.wait_for_timeout(400)
            check("branch settings locks size and displays locked draft-upscale summary",
                  await page.locator(".br-settings .studio-du-locked").count() == 1
                  and await page.locator(".br-settings .br-size input").first.is_disabled())
            await page.locator(".tk-modal button", has_text="Close").last.click()
            await page.wait_for_timeout(300)

            # Click Clip 1 draft cell -> launch panel (upscale settings locked!)
            await c1.click()
            await page.wait_for_selector("#launchPanel", timeout=10000)
            await page.wait_for_timeout(400)
            check("launch panel shows locked draft-upscale box (no editable upscale button)",
                  await page.locator("#launchPanel .studio-du-locked").count() == 1
                  and await page.locator("#launchPanel .studio-up-line").count() == 0)
            check("launch button labeled 'Regenerate (upscale)'",
                  "Regenerate" in (await page.locator("#launchPanel .launch-foot button.primary").inner_text()))
            await launch_go(page)
            await page.wait_for_timeout(600)
            cap1 = drain_one()
            ci1 = cap1.get("clip_info") or {}
            check("clip 1 workflow ran ONLY pass-2 sampler ('75', no pass-1 '25')",
                  ci1.get("samplers") == ["75"], ci1)
            check("clip 1 workflow used LBH 3D upscaler + ManualSigmas + stock LoadLatent (video+audio) + locked audio mask",
                  ci1.get("upscalers") == ["MinimaxH3LatentUpscaler3D"]
                  and any("0.8" in s for s in (ci1.get("manual_sigmas") or []))
                  and len(ci1.get("loaded_comfy_latents") or []) == 2
                  and bool(ci1.get("silent_tail")),
                  ci1)

            await page.evaluate("H3Takes.rescan()")
            await page.wait_for_timeout(1500)
            check("clip 1 draft cell replaced by high-res take and clip 2 draft cell is now active",
                  await page.locator(".tk-cell-draft[data-cell='b2:1']").count() == 0
                  and "active" in (await page.locator(".tk-cell-draft[data-cell='b2:2']").get_attribute("class") or ""))
            check("branch header pill updated to '1 to regenerate'",
                  "1" in (await page.locator(".tk-band-head[data-branch='b2'] .tk-draft-pill").inner_text()))

            # Fork (New take) on regenerated Clip 1: still locked to draft-upscale pass 2!
            b2_t1 = [t["id"] for t in call(S, P + "/takes")["clips"][0]["takes"] if (t["record"].get("studio") or {}).get("branch") == "b2"][0]
            card1 = page.locator(f".tk-card[data-take='{b2_t1}']")
            await card1.hover()
            await card1.locator("button.tk-retake").click()
            await page.wait_for_selector("#launchPanel", timeout=10000)
            await page.wait_for_timeout(400)
            check("fork of draft-upscaled clip 1 keeps upscale parameters locked",
                  await page.locator("#launchPanel .studio-du-locked").count() == 1
                  and await page.locator("#launchPanel .studio-up-line").count() == 0)
            await launch_go(page)
            await page.wait_for_timeout(600)
            cap_fork = drain_one()
            ci_fork = cap_fork.get("clip_info") or {}
            check("fork of clip 1 also ran pass-2 only on the same draft latent via LoadLatent",
                  ci_fork.get("samplers") == ["75"] and len(ci_fork.get("loaded_comfy_latents") or []) == 2,
                  ci_fork)

            # Use ▶▶ fill (via API step-by-step) to regenerate Clip 2 (draft upscale) and Clip 3 (normal gen!)
            dry = call(S, P + "/branches/b2/fill", {"dry_run": True, "assemble": False})
            check("fill dry-run marks clip 2 as draft_upscale and clip 3 as normal",
                  len(dry.get("items") or []) == 2
                  and bool(dry["items"][0].get("draft_upscale"))
                  and not dry["items"][1].get("draft_upscale"),
                  dry)

            # Run Clip 2 (draft upscale continuing Clip 1's high-res take)
            j2_up = call(S, P + "/generate", {"clip": 2, "branch": "b2", "line": True, "seed": 4444})
            check("clip 2 draft upscale queued", not j2_up.get("error"), j2_up)
            cap2 = drain_one()
            ci2 = cap2.get("clip_info") or {}
            check("clip 2 ran pass-2 only with BOTH clip 1 high-res context latent AND clip 2 draft LoadLatent (video+audio)",
                  ci2.get("samplers") == ["75"]
                  and any(b2_t1 in f for f in (ci2.get("loaded_files") or []))
                  and len(ci2.get("loaded_comfy_latents") or []) == 2,
                  ci2)

            # Run Clip 3 (not in drafts -> normal generation at target resolution!)
            j3_norm = call(S, P + "/generate", {"clip": 3, "branch": "b2", "line": True, "seed": 5555})
            check("clip 3 normal generation queued", not j3_norm.get("error"), j3_norm)
            cap3 = drain_one()
            ci3 = cap3.get("clip_info") or {}
            check("clip 3 (new clip after drafts) ran normal single-pass generation at target size (sampler '25', no upscaler)",
                  ci3.get("samplers") == ["25"] and len(ci3.get("upscalers") or []) == 0,
                  ci3)

            await page.evaluate("H3Takes.rescan()")
            await page.wait_for_timeout(1200)
            check("no pending draft cells or header pill left on b2",
                  await page.locator(".tk-cell-draft").count() == 0
                  and await page.locator(".tk-band-head[data-branch='b2'] .tk-draft-pill").count() == 0)
            check("no page errors", len(errs) == 0, errs)
            await b.close()

    asyncio.run(main())
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except Exception:
        srv.kill()

print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
