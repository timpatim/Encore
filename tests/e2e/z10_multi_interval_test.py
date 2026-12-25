"""0.67: Multi-interval video editing & DaVinci-style continuous source filmstrip assistant — E2E test:
- /resources/filmstrip endpoint returns cached JPEG filmstrip sprite
- Filmstrip renders in Plan tab with colored interval overlays
- Dragging empty area shows live clip-count badge and creates new interval chronologically
- Dragging right handle resizes interval with live clip-count tooltip and recalculates clips
- Dragging interval body moves it without losing clip prompts
- Splitting an interval into two (✂) and merging consecutive intervals (🔗)
- Deleting an interval (✕)
- Per-clip card: toggle pure generation (edit=False), jump (auto continue=False), and manually re-enable continue=True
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
from common import CHROME, ENCORE, plan_screen, tmp  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

S = "http://127.0.0.1:8267"
M = "http://127.0.0.1:8767"
OK = []


def check(name, cond, info=""):
    OK.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name, "" if cond else info)


def call(base, path, body=None, method=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(
        base + path, data=data, method=method or ("POST" if data is not None else "GET"),
        headers={"Content-Type": ctype, "X-Encore": "1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}


# Build a 36 s synthetic video with 3 clearly distinct color scenes (red 12s, blue 12s, green 12s)
SRC = tmp("z10_source_30s.mp4")
subprocess.run([
    "ffmpeg", "-v", "error", "-y",
    "-f", "lavfi", "-i", "color=c=red:s=320x180:r=24:d=12",
    "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=24:d=12",
    "-f", "lavfi", "-i", "color=c=green:s=320x180:r=24:d=12",
    "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]",
    "-c:v", "libx264", "-preset", "ultrafast", SRC,
], check=True)

root = tmp("h3s_z10")
shutil.rmtree(root, ignore_errors=True)
os.makedirs(root)
cfg = os.path.join(root, "config.json")
json.dump({"projects_root": os.path.join(root, "projets"), "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8267", "--no-browser", "--config", cfg],
                       cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open(tmp("z10_srv.log"), "w"))
for _ in range(40):
    try:
        if call(S, "/api/ping").get("app") == "encore":
            break
    except Exception:
        pass
    time.sleep(0.25)

P = "/api/projects/multi_iv"


async def run():
    try:
        call(S, "/api/projects", {"name": "multi_iv", "mode": "free"})
        with open(SRC, "rb") as fh:
            call(S, f"{P}/resources?kind=videos&filename=source.mp4", raw=fh.read(), method="POST", ctype="video/mp4")
        vpath = "refs/videos/source.mp4"
        call(S, f"{P}/start-video", {"file": vpath}, "PUT")

        # 1. Test /resources/filmstrip endpoint directly (2D sprite sheet with true aspect ratio & exact step metadata)
        fs = call(S, f"{P}/resources/filmstrip?path={urllib.request.quote(vpath)}&count=30")
        check("filmstrip endpoint generates crisp 2D sprite sheet with exact step metadata",
              bool(fs.get("path")) and fs.get("duration", 0) > 35 and fs.get("cols") == 10 and fs.get("rows") == 3
              and (fs.get("thumb_w") or 0) > (fs.get("thumb_h") or 0) and fs.get("thumb_h") == 112
              and abs((fs.get("step") or 0) - fs["duration"] / 30) < 0.01, fs)
        # 1a. Test ranged zoomed filmstrip (?start=&end=)
        fs_rng = call(S, f"{P}/resources/filmstrip?path={urllib.request.quote(vpath)}&count=20&start=12&end=24")
        check("ranged zoomed filmstrip covers [12..24] at exact 0.6s step",
              bool(fs_rng.get("path")) and abs(fs_rng.get("start", -1) - 12.0) < 0.01
              and abs(fs_rng.get("end", -1) - 24.0) < 0.01 and abs((fs_rng.get("step") or 0) - 0.6) < 0.01, fs_rng)

        # Set up an initial edit_video plan with 1 clip at 0..5.17s (124 frames)
        plan = call(S, P)["plan"]
        plan["files"]["source"] = {"kind": "video"}
        plan["edit_video"] = {"ref": "source", "start": 0, "end": 10}
        plan["clips"] = [{
            "name": "edit_01",
            "frames": 124,
            "continue": False,
            "summary": "Custom summary kept on move",
            "description": "[Shot 1] Everything the edit does not change stays as in <Video 1>.",
            "soundscape": "The sound of <Video 1>, unchanged.",
            "edit_start": 0.0,
        }]
        res_put = call(S, f"{P}/plan", plan, "PUT")
        check("initial multi-interval plan saved", not res_put.get("HTTP"), res_put)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=CHROME)
            page = await browser.new_page(viewport={"width": 1360, "height": 900})
            await page.goto(S + "/")
            await page.evaluate("localStorage.setItem('h3studio.project','multi_iv')")
            await page.reload()
            await page.wait_for_timeout(1200)
            await plan_screen(page)
            await page.wait_for_selector("#sourceFilmstrip .fs-track.has-strip", timeout=15000)

            check("filmstrip renders taller 104px canvas strip with 1 colored interval",
                  await page.locator("#sourceFilmstrip .fs-iv").count() == 1
                  and (await page.locator("#sourceFilmstrip .fs-track").bounding_box())["height"] >= 100
                  and await page.locator("#sourceFilmstrip canvas.fs-canvas").count() == 1)

            # 1b. Shift + mouse wheel zoom + fit-to-intervals zoom button
            w_before = (await page.locator("#sourceFilmstrip .fs-track").bounding_box())["width"]
            w_wrap = await page.locator("#sourceFilmstrip .fs-wrap").bounding_box()
            await page.mouse.move(w_wrap["x"] + w_wrap["width"] * 0.2, w_wrap["y"] + w_wrap["height"] * 0.5)
            await page.keyboard.down("Shift")
            await page.mouse.wheel(0, -120)
            await page.keyboard.up("Shift")
            await page.wait_for_timeout(200)
            w_zoomed = (await page.locator("#sourceFilmstrip .fs-track").bounding_box())["width"]
            check("Shift + wheel zooms filmstrip in", w_zoomed > w_before * 1.15, (w_before, w_zoomed))

            await page.locator('#sourceFilmstrip button[data-fs-fit-iv]').click()
            await page.wait_for_timeout(200)
            w_fit_iv = (await page.locator("#sourceFilmstrip .fs-track").bounding_box())["width"]
            check("Fit-to-intervals zooms tightly on the 5s interval of the 30s video", w_fit_iv > w_before * 3.0, (w_before, w_fit_iv))

            # Reset to 100% for the remaining drag tests
            await page.locator("#sourceFilmstrip .fs-zoom button").nth(1).click()
            await page.wait_for_timeout(200)

            # 2. Drag on empty right-hand area (~15s -> ~27s, ~12s -> 2 clips at max 10.1s) and verify live clip-count badge!
            track = page.locator("#sourceFilmstrip .fs-track")
            box = await track.bounding_box()
            x_start = box["x"] + box["width"] * 0.50   # ~15s
            x_end = box["x"] + box["width"] * 0.90     # ~27s (12s -> 2 clips)
            y_mid = box["y"] + box["height"] / 2

            await page.mouse.move(x_start, y_mid)
            await page.mouse.down()
            await page.mouse.move(x_end, y_mid, steps=10)
            live_badge = await page.locator("#sourceFilmstrip .fs-rub-count").text_content()
            live_tip = await page.locator("#sourceFilmstrip .fs-tip").text_content()
            check("live clip-count indicator shown DURING drag", "clip" in (live_badge or "") and "2" in (live_badge or ""), (live_badge, live_tip))
            await page.mouse.up()
            await page.wait_for_timeout(300)

            iv_count = await page.locator("#sourceFilmstrip .fs-iv").count()
            clip_count = await page.evaluate("H3Editor.state.plan.clips.length")
            check("drag-create created second interval with 2 clips", iv_count == 2 and clip_count == 3, (iv_count, clip_count))

            # 3. Move interval 1 right by ~3s (to ~3s..8.17s) and verify its custom summary is preserved!
            iv0 = page.locator('#sourceFilmstrip .fs-iv[data-iv="0"]')
            b0 = await iv0.bounding_box()
            await page.mouse.move(b0["x"] + b0["width"] * 0.5, b0["y"] + b0["height"] * 0.5)
            await page.mouse.down()
            await page.mouse.move(b0["x"] + b0["width"] * 0.5 + box["width"] * 0.10, b0["y"] + b0["height"] * 0.5, steps=8)
            await page.mouse.up()
            await page.wait_for_timeout(200)
            c0_after = await page.evaluate("H3Editor.state.plan.clips[0]")
            check("drag-move shifted edit_start and preserved summary",
                  (c0_after.get("edit_start") or 0) > 1.5 and c0_after.get("summary") == "Custom summary kept on move", c0_after)

            # 4. Resize interval 1 right handle slightly (+2s) and verify frames increased
            r_handle = page.locator('#sourceFilmstrip .fs-handle[data-iv-handle="r-0"]')
            hb = await r_handle.bounding_box()
            before_f = await page.evaluate("H3Editor.state.plan.clips[0].frames")
            await page.mouse.move(hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2)
            await page.mouse.down()
            await page.mouse.move(hb["x"] + box["width"] * 0.08, hb["y"] + hb["height"] / 2, steps=8)
            resize_tip = await page.locator("#sourceFilmstrip .fs-tip").text_content()
            check("resize shows live clip-count tooltip", "clip" in (resize_tip or ""), resize_tip)
            await page.mouse.up()
            await page.wait_for_timeout(200)
            after_f = await page.evaluate("H3Editor.state.plan.clips[0].frames")
            check("drag-resize extended clip frames", after_f > before_f, (before_f, after_f))

            # 5. Split interval 2 (which has 2 clips) into two intervals using its internal ✂ seam button!
            iv1 = page.locator('#sourceFilmstrip .fs-iv[data-iv="1"]')
            await iv1.hover()
            await iv1.locator(".fs-cut-seam").first.click()
            await page.wait_for_timeout(200)
            check("split produced 3 intervals", await page.locator("#sourceFilmstrip .fs-iv").count() == 3)

            # 6. Merge the two newly split intervals back with the 🔗 button between them!
            merge_btn = page.locator('#sourceFilmstrip .fs-merge-btn[data-merge="1-2"]')
            await merge_btn.click()
            await page.wait_for_timeout(200)
            check("merge combined intervals back into 2", await page.locator("#sourceFilmstrip .fs-iv").count() == 2)

            # 7. Per-clip card: select clip 2 (start of interval 2), manually re-enable continue=True on a jump!
            await page.locator('#list .clipitem[data-clip="2"]').click()
            await page.wait_for_timeout(150)
            cont_cb = page.locator(".fields input[type='checkbox']")
            check("jump clip auto-set continue=false", not await cont_cb.is_checked())
            await cont_cb.check()
            await page.wait_for_timeout(200)
            check("user can manually re-enable continue=true on a jump with info note",
                  await cont_cb.is_checked() and await page.locator("#editVideoCard .ev-jump-cont-note").count() == 1)

            # 8. Switch clip 2 to Pure Generation (edit=False) via per-clip card
            await page.locator("#editVideoCard .ev-pill").nth(1).click()
            await page.wait_for_timeout(200)
            c2_state = await page.evaluate("({edit: H3Editor.state.plan.clips[1].edit, slice: H3.editSlice(H3Editor.state.plan, 2)})")
            check("pure generation toggle sets edit=false and slice=null", c2_state["edit"] is False and c2_state["slice"] is None, c2_state)

            # 9. Delete an interval via ✕ button on the filmstrip
            before_ivs = await page.locator("#sourceFilmstrip .fs-iv").count()
            last_iv = page.locator("#sourceFilmstrip .fs-iv").last
            await last_iv.hover()
            await last_iv.locator(".fs-act-btn.danger").click()
            await page.wait_for_timeout(250)
            after_ivs = await page.locator("#sourceFilmstrip .fs-iv").count()
            check("delete button removes interval from filmstrip", after_ivs == before_ivs - 1, (before_ivs, after_ivs))

            # 10. Auto scene mode (✨ Auto…): detects 3 distinct color scenes, defaults to target final duration (~5s clips) and supports all 3 modes!
            await page.locator('#sourceFilmstrip button[data-fs-auto="1"]').click()
            await page.wait_for_selector(".fs-auto-row", timeout=15000)
            auto_rows = await page.locator(".fs-auto-row").count()
            check("Auto modal detected all 3 scenes on the 36s video", auto_rows == 3, auto_rows)
            # 0.69.4: Default mode is "total" (target final duration) with ~5.2s (124f) default clip length
            default_mode = await page.evaluate("document.querySelector('input[name=\"fs_size\"]:checked')?.value")
            default_clip_len = await page.locator('.fs-auto-modal select[data-fs-total-len="1"]').input_value()
            vis_sub_sec2 = await page.evaluate("""() => {
                const sec2 = document.querySelectorAll('.fs-auto-modal .fs-auto-sec')[1];
                return [...sec2.querySelectorAll('.fs-auto-sub')].filter(el => getComputedStyle(el).display !== 'none').length;
            }""")
            check("0.69.4/0.69.5: Auto modal defaults to target final duration mode with ~5.2s (124f) clips and hides inactive mode rows",
                  default_mode == "total" and default_clip_len == "124" and vis_sub_sec2 == 2, (default_mode, default_clip_len, vis_sub_sec2))
            # Setting target final duration to 10s on 3 scenes picks 2 evenly spaced scenes (~2 clips of ~5.2s = ~10.3s)
            total_in = page.locator('.fs-auto-modal input[data-fs-total-sec="1"]')
            await total_in.fill("10")
            await total_in.dispatch_event("change")
            await page.wait_for_timeout(150)
            sum_10 = await page.locator(".fs-auto-summary").text_content()
            check("0.69.4: 10s target picks 2 clips across 2 spaced scenes", "2" in (sum_10 or "") and "10." in (sum_10 or ""), sum_10)
            # Setting target final duration to 30s on 3 scenes (12s each) allocates 6 clips (2 per scene, ~30.4s)
            await total_in.fill("30")
            await total_in.dispatch_event("change")
            await page.wait_for_timeout(150)
            sum_30 = await page.locator(".fs-auto-summary").text_content()
            check("0.69.4: 30s target allocates 6 clips across all 3 scenes (~30.4s)", "3" in (sum_30 or "") and "6" in (sum_30 or "") and "30." in (sum_30 or ""), sum_30)
            # Switch to duration mode and verify preview updates, then switch back to target total duration mode (30s) and apply
            await page.locator('input[name="fs_size"][value="duration"]').check()
            await page.wait_for_timeout(150)
            dur_summary = await page.locator(".fs-auto-summary").text_content()
            check("Auto modal duration mode updates live summary", "3" in (dur_summary or "") and "clip" in (dur_summary or ""), dur_summary)
            await page.locator('input[name="fs_size"][value="total"]').check()
            await page.wait_for_timeout(100)
            await page.locator(".fs-auto-apply").click()
            await page.wait_for_timeout(300)
            # If confirmation dialog popped up (because clip 0 had custom summary), confirm it
            if await page.locator(".h3-dlg").count():
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(300)
            final_ivs = await page.locator("#sourceFilmstrip .fs-iv").count()
            final_clips = await page.evaluate("H3Editor.state.plan.clips.map(c => c.name)")
            final_frames = await page.evaluate("H3Editor.state.plan.clips.map(c => c.frames)")
            check("Auto mode replaced intervals with 3 centered scene intervals, 6 clips (~5s each, ~30.4s total), unique names",
                  final_ivs == 3 and len(final_clips) == 6 and len(final_clips) == len(set(final_clips))
                  and all(100 <= f <= 130 for f in final_frames), (final_ivs, final_clips, final_frames))

            # 11. Clicking a clip in the list automatically scrolls & centers the zoomed filmstrip onto that clip!
            await page.evaluate("H3Filmstrip.UI.zoom = 6; H3Filmstrip.UI.scrollLeft = 0;")
            await page.locator('#list .clipitem[data-clip="1"]').click()
            await page.wait_for_timeout(150)
            sl_first = await page.evaluate("document.querySelector('#sourceFilmstrip .fs-wrap').scrollLeft")
            last_n = len(final_clips)
            await page.locator(f'#list .clipitem[data-clip="{last_n}"]').click()
            await page.wait_for_timeout(200)
            sl_last = await page.evaluate("document.querySelector('#sourceFilmstrip .fs-wrap').scrollLeft")
            check("selecting last clip auto-scrolls zoomed filmstrip to its position", sl_last > sl_first + 200, (sl_first, sl_last))

            # 12. Return to Takes view: every multi-interval clip cell (even well past legacy edit_video.end=10s) shows its source preview thumbnail!
            await page.locator("#studioBackBtn").click()
            await page.wait_for_selector(".tk-card.has-src video.tk-src-thumb", timeout=15000)
            await page.wait_for_selector('.tk-card.has-src video.tk-src-thumb[data-state="ready"]', timeout=15000)
            diag = await page.evaluate("""() => ({
                cards: document.querySelectorAll('.tk-card').length,
                srcThumbs: document.querySelectorAll('.tk-card.has-src video.tk-src-thumb').length,
                readyThumbs: document.querySelectorAll('.tk-card.has-src video.tk-src-thumb[data-state="ready"]').length,
                lineHasEditStart: Object.values(H3Studio.state.lines || {}).some(l => l.some(c => typeof c.edit_start === 'number')),
            })""")
            check("Takes view shows source preview thumbnails for ALL multi-interval clips (including past legacy end)",
                  diag["srcThumbs"] == len(final_clips) and diag["readyThumbs"] >= 1 and diag["lineHasEditStart"], (diag, len(final_clips)))

            # 13. 0.69: Drag on the filmstrip BEFORE an already-generated clip -> inserts in-place and shifts the take!
            # Reset plan to 1 single clip at 20s..25.17s and plant a generated take in takes/clip_001/
            late_plan = call(S, P)["plan"]
            late_plan["clips"] = [{
                "name": "late_01", "frames": 124, "continue": False, "summary": "",
                "description": "[Shot 1] Everything the edit does not change stays as in <Video 1>.",
                "soundscape": "The sound of <Video 1>, unchanged.", "edit_start": 20.0,
            }]
            call(S, f"{P}/plan", {"branch": "b1", "plan": late_plan}, "PUT")
            d1 = os.path.join(root, "projets", "multi_iv", "takes", "clip_001")
            os.makedirs(d1, exist_ok=True)
            tid_late = "s777_deadbeef"
            open(os.path.join(d1, f"{tid_late}.safetensors"), "wb").write(b"fake")
            shutil.copy2(SRC, os.path.join(d1, f"{tid_late}.mp4"))
            json.dump({"clip": 1, "seed": 777, "frames": 124, "width": 320, "height": 180, "saved_at": 2000,
                       "studio": {"branch": "b1", "line": True, "raw_start": 0, "portion": {"clip": late_plan["clips"][0]}}},
                      open(os.path.join(d1, f"{tid_late}.json"), "w"))

            await page.reload()
            await page.wait_for_timeout(1200)
            await plan_screen(page)
            await page.wait_for_selector("#sourceFilmstrip .fs-iv.locked", timeout=15000)
            # Reset zoom to 100% and drag on empty space BEFORE the locked clip (at ~2s -> ~9s of the 36s video)
            await page.locator("#sourceFilmstrip .fs-zoom button").nth(1).click()
            await page.wait_for_timeout(200)
            tbox = await page.locator("#sourceFilmstrip .fs-track").bounding_box()
            await page.mouse.move(tbox["x"] + tbox["width"] * 0.06, tbox["y"] + tbox["height"] / 2)
            await page.mouse.down()
            await page.mouse.move(tbox["x"] + tbox["width"] * 0.25, tbox["y"] + tbox["height"] / 2, steps=10)
            await page.mouse.up()
            await page.wait_for_timeout(1000)
            ins_clips = await page.evaluate("H3Editor.state.plan.clips.map(c => [c.name, c.edit_start])")
            shifted_exists = os.path.isfile(os.path.join(root, "projets", "multi_iv", "takes", "clip_002", f"{tid_late}.json"))
            old_gone = not os.path.exists(os.path.join(d1, f"{tid_late}.json"))
            first_unlocked = await page.evaluate("!document.querySelector('#list .clipitem[data-clip=\"1\"]').classList.contains('locked')")
            check("0.69: dragging before a generated clip inserts in-place, shifts take clip_001->clip_002, and keeps new clip editable",
                  len(ins_clips) == 2 and ins_clips[1][0] == "late_01" and shifted_exists and old_gone and first_unlocked,
                  (ins_clips, shifted_exists, old_gone, first_unlocked))

            # 14. 0.69.1: Delete the newly inserted clip before the locked clip with ✕, then re-create a shorter one!
            iv_new = page.locator('#sourceFilmstrip .fs-iv[data-iv="0"]')
            await iv_new.hover()
            await iv_new.locator(".fs-act-btn.danger").click()
            await page.wait_for_timeout(1000)
            back_clips = await page.evaluate("H3Editor.state.plan.clips.map(c => c.name)")
            shifted_back = os.path.isfile(os.path.join(d1, f"{tid_late}.json"))
            check("0.69.1: deleting pre-take clip with ✕ shifts take cleanly back clip_002->clip_001",
                  back_clips == ["late_01"] and shifted_back, (back_clips, shifted_back))

            # Re-create a shorter interval at ~4s -> ~8s before the locked clip
            tbox2 = await page.locator("#sourceFilmstrip .fs-track").bounding_box()
            await page.mouse.move(tbox2["x"] + tbox2["width"] * 0.11, tbox2["y"] + tbox2["height"] / 2)
            await page.mouse.down()
            await page.mouse.move(tbox2["x"] + tbox2["width"] * 0.22, tbox2["y"] + tbox2["height"] / 2, steps=8)
            await page.mouse.up()
            await page.wait_for_timeout(1000)
            re_clips = await page.evaluate("H3Editor.state.plan.clips.map(c => c.name)")
            re_shifted = os.path.isfile(os.path.join(root, "projets", "multi_iv", "takes", "clip_002", f"{tid_late}.json"))
            check("0.69.1: re-creating shorter interval after ✕ delete works cleanly with take back at clip_002",
                  len(re_clips) == 2 and re_clips[1] == "late_01" and re_shifted, (re_clips, re_shifted))

            # 15. 0.69.2: Open the shifted take (at edit_start=20.0s -> frame 480) in Takes viewer -> Curtain / Side-by-side compare requests start=480 (NOT raw_start)!
            cmp_urls = []
            page.on("request", lambda req: cmp_urls.append(req.url) if "/resources/compare?" in req.url else None)
            await page.locator("#studioBackBtn").click()
            await page.wait_for_selector(f'.tk-card[data-take="{tid_late}"]', timeout=15000)
            await page.locator(f'.tk-card[data-take="{tid_late}"]').dblclick()
            await page.wait_for_selector(".tk-cmp-modes button[data-mode='side']", timeout=15000)
            await page.click(".tk-cmp-modes button[data-mode='side']")
            await page.wait_for_selector(".tk-cmp-orig[data-state='ready']", timeout=15000)
            orig_src = await page.evaluate("document.querySelector('.tk-cmp-orig')?.getAttribute('src') || ''")
            await page.click(".tk-cmp-modes button[data-mode='curtain']")
            curtain_vis = await page.locator(".tk-cmp-bar").is_visible()
            check("0.69.2: Curtain / Side-by-Side compare requests exact source start=480 (20.0s), end=604",
                  any("start=480&end=604" in u for u in cmp_urls) and "_480_604_" in orig_src and curtain_vis,
                  (cmp_urls, orig_src, curtain_vis))

            await browser.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()


asyncio.run(run())
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
