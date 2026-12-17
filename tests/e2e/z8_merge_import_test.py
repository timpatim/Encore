"""E2E Playwright test for Plan Merge modal (thumbnails, double-click zoom, blockers, split merge, subject copies)
and importing a clip definition from a plan JSON directly into a new take launch draft."""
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
from common import CHROME, ENCORE, fixture, tmp  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

S = "http://127.0.0.1:8291"
M = "http://127.0.0.1:8771"
OK = []


def check(name, cond, info=""):
    OK.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name, "" if cond else info)


def call(base, path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"X-Encore": "1"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}


def jobs():
    return call(S, P + "/jobs")["jobs"]


def run_mock():
    for _ in range(100):
        time.sleep(0.5)
        call(M, "/test/run", {})
        js = jobs()
        if js and all(j["status"] in ("done", "error", "cancelled") for j in js):
            break


root = tmp("h3s_z8")
shutil.rmtree(root, ignore_errors=True)
os.makedirs(root)
cfg = root + "/config.json"
json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen(
    [sys.executable, "-m", "encore", "--port", "8291", "--no-browser", "--config", cfg],
    cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open(os.path.join(root, "z8_srv.log"), "w"),
)
time.sleep(1.5)
P = "/api/projects/merge_demo"

try:
    call(S, "/api/projects", {"name": "merge_demo", "mode": "music_video"})
    base_plan = json.load(open(fixture("robot_beach.plan.json"), "r", encoding="utf-8"))
    # Set clip 2 independent (cut: 17k+5) so clip 3 can keep its takes cleanly around a middle split
    base_plan["files"]["robot"]["file"] = "refs/images/v20_robot.png"
    base_plan["files"]["beach"]["file"] = "refs/images/v20_beach.png"
    base_plan["clips"][1].update({"continue": False, "frames": 175})
    base_plan["song"]["duration_seconds"] = 21.17
    call(S, P + "/import-plan?filename=v1.json&branch=b1", raw=json.dumps(base_plan).encode("utf-8"), method="POST")
    for kind, f in (("images", fixture("v20_robot.png")), ("images", fixture("v20_beach.png")), ("songs", fixture("v20_song.wav"))):
        call(S, f"{P}/resources?kind={kind}&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    call(S, P + "/essence", {"song": "refs/songs/v20_song.wav"}, "PUT")

    # Generate takes on clip 1 and clip 3 (with real mp4 video previews via mock_studio)
    g1 = call(S, P + "/generate", {"clip": 1, "branch": "b1", "line": True, "random": True})
    t1 = g1.get("take_id")
    run_mock()
    g3 = call(S, P + "/generate", {"clip": 3, "branch": "b1", "line": True, "random": True})
    t3 = g3.get("take_id")
    run_mock()
    check("generated takes on clips 1 and 3", bool(t1 and t3), (g1, g3))

    # Write candidate plan files inside tmp dir for Playwright filechoosers
    split_plan = json.loads(json.dumps(base_plan))
    mid = split_plan["clips"][1]
    mid_a = json.loads(json.dumps(mid))
    mid_a.update(name="beach_dance_a", frames=90, **{"continue": False}, summary="@robot starts spinning on the wet sand.")
    mid_b = json.loads(json.dumps(mid))
    mid_b.update(name="beach_dance_b", frames=85, **{"continue": True}, summary="@robot leaps on the beat.")
    split_plan["clips"] = [split_plan["clips"][0], mid_a, mid_b, split_plan["clips"][2]]
    split_plan["subjects"]["robot"]["description"] = "upgraded metallic silver robot"
    v2_path = os.path.join(root, "v2_split.json")
    json.dump(split_plan, open(v2_path, "w", encoding="utf-8"))

    # Bad plan (length delta != 0) to verify explicit blocker UI
    bad_plan = json.loads(json.dumps(split_plan))
    bad_plan["clips"][1]["frames"] = 73
    bad_path = os.path.join(root, "v2_bad.json")
    json.dump(bad_plan, open(bad_path, "w", encoding="utf-8"))

    # Clip import plan for Launch Draft test (clip 2 renamed + updated summary)
    alt_plan = json.loads(json.dumps(base_plan))
    alt_plan["clips"][1]["summary"] = "@robot moonwalks across @beach under neon palms."
    alt_path = os.path.join(root, "alt_clip.json")
    json.dump(alt_plan, open(alt_path, "w", encoding="utf-8"))

    async def ui():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1500, "height": 900})
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/")
            await page.evaluate("localStorage.setItem('h3studio.project','merge_demo')")
            await page.reload()
            await page.wait_for_timeout(2000)

            # 1) Open merge modal with bad_plan first -> verify explicit blocker box & disabled apply button
            async with page.expect_file_chooser() as fc_info:
                await page.click(".tk-merge")
            fc = await fc_info.value
            await fc.set_files(bad_path)
            await page.wait_for_selector(".mg-box")
            await page.wait_for_timeout(400)
            blockers_txt = await page.locator(".mg-blocker-box").inner_text()
            apply_disabled = await page.locator(".mg-foot button.primary").is_disabled()
            check("bad duration plan shows explicit blocker and disables apply",
                  ("-17" in blockers_txt or "17" in blockers_txt) and apply_disabled, blockers_txt)
            # Thumbnails render for clips with takes, and double-click opens take viewer above merge modal
            thumbs_count = await page.locator(".mg-thumb video").count()
            check("thumbnails rendered for takes in merge modal", thumbs_count >= 2, thumbs_count)
            merge_z = await page.evaluate("Number(getComputedStyle(document.querySelector('.mg-box').closest('.tk-modal')).zIndex || 1000)")
            await page.locator(".mg-thumb").first.dblclick()
            await page.wait_for_timeout(500)
            modals_z = await page.evaluate("[...document.querySelectorAll('.tk-modal')].map(m => Number(getComputedStyle(m).zIndex || 0))")
            check("double-click enlarges take above merge modal", len(modals_z) >= 2 and max(modals_z) > merge_z, (merge_z, modals_z))
            await page.keyboard.press("Escape")  # close take viewer
            await page.wait_for_timeout(200)
            await page.keyboard.press("Escape")  # close merge modal
            await page.wait_for_timeout(200)

            # 2) Open merge modal with valid split plan -> renamed @robot_2 banner + enabled apply -> apply
            async with page.expect_file_chooser() as fc2_info:
                await page.click(".tk-merge")
            fc2 = await fc2_info.value
            await fc2.set_files(v2_path)
            await page.wait_for_selector(".mg-ok-box")
            await page.wait_for_timeout(300)
            rename_txt = await page.locator(".mg-info-box").inner_text()
            check("auto-renamed subject shown in merge banner", "@robot" in rename_txt and "@robot_2" in rename_txt, rename_txt)
            await page.screenshot(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "z8_merge_modal.png"))
            await page.click(".mg-foot button.primary")
            await page.wait_for_timeout(1200)
            branches = call(S, P)["branches"]
            check("merged branch created via UI", len(branches) == 2, [br["id"] for br in branches])

            # 3) Test importing a plan into New Take draft on clip 2 of b1 (hover take card to reveal "+ next clip…")
            card = page.locator(".tk-card[data-band='b1']").first
            await card.scroll_into_view_if_needed()
            await card.hover()
            await card.locator(".tk-next").click(force=True)
            await page.wait_for_selector("#launchPanel .launch-import-btn")
            async with page.expect_file_chooser() as fc3_info:
                await page.click("#launchPanel .launch-import-btn")
            fc3 = await fc3_info.value
            await fc3.set_files(alt_path)
            await page.wait_for_timeout(500)
            all_ta = await page.evaluate("[...document.querySelectorAll('#launchPanel textarea')].map(t => t.value).join('\\n')")
            check("launch panel imports clip definition from plan JSON", "moonwalks" in all_ta, all_ta[:200])
            check("no uncaught page errors", errs == [], errs)
            await b.close()

    asyncio.run(ui())
finally:
    srv.terminate()

print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
