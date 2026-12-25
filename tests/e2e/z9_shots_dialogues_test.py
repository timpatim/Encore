"""0.66 E2E Playwright test: Shot Assistant (Visual style, internal clip mini-timeline with H3 continue context,
per-shot timestamp & slider, Framing/Camera/Tips dropdowns, previous-clip continuity hint, collapsible Anchors/Music)
and unified dialogues directly inside shots with per-shot & global speech-rate alerts."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CHROME, ENCORE, fixture, plan_screen, tmp  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

S = "http://127.0.0.1:8292"
M = "http://127.0.0.1:8771"
OK = []


def check(name, cond, info=""):
    OK.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name, "" if cond else info)


def call(path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"X-Encore": "1"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(S + path, data=data, method=method or ("POST" if data is not None else "GET"), headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"null")


root = tmp("h3s_z9")
shutil.rmtree(root, ignore_errors=True)
os.makedirs(root)
cfg = root + "/config.json"
json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "fr"}, open(cfg, "w"))
srv = subprocess.Popen(
    [sys.executable, "-m", "encore", "--port", "8292", "--no-browser", "--config", cfg],
    cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open(os.path.join(root, "z9_srv.log"), "w"),
)
time.sleep(1.5)
P = "/api/projects/rue_shots"

try:
    call("/api/projects", {"name": "rue_shots", "mode": "free"})
    raw = open(fixture("rue_test_v1.plan.json"), "rb").read()
    call(P + "/import-plan?filename=rue.json&branch=b1", raw=raw, method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")

    async def ui():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/")
            await page.evaluate("localStorage.setItem('h3studio.project','rue_shots')")
            await page.reload()
            await page.wait_for_timeout(1800)
            await plan_screen(page)
            await page.wait_for_timeout(600)

            # 1) Legacy v8 plan opens untouched; empty Anchors & Music folded; no duplicate top Lines card
            orig_c0 = json.loads(raw)["clips"][0]
            cur_c0 = await page.evaluate("H3Editor.state.plan.clips[0]")
            check("existing v8 clip untouched on view", cur_c0["description"] == orig_c0["description"] and cur_c0["dialogue"] == orig_c0["dialogue"])
            anchors_open = await page.evaluate("document.querySelector('.sx-anchors').open")
            music_open = await page.evaluate("document.querySelector('.sx-music-fold').open")
            dup_dlg = await page.locator("#editor .dlg").count()
            check("empty anchors & free music collapsed, duplicate Lines card gone",
                  (not anchors_open) and (not music_open) and dup_dlg == 0, (anchors_open, music_open, dup_dlg))

            # 2) Unified inline lines parsed from clip 1 description
            line_blocks = await page.locator(".sx-line-block").count()
            tone0 = await page.locator(".sx-line-tone").first.input_value()
            txt0 = await page.locator(".sx-line-text").first.input_value()
            check("clip 1 dialogues parsed inline inside Shot 1",
                  line_blocks == 2 and tone0 == "excited and breathless" and "étoile" in txt0, (line_blocks, tone0, txt0))

            # 3) Switch to clip 2 (continue: true): check H3 context pill & previous-clip continuity banner
            await page.locator(".clipitem").nth(1).click()
            await page.wait_for_timeout(600)
            ctx_pill = await page.locator(".sx-ctx-pill").inner_text()
            cont_banner = await page.locator(".sx-cont-banner").inner_text()
            check("continue clip shows H3 context pill and previous-clip continuity hint",
                  "+1,63" in ctx_pill and "sortie_ecole" in cont_banner, (ctx_pill, cont_banner))

            # 4) Add Shot 2 via assistant -> check mini-timeline segments, no stray "null", hover highlight, H3 shifted time
            await page.click(".sx-add-shot")
            await page.wait_for_timeout(400)
            segs = await page.locator(".sx-minitl-seg").count()
            minitl_txt = await page.locator(".sx-minitl").inner_text()
            shot2_info = await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-shot-timeinfo").inner_text()
            check("adding Shot 2 updates mini-timeline without stray null and displays shifted H3 time",
                  segs == 2 and "null" not in minitl_txt and "H3 00:" in shot2_info, (segs, minitl_txt, shot2_info))
            # Hover on P2 segment lights Shot 2, leaving turns it off
            await page.locator(".sx-minitl-seg").nth(1).hover()
            on_hover = await page.evaluate("document.querySelector('.sx-shot-card[data-shot-idx=\"1\"]').classList.contains('sx-shot-hover')")
            await page.mouse.move(5, 5)
            after_leave = await page.evaluate("document.querySelector('.sx-shot-card[data-shot-idx=\"1\"]').classList.contains('sx-shot-hover')")
            check("mini-timeline highlights shot on hover and turns off on mouse leave",
                  on_hover and not after_leave, (on_hover, after_leave))

            # Insert a framing via dropdown into Shot 2
            await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-tool-framing").select_option(index=2)
            await page.wait_for_timeout(200)
            shot2_text = await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-shot-ta").input_value()
            check("framing dropdown inserts clean H3 phrasing into Shot 2", "Close-up on" in shot2_text, shot2_text)

            # 5) Add a fast line inside Shot 2 -> triggers per-shot speech-rate warning & syncs clip.dialogue
            await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-add-line").click()
            await page.wait_for_timeout(300)
            fast_line = "Un deux trois quatre cinq six sept huit neuf dix onze douze treize quatorze quinze !"
            await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-line-tone").fill("whispers softly")
            await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-line-text").fill(fast_line)
            await page.wait_for_timeout(500)
            rate_warn = await page.locator(".sx-speech-warn").inner_text()
            c2_dlg = await page.evaluate("H3Editor.state.plan.clips[1].dialogue")
            check("per-shot speech-rate warning fires and clip.dialogue stays synced",
                  "Plan 2" in rate_warn and any(d["text"] == fast_line for d in c2_dlg), (rate_warn, c2_dlg))

            await page.screenshot(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "z9_shots_assistant.png"))

            # 6) Verify composed H3 prompt contains shifted [Shot 2] timestamp and formatted <d>[French] ...</d>
            await page.wait_for_timeout(800)
            await page.click(".sx-tab-h3")
            await page.wait_for_timeout(700)
            h3 = await page.input_value("textarea.sx-h3")
            check("H3 prompt formats [Shot 2], shifted timestamp and <d> line automatically",
                  "[Shot 2] At 00:" in h3 and "whispers softly: <d>[French] " + fast_line + "</d>" in h3, h3[-400:])

            # 7) Overflow timestamp -> shows warning & 1-click Fit inside clip length fixes it
            await page.click(".sx-tabs button:first-child")
            await page.wait_for_timeout(400)
            at_in = page.locator(".sx-shot-card[data-shot-idx='1'] .sx-shot-at")
            await at_in.fill("12.0")
            await at_in.dispatch_event("change")
            await page.wait_for_timeout(400)
            warn_visible = await page.locator(".sx-minitl-warn").is_visible()
            await page.click(".sx-minitl-warn button")
            await page.wait_for_timeout(400)
            new_at = float(await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-shot-at").input_value())
            check("overflow warning shown and 1-click fit brings Shot 2 inside clip duration",
                  warn_visible and 0 < new_at < 7.08, (warn_visible, new_at))

            # 8) Drag mini-timeline shot seam handle -> updates Shot 2 timestamp & description live
            handle = page.locator(".sx-minitl-handle[data-shot-handle='1']")
            box = await handle.bounding_box()
            before_drag = float(await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-shot-at").input_value())
            await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            await page.mouse.down()
            await page.mouse.move(box["x"] - 80, box["y"] + box["height"] / 2, steps=5)
            await page.mouse.up()
            await page.wait_for_timeout(400)
            after_drag = float(await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-shot-at").input_value())
            check("dragging mini-timeline shot handle updates Shot 2 timestamp",
                  0 < after_drag < before_drag, (before_drag, after_drag))

            # 9) Drag global timeline clip handle -> resizes clip 2 along legal 17-frame grid
            c2_before = await page.evaluate("H3Editor.state.plan.clips[1].frames")
            tl_h = page.locator(".tl-handle[data-clip-handle='2']")
            tbox = await tl_h.bounding_box()
            await page.mouse.move(tbox["x"] + tbox["width"] / 2, tbox["y"] + tbox["height"] / 2)
            await page.mouse.down()
            await page.mouse.move(tbox["x"] + 55, tbox["y"] + tbox["height"] / 2, steps=5)
            await page.mouse.up()
            await page.wait_for_timeout(400)
            c2_after = await page.evaluate("H3Editor.state.plan.clips[1].frames")
            check("dragging global timeline handle resizes clip 2 by 17-frame step",
                  c2_after > c2_before and c2_after % 17 == 0, (c2_before, c2_after))

            # 10) Export plan button downloads valid v8 .plan.json with our edits
            async with page.expect_download() as dl_info:
                await page.click("#studioExportBtn")
            dl = await dl_info.value
            exp_path = os.path.join(root, dl.suggested_filename)
            await dl.save_as(exp_path)
            exported = json.load(open(exp_path, "r", encoding="utf-8"))
            check("export plan button downloads valid .plan.json with current edits",
                  dl.suggested_filename.endswith(".plan.json") and exported.get("version") == 8
                  and exported["clips"][1]["frames"] == c2_after and "[Shot 2]" in exported["clips"][1]["description"],
                  (dl.suggested_filename, exported.get("version"), exported["clips"][1].get("frames")))

            # 11) 0.72: New subject kind "scene" (defaults to partial / partially_preserved) & subjectless dialogue line
            await page.click(".sx-newsubject")
            await page.wait_for_selector(".sx-subject-form", timeout=5000)
            await page.fill(".sx-sname", "salon_ref")
            await page.select_option(".sx-skind", "scene")
            await page.fill(".sx-sdesc", "Warm tavern interior with everyone gathered")
            await page.click(".tk-modal .sx-save")
            await page.wait_for_timeout(400)
            # Mention @salon_ref in clip 2 style and add a subjectless dialogue line in Shot 2
            await page.fill("textarea.sx-style", "Inspired by @salon_ref.")
            await page.locator(".sx-shot-card[data-shot-idx='1'] .sx-add-line").click()
            await page.wait_for_timeout(200)
            s2_line = page.locator(".sx-shot-card[data-shot-idx='1'] .sx-line-block").last
            await s2_line.locator(".sx-line-speaker").select_option("")
            await s2_line.locator(".sx-line-tone").fill("voice-over")
            await s2_line.locator(".sx-line-text").fill("Et la soirée commence")
            await page.wait_for_timeout(800)
            # Check subject keep defaults to "partial" for kind="scene"
            scene_keep = await page.locator('.sx-use[data-subject="salon_ref"] .sx-keep').input_value()
            # Switch to H3 prompt tab and read the composed H3 prompt from server
            await page.click(".sx-tab-h3")
            await page.wait_for_timeout(700)
            h3_prompt = await page.input_value("textarea.sx-h3")
            c2_dlg = await page.evaluate("H3Editor.state.plan.clips[1].dialogue")
            check("0.72: scene subject kind defaults to partially_preserved & subjectless dialogue line composes cleanly without errors",
                  scene_keep == "partial"
                  and "scene reference (setting, characters, lighting and atmosphere)" in h3_prompt
                  and "partially_preserved" in h3_prompt
                  and "voice-over: <d>[French] Et la soirée commence</d>" in h3_prompt
                  and any(d.get("speaker") == "" and d.get("text") == "Et la soirée commence" for d in (c2_dlg or [])),
                  (scene_keep, c2_dlg, h3_prompt))

            check("no uncaught page errors", errs == [], errs)
            await b.close()

    asyncio.run(ui())
finally:
    srv.terminate()

print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
