"""0.57: the queue keeps what ended (done, error, cancelled; newest first; in memory: empty after a restart or on
demand), with thumbnails (a take: its planned part) and the sampling preview of a running clip; a double-click
enlarges (a take of the project open: its viewer; a video: the video window). The mobile page: a second server on the
local network, read only (the page, the queue, the preview, the videos of finished generations; nothing else, no
change), started and stopped by the setting."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8262"; M = "http://127.0.0.1:8771"; MOB = "http://127.0.0.1:8273"
OK = []
def check(name, cond, info=""):
    OK.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
def call(base, path, body=None, method=None, raw=None, headers=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers=dict({"Content-Type": "application/json", "X-Encore": "1"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=60) as r: return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try: return {"HTTP": e.code, **json.loads(e.read() or b"{}")}
        except ValueError: return {"HTTP": e.code}
def status(url, method="GET", headers=None):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=b"{}" if method != "GET" else None)
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (urllib.error.URLError, ConnectionError):
        return None, b""
def run():
    for _ in range(80):
        time.sleep(0.6); call(M, "/test/run", {})
        jobs = call(S, P + "/jobs")["jobs"]
        if jobs and all(j["status"] in ("done", "error", "cancelled") for j in jobs): break

root = tmp("h3s_w1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"
json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en",
           "mobile_page": True, "mobile_port": 8273}, open(cfg, "w"))
def start():
    p = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8262", "--no-browser", "--config", cfg], cwd=ENCORE,
                         stdout=subprocess.DEVNULL, stderr=open("w1_srv.log", "a"))
    time.sleep(1.5)
    return p
srv = start()
P = "/api/projects/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    r1 = call(S, P + "/generate", {"clip": 1, "branch": "b1", "random": True, "line": True}); run()
    call(S, "/api/queue/pause", {})
    r2 = call(S, P + "/generate", {"clip": 2, "branch": "b1", "random": True, "line": True})
    time.sleep(0.5)
    call(S, "/api/queue/cancel", {"ids": [r2["job"]["id"] if "job" in r2 else r2.get("id")]})
    call(S, "/api/queue/resume", {})
    call(S, P + "/assemble", {"clip": 1, "take": r1["take_id"], "branch": "b1"}); run()
    time.sleep(1.5)
    q = call(S, "/api/queue")
    fin = q.get("finished") or []
    check("the queue keeps what ended, newest first: assembly, cancelled clip 2, clip 1",
          [(f["kind"], f["status"], f.get("clip") if f["kind"] == "clip" else None) for f in fin] == [("assemble", "done", None), ("clip", "cancelled", 2), ("clip", "done", 1)],
          [(f["kind"], f["status"], f.get("clip")) for f in fin])
    c1 = fin[-1] if fin else {}
    check("…a finished take: its file, its record (planned frames), its time", c1.get("file") == f"takes/clip_001/{r1['take_id']}.mp4"
          and (c1.get("record") or {}).get("frames") == 209 and c1.get("took") is not None and c1.get("branch_name"), c1)
    check("…an assembly: its video", (fin[0].get("file") or "").startswith("exports/") if fin else False, fin[:1])
    check("…a cancelled one: no file", fin[1].get("file") is None if len(fin) > 1 else False)
    # the mobile page
    st, body = status(MOB + "/")
    check("mobile page: served on its own port", st == 200 and b"window.T" in body and b"Encore" in body, st)
    mq = call(MOB, "/api/queue")
    check("…the queue (finished included)", len(mq.get("finished") or []) == 3 and "running" in mq and "waiting" in mq, mq)
    st, _ = status(MOB + "/files/rue/" + c1.get("file", "x"), headers={"Range": "bytes=0-99"})
    check("…a take's video (ranges: phones need them)", st == 206, st)
    st, _ = status(MOB + "/files/rue/plan.json")
    check("…nothing else of a project", st == 404, st)
    st, _ = status(MOB + "/api/projects")
    check("…not Encore's API", st == 404, st)
    st, _ = status(MOB + "/api/queue/pause", "POST", {"X-Encore": "1", "Content-Type": "application/json"})
    check("…no change: POST refused", st in (403, 405, 501), st)
    st, _ = status(MOB + "/preview/rue/" + c1.get("id", "x"))
    check("…the preview of a finished job: none", st == 404, st)
    # 0.62.6: ⓘ Infos — a finished take: the prompt sent to H3 again, its references, its models
    inf = call(MOB, "/api/info/" + c1.get("id", "x"))
    check("…ⓘ Infos of a finished take: its take, seed, size, the prompt sent (its pictures numbered), the legend, the models",
          inf.get("take") == r1["take_id"] and inf.get("seed") is not None and inf.get("size") and "<Picture 1>" in (inf.get("prompt") or "")
          and [x["name"] for x in inf.get("pictures") or []][:1] and (inf.get("generation") or {}).get("models"), inf)
    inf = call(MOB, "/api/info/" + (fin[0].get("id") if fin else "x"))
    check("…of an assembly: its header, no prompt", inf.get("kind") == "assemble" and "prompt" not in inf and inf.get("project") == "rue", inf)
    cfgd = call(S, "/api/config")
    check("the settings say where to open it", (cfgd.get("mobile") or {}).get("running") is True and (cfgd.get("mobile") or {}).get("port") == 8273, cfgd.get("mobile"))

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
            page = await b.new_page(viewport={"width": 1500, "height": 950}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1200)
            await page.click("#studioQueueBtn"); await page.wait_for_timeout(1800)
            rows = await page.locator(".studio-q-done").count()
            check("queue window: the finished section", rows == 3, rows)
            thumbs = await page.locator(".studio-q-done video.studio-q-media").count()
            check("…thumbnails of the take and the assembly", thumbs == 2, thumbs)
            await page.wait_for_timeout(1200)
            same = await page.evaluate("(() => { const v = document.querySelector('.studio-q-done video'); window.__v = v; return !!v; })()")
            await page.wait_for_timeout(1500)
            kept = await page.evaluate("document.querySelector('.studio-q-done video') === window.__v")
            check("…kept from one drawing to the next (no reload every second)", same and kept)
            err = await page.locator(".studio-q-done.cancelled").count()
            check("…the cancelled one marked", err == 1)
            # double-click: the take of the project open -> its viewer, above the queue
            await page.dblclick(f".studio-q-done[data-job='{c1['id']}'] video"); await page.wait_for_timeout(1200)
            n = await page.locator(".tk-modal .tk-span-controls").count()
            top = await page.evaluate("(() => { const m = [...document.querySelectorAll('.tk-modal')]; const v = document.querySelector('.tk-modal .tk-span-controls')?.closest('.tk-modal'); return v && m.every(x => x === v || Number(getComputedStyle(x).zIndex) < Number(getComputedStyle(v).zIndex)); })()")
            check("double-click on a take: its viewer, above the queue", n == 1 and top, (n, top))
            await page.keyboard.press("Escape"); await page.wait_for_timeout(500)
            await page.dblclick(f".studio-q-done[data-job='{fin[0]['id']}'] video"); await page.wait_for_timeout(1000)
            src = await page.evaluate("[...document.querySelectorAll('.tk-modal video')].map(v => v.src).find(s => s.includes('/exports/')) || ''")
            check("double-click on an assembly: its video", "/files/rue/exports/" in src, src)
            await page.keyboard.press("Escape"); await page.wait_for_timeout(400)
            # the live preview of a running clip: a short video (KJNodes) or a picture
            call(S, P + "/generate", {"clip": 1, "branch": "b1", "random": True}); time.sleep(2.5)
            call(M, "/test/start", {}); time.sleep(0.5)
            call(M, "/test/kj", {"video": True, "step": 2}); await page.wait_for_timeout(2500)
            lv = await page.evaluate("(() => { const v = document.querySelector('.studio-q-job video.studio-q-media.live'); return v ? [v.readyState, v.paused] : null; })()")
            check("live preview, a video (KJNodes): it plays in the running line", lv and lv[0] >= 2 and lv[1] is False, lv)
            await page.dblclick(".studio-q-job .studio-q-media.live"); await page.wait_for_timeout(1500)
            big = await page.evaluate("(() => { const v = document.querySelector('video.studio-q-live-big'); return v ? v.readyState : null; })()")
            check("…double-click: large", big is not None and big >= 2, big)
            call(M, "/test/preview", {"meta": True}); await page.wait_for_timeout(2500)
            im = await page.evaluate("(() => { const i = document.querySelector('img.studio-q-live-big'); const s = document.querySelector('.studio-q-job img.studio-q-media.live'); return [i && i.naturalWidth, s && s.naturalWidth]; })()")
            check("…a picture next: both follow", im[0] and im[1], im)
            ph0 = await b.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            await ph0.goto(MOB + "/"); await ph0.wait_for_timeout(2500)
            mi = await ph0.evaluate("(() => { const i = document.querySelector('.job.running img.media'); return i && i.naturalWidth; })()")
            check("…on the phone too", bool(mi), mi)
            await ph0.close()
            await page.keyboard.press("Escape"); await page.evaluate("[...document.querySelectorAll('.tk-modal')].pop().querySelector('.tk-box-head button').click()"); await page.wait_for_timeout(300)
            call(M, "/test/run", {}); run(); await page.wait_for_timeout(1500)
            if not await page.locator(".studio-q-clear").count():
                await page.click("#studioQueueBtn"); await page.wait_for_timeout(1500)
            await page.click(".studio-q-clear"); await page.wait_for_timeout(1500)
            check("« Clear finished »: the list is empty", await page.locator(".studio-q-done").count() == 0 and call(S, "/api/queue").get("finished") == [])
            # 0.62.6: ⓘ Infos of a generation waiting (cancelled after, the list cleared before)
            call(S, "/api/queue/pause", {})
            r4 = call(S, P + "/generate", {"clip": 1, "branch": "b1", "random": True})
            j4 = (r4.get("job") or {}).get("id") or r4.get("id") or "x"
            inf = call(MOB, "/api/info/" + j4)
            check("…of a generation waiting: the prompt about to be sent, its pictures", inf.get("clip") == 1 and "<Picture 1>" in (inf.get("prompt") or "")
                  and inf.get("pictures") and inf.get("status") == "queued", inf)
            check("…an unknown one: 404", status(MOB + "/api/info/nothing")[0] == 404)
            call(S, "/api/queue/cancel", {"ids": [j4]}); call(S, "/api/queue/resume", {}); time.sleep(1.0)
            # the mobile page on a phone
            ph = await b.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            ph.on("pageerror", lambda e: errs.append("mobile: " + str(e)))
            await ph.goto(MOB + "/"); await ph.wait_for_timeout(2500)
            heads = await ph.evaluate("[...document.querySelectorAll('h2')].map(e => e.textContent)")
            check("mobile page: running, waiting, finished", heads == ["Running", "Waiting", "Finished"], heads)
            # a new finished clip, then the phone shows it, a tap plays it
            r3 = call(S, P + "/generate", {"clip": 1, "branch": "b1", "random": True}); run()
            await ph.wait_for_timeout(3000)
            vids = await ph.locator(".job video.media").count()
            check("…the new take, with its thumbnail", vids == 1, vids)
            await ph.tap(".job video.media"); await ph.wait_for_timeout(1500)
            on = await ph.evaluate("document.getElementById('viewer').classList.contains('on') && !!document.querySelector('#vstage video')")
            check("…a tap plays it full screen", on)
            no_curtain = await ph.evaluate("getComputedStyle(document.getElementById('vcurtain')).display === 'none'")
            check("0.70: non-edited clip hides Curtain button on mobile", no_curtain)
            await ph.go_back(); await ph.wait_for_timeout(800)
            st_back = await ph.evaluate("[document.getElementById('viewer').classList.contains('on'), location.port, document.querySelectorAll('.job').length]")
            check("…the phone's « back » closes it, back to the list (not the page before)", st_back[0] is False and st_back[1] == "8273" and st_back[2] > 0, st_back)
            # 0.62.6: ⓘ on the line of the take: its infos, the prompt; ⓘ in the viewer goes from the video to the infos
            await ph.tap(".job:has(video.media) .ibtn"); await ph.wait_for_timeout(1500)
            pr = await ph.evaluate("[document.getElementById('viewer').classList.contains('info'), (document.getElementById('iprompt') || {}).textContent || '']")
            check("…ⓘ: the infos of the take, the prompt sent to H3", pr[0] is True and "<Picture 1>" in pr[1], pr)
            await ph.go_back(); await ph.wait_for_timeout(800)
            await ph.tap(".job video.media"); await ph.wait_for_timeout(1000)
            await ph.tap("#vinfo"); await ph.wait_for_timeout(1500)
            pv = await ph.evaluate("[document.getElementById('viewer').classList.contains('info'), !!document.getElementById('iprompt')]")
            check("…ⓘ in the viewer: from the video to the infos", pv == [True, True], pv)
            await ph.go_back(); await ph.wait_for_timeout(800)
            await ph.tap(".job video.media"); await ph.wait_for_timeout(1000)
            await ph.tap("#vclose"); await ph.wait_for_timeout(800)
            await ph.go_back(); await ph.wait_for_timeout(800)
            check("…« Close » leaves no step behind (« back » then leaves the page)", ph.url != MOB + "/", ph.url)
            # 0.68: cancel a waiting generation directly from the phone page (with confirmation; no X-Encore header refused)
            st_nohdr, _ = status(MOB + "/api/queue/cancel", "POST", {"Content-Type": "application/json"})
            check("0.68: mobile cancel without X-Encore header is refused", st_nohdr == 403, st_nohdr)
            call(S, "/api/queue/pause", {})
            r5 = call(S, P + "/generate", {"clip": 1, "branch": "b1", "random": True})
            j5 = (r5.get("job") or {}).get("id") or r5.get("id") or "x"
            await ph.goto(MOB + "/"); await ph.wait_for_timeout(2500)
            cbtn = ph.locator(f".job[data-job='{j5}'] .cbtn")
            check("0.68: waiting job on mobile page has a cancel button", await cbtn.count() == 1)
            await cbtn.tap(); await ph.wait_for_timeout(300)
            check("0.68: tapping cancel opens confirmation dialog", await ph.evaluate("document.getElementById('confirmDlg').classList.contains('on')"))
            await ph.tap("#cyes"); await ph.wait_for_timeout(1200)
            mq_after = call(MOB, "/api/queue")
            check("0.68: confirmed cancel removes waiting job and marks it cancelled",
                  not any(x["id"] == j5 for x in mq_after.get("waiting") or [])
                  and any(x["id"] == j5 and x.get("status") == "cancelled" for x in mq_after.get("finished") or []), mq_after)
            call(S, "/api/queue/resume", {})
            # 0.70: Curtain before/after viewer on the phone for edited videos (only edited clips, aligned on multi-interval edit_start)
            src_vid = os.path.join(root, "edit_src.mp4")
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=0x2244aa:s=320x180:r=24:d=12",
                            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "12",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", src_vid],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            call(S, "/api/projects", {"name": "edmob", "mode": "free"})
            EP = "/api/projects/edmob"
            call(S, f"{EP}/resources?kind=videos&filename=source.mp4", raw=open(src_vid, "rb").read(), method="POST")
            call(S, EP + "/branches/b1", {"width": 320, "height": 192}, "PUT")
            eplan = call(S, EP)["plan"]
            eplan["files"]["source"] = {"kind": "video"}
            eplan["edit_video"] = {"ref": "source", "start": 0.0, "end": 12.0}
            eplan["clips"] = [{
                "name": "ed_clip_1", "frames": 124, "continue": False, "edit_start": 4.0,
                "description": "[Shot 1] Everything the edit does not change stays as in <Video 1>.",
                "dialogue": [], "refs": ["source"], "subject_settings": {},
            }]
            call(S, EP + "/plan", eplan, "PUT")
            call(S, EP + "/start-video", {"file": "refs/videos/source.mp4"}, "PUT")
            re1 = call(S, EP + "/generate", {"clip": 1, "branch": "b1", "line": True, "random": True})
            for _ in range(80):
                time.sleep(0.5); call(M, "/test/run", {})
                ejobs = call(S, EP + "/jobs")["jobs"]
                if ejobs and all(j["status"] in ("done", "error", "cancelled") for j in ejobs): break
            time.sleep(1.0)
            mq_ed = call(MOB, "/api/queue")
            ed_fin = next((x for x in mq_ed.get("finished") or [] if x.get("project") == "edmob" and x.get("status") == "done"), None)
            check("0.70: finished edited clip advertises can_compare=True on mobile queue", bool(ed_fin and ed_fin.get("can_compare")), ed_fin)
            check("0.70: non-edited clip /api/compare returns 404", status(MOB + "/api/compare/" + c1.get("id", "x"))[0] == 404)
            await ph.goto(MOB + "/"); await ph.wait_for_timeout(2000)
            await ph.locator(f".job[data-job='{ed_fin['id']}'] video.media").tap()
            await ph.wait_for_timeout(1000)
            curt_vis = await ph.locator("#vcurtain").is_visible()
            check("0.70: edited clip viewer on phone shows Curtain button", curt_vis)
            await ph.tap("#vcurtain")
            await ph.wait_for_selector(".cmp-orig[data-state='ready']", timeout=15000)
            orig_src = await ph.evaluate("document.querySelector('.cmp-orig')?.getAttribute('src') || ''")
            bar_vis = await ph.locator(".cmp-bar").is_visible()
            ctrl_vis = await ph.locator(".cmp-ctrl").is_visible()
            # Drag curtain bar to ~25%
            st_box = await ph.locator(".cmp-stage").bounding_box()
            bar_box = await ph.locator(".cmp-bar").bounding_box()
            await ph.mouse.move(bar_box["x"] + bar_box["width"] / 2, bar_box["y"] + bar_box["height"] / 2)
            await ph.mouse.down()
            await ph.mouse.move(st_box["x"] + st_box["width"] * 0.25, bar_box["y"] + bar_box["height"] / 2, steps=6)
            await ph.mouse.up()
            split_val = await ph.evaluate("getComputedStyle(document.querySelector('.cmp-stage')).getPropertyValue('--split').trim()")
            check("0.70: mobile Curtain loads exact source slice (frame 96->220), shows bar+controls, and drags to ~25%",
                  "_96_220_" in orig_src and bar_vis and ctrl_vis and split_val.endswith("%") and abs(float(split_val[:-1]) - 25) < 4,
                  (orig_src, bar_vis, ctrl_vis, split_val))
            await ph.tap("#vcurtain"); await ph.wait_for_timeout(200)
            check("0.70: tapping Curtain again exits Curtain mode cleanly",
                  not await ph.evaluate("document.getElementById('viewer').classList.contains('curtain')"))
            await ph.tap("#vclose"); await ph.wait_for_timeout(400)
            # the home screen: the setting, switched off
            await page.evaluate("H3Studio.showHome(); 0"); await page.wait_for_timeout(1500)
            url = await page.evaluate("[...document.querySelectorAll('.mobile-url')].map(a => a.textContent)")
            check("home screen: the address to open", bool(url) and all(u.endswith(":8273/") for u in url), url)
            n_on = await page.locator(".mobile-on").count()
            await page.evaluate("document.querySelector('.mobile-on').click()"); await page.wait_for_timeout(1500)
            st, _ = status(MOB + "/")
            check("…switched off: the page is gone", n_on == 1 and st is None and call(S, "/api/config").get("mobile_page") is False, st)
            await page.evaluate("document.querySelector('.mobile-on').click()"); await page.wait_for_timeout(1500)
            st, _ = status(MOB + "/")
            check("…on again", st == 200, st)
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
    # a restart: the list is empty again
    srv.terminate(); srv.wait(10); time.sleep(0.5)
    srv = start()
    check("after a restart: nothing finished", call(S, "/api/queue").get("finished") == [])
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
