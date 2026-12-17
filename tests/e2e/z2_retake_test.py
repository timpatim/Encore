"""0.63: « ↻ refaire en gardant la suite ». A new take of a clip that a take of the next clip continues, sister of it,
kept at both ends: its start continues the same take, its end is the end of the take it replaces (its video re-encoded
at its place, MultiRef's existing-video node with insert_frame), the masks of both ends one value per latent step / audio
step. Once made, the takes that continued the old one are copied after it (the whole tree, or the selected chain), up to
the first new scene, each after the copy before it, with the plans after them; the old take and its takes stay.
Refused when nothing continues the take, or when the clip's length changed in the plan."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8279"; M = "http://127.0.0.1:8771"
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
        try: return {"HTTP": e.code, **json.loads(e.read() or b"{}")}
        except ValueError: return {"HTTP": e.code}
def run():
    for _ in range(120):
        time.sleep(0.6); call(M, "/test/run", {})
        jobs = call(S, P + "/jobs")["jobs"]
        if jobs and all(j["status"] in ("done", "error", "cancelled") for j in jobs): break

root = tmp("h3s_z2"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8279", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z2_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"; PR = root + "/projets/rue"
def takes_of(index):
    folder = f"{PR}/takes/clip_{index:03d}"
    out = {}
    for f in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if f.endswith(".json"):
            out[f[:-5]] = json.load(open(os.path.join(folder, f)))
    return out
def gen(body):
    r = call(S, P + "/generate", dict(body, branch="b1", random=True)); run()
    return r.get("take_id"), r
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json&branch=b1", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    # the master line 1 → 5 (5 is a new scene), then another take of clip 3 after clip 2 (a twig: its own plan after it)
    t = {}
    for k in range(1, 6):
        t[k], r = gen({"clip": k, "line": True})
    t["3b"], r = gen({"clip": 3, "after": t[2]})
    check("the takes made: the line 1 → 5 and another take of clip 3 after clip 2", all(t.values()), t)
    # ---------------- what the button says
    info = call(S, P + "/retake?take=" + t[2])
    check("retake of clip 2: possible; the tree after it: 3, 3b, 4 (5 is a new scene); the selected chain: 3b; the end kept: 39 frames of 209",
          info.get("ok") and info.get("tree") == 3 and info.get("line") == 1 and info.get("context") == 39 and info.get("frames") == 209, info)
    info = call(S, P + "/retake?take=" + t[4])
    check("…of clip 4: refused, nothing continues it (clip 5 starts a scene), said", info.get("ok") is False and "continues" in (info.get("reason") or ""), info)
    # ---------------- the retake: the whole tree
    before3, before4, before5 = set(takes_of(3)), set(takes_of(4)), set(takes_of(5))
    r = call(S, P + "/retake", {"take": t[2], "copy": "tree"})
    check("launched: a generation of clip 2, the take it replaces and the takes it will copy said", r.get("clip") == 2 and r.get("retake_of") == t[2]
          and r.get("retake_copies") == 3, r)
    new2 = r.get("take_id")
    run()
    ci = call(M, "/test/cap", {}).get("clip_info") or {}
    el, masks = ci.get("end_lock") or {}, ci.get("lock_masks") or []
    check("the workflow: the start continues clip 1's take (latent), the end of the old take put back at frame 170 (its last 39 frames, its sound)",
          (ci.get("ctx") or [None])[0] == 39 and t[1] in str((ci.get("ctx") or [0, 0, ""])[2]) and el.get("insert") == 170
          and el.get("frames") == 39 and el.get("sound") and (el.get("shape") or [0])[0] == 39, ci)
    check("…the masks of both ends after them: one value per latent step (62) and per audio step (348)",
          masks and masks[-1]["video"] == 62 and masks[-1]["audio"] == 348 and masks[-1]["end"] == 170 and masks[-1]["context"] == 39, masks)
    check("…the same length as the take it replaces", ((ci.get("r2v") or {}).get("length")) == 209, ci.get("r2v"))
    c2 = takes_of(2)
    rec = c2.get(new2) or {}
    st = rec.get("studio") or {}
    check("the new take: a sister of the old one (it continues clip 1's take), not on the master line, the take it replaces said",
          rec.get("parent") == t[1] and not st.get("line") and st.get("retake_of") == t[2] and t[2] in c2, rec)
    new3 = {i: r for i, r in takes_of(3).items() if i not in before3}
    new4 = {i: r for i, r in takes_of(4).items() if i not in before4}
    froms3 = sorted((r["studio"].get("copy_of") or {}).get("take") for r in new3.values())
    check("the tree copied after it: the copies of 3 and 3b continue the new take, marked as copies of theirs (same branch), off the line",
          froms3 == sorted([t[3], t["3b"]]) and all(r.get("parent") == new2 and (r["studio"].get("copy_of") or {}).get("branch") == "b1"
                                                   and not r["studio"].get("line") for r in new3.values()), new3)
    copy3 = next((i for i, r in new3.items() if (r["studio"].get("copy_of") or {}).get("take") == t[3]), None)
    copy3b = next((i for i, r in new3.items() if (r["studio"].get("copy_of") or {}).get("take") == t["3b"]), None)
    check("…the copy of 4 continues the copy of 3; nothing after the new scene (clip 5)",
          len(new4) == 1 and list(new4.values())[0].get("parent") == copy3 and set(takes_of(5)) == before5, (new4, copy3))
    check("…their files: video and latent", all(os.path.isfile(f"{PR}/takes/clip_{k:03d}/{i}{ext}") for k, ids in ((3, new3), (4, new4))
                                                for i in ids for ext in (".mp4", ".safetensors")))
    plans = json.load(open(f"{PR}/plans.json"))
    check("…the plans after them: 3b's (a twig) copied to its copy", copy3b in plans["suites"] and plans["suites"][copy3b] == plans["suites"][t["3b"]],
          list(plans["suites"]))
    check("the old take and its takes stay", t[2] in c2 and before3 <= set(takes_of(3)) and before4 <= set(takes_of(4)))
    sel = json.load(open(f"{PR}/selection.json"))
    check("the selection: the new take, then the copy of the chain chosen after the old one (3b)", sel.get("2") == new2 and sel.get("3") == copy3b, sel)
    jobs = call(S, P + "/jobs")["jobs"]
    check("…the generation says how many takes it copied", next((j for j in jobs if j.get("take") == new2), {}).get("copied") == 3, jobs)
    # ---------------- the selected chain only (from the new take: its chain is the copy of 3b)
    info = call(S, P + "/retake?take=" + new2)
    check("retake of the new take: its tree 2 (the copies of 3 and 4) + 1 (3b's copy) = 3, its chain 1", info.get("tree") == 3 and info.get("line") == 1, info)
    before3 = set(takes_of(3))
    r = call(S, P + "/retake", {"take": new2, "copy": "line"}); run()
    added = {i: x for i, x in takes_of(3).items() if i not in before3}
    check("…the chain only: one copy (of 3b's copy), after the newer take", len(added) == 1 and list(added.values())[0].get("parent") == r.get("take_id")
          and (list(added.values())[0]["studio"].get("copy_of") or {}).get("take") == copy3b, added)
    # ---------------- refused: the clip's length changed in the plan
    tw = call(S, f"{P}/plan?branch=b1&leaf={t[1]}")
    plan = tw.get("plan") or {}
    plan["clips"][1]["frames"] = 175
    sv = call(S, P + "/plan", {"branch": "b1", "leaf": t[1], "plan": plan}, "PUT")
    info = call(S, P + "/retake?take=" + t[2])
    check("refused when the clip's length changed in the plan after the take before it (209 → 175), said",
          "HTTP" not in sv and info.get("ok") is False and "175" in (info.get("reason") or ""), (sv.get("HTTP"), info))
    r = call(S, P + "/retake", {"take": t[2], "copy": "tree"})
    check("…the launch refused too", r.get("HTTP") == 400, r)
    plan["clips"][1]["frames"] = 209
    call(S, P + "/plan", {"branch": "b1", "leaf": t[1], "plan": plan}, "PUT")
    # ---------------- the workflow in a music video and with the latent upscale; the masks' values (no server)
    sys.path.insert(0, ENCORE)
    from encore import workflows as W, prepare as PP
    base = {"settings": {"unet_name": "u", "weight_dtype": "default", "clip_name": "c", "clip_type": "minimax", "video_vae": "v",
                         "audio_vae": "a", "sampler_name": "res_multistep", "scheduler": "simple", "steps": 8, "shift_video": 12,
                         "shift_audio": 3, "width": 960, "height": 544, "crf": 16, "loras": []},
            "prompt": "x", "length": 209, "seed": 1, "images": [], "voices": [], "clip_start": 10.0, "context": 39, "feather": 8,
            "source": {"latent": "l.safetensors"}, "edit": None, "save_prefix": "s", "preview_prefix": "p",
            "end_lock": {"video": "e.mkv", "video_mask": "vm.mp4", "audio_mask": "am.mp4", "frames": 39, "insert": 170, "steps": 62,
                         "insert_step": 50}}
    wm = W.clip_workflow(dict(base, mode="music_video", song="song.wav"))
    check("music video: the end kept first (on the empty latent), then the song and the start over it, then the masks",
          wm["91"]["inputs"]["latent"] == ["20", 1] and wm["19"]["inputs"]["latent"] == ["91", 0] and wm["96"]["inputs"]["latent"] == ["19", 0]
          and wm["25"]["inputs"]["latent_image"] == ["96", 0] and wm["91"]["inputs"]["insert_frame"] == 170, {k: wm[k]["inputs"].get("latent") for k in ("91", "19", "96") if k in wm})
    up = {"upscaler": "builtin", "model": "m", "w0": 640, "h0": 352, "pass1": {"split": 5}, "pass2": {"rest": True}, "steps": [5, 3]}
    wu = W.clip_workflow(dict(base, mode="free", upscale=up, context_latent=12))
    check("latent upscale: the masks on the first pass, the end put back as it was before the second, the masks on it",
          wu["97"]["inputs"]["latent"] == ["62", 0] and wu["25"]["inputs"]["latent_image"] == ["97", 0]
          and wu["98"]["inputs"]["index"] == 50 and wu["98"]["inputs"]["amount"] == 12 and wu["99"]["inputs"]["index"] == 50
          and wu["72"]["inputs"]["video_latent"] == ["99", 0] and wu["75"]["inputs"]["latent_image"] == ["100", 0], {k: wu.get(k) for k in ("97", "98", "99", "100")})
    v, a = PP.lock_values(209, 39, 170, True, 8)
    check("the masks' values: 12 steps kept, 38 made, 12 kept; the sound kept at both ends with a release of 8 steps each side",
          v[:12] == [0.0] * 12 and v[12:50] == [1.0] * 38 and v[50:] == [0.0] * 12 and len(a) == 348
          and a[0] == 0.0 and 0 < a[60] < 1 and a[65] == 1.0 and a[282] == 1.0 and 0 < a[284] < 1 and a[300] == 0.0 and a[-1] == 0.0, (v, a[55:70], a[280:295]))
    v, a = PP.lock_values(209, 39, 170, False)
    check("…in a music video: all the sound kept (the song)", set(a) == {0.0}, set(a))
    # ---------------- the page: the button on the takes a take of the next clip continues
    async def ui():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(2000)
            await takes_screen(page); await page.wait_for_timeout(1500)
            ids = await page.evaluate("[...document.querySelectorAll('#takesView .tk-card')].filter(c => c.querySelector('.tk-keep-btn')).map(c => c.dataset.take)")
            check("the page: ↻⇥ on the takes a take of the next clip continues (clip 1, the clip 2 takes, 3), not on 4 or 5",
                  t[1] in ids and t[2] in ids and new2 in ids and t[3] in ids and t[4] not in ids and t[5] not in ids, ids)
            await page.hover(f'#takesView .tk-card[data-take="{t[4]}"]')
            before = len(call(S, P + "/jobs")["jobs"])
            await page.hover(f'#takesView .tk-card[data-take="{t[3]}"]')
            await page.click(f'#takesView .tk-card[data-take="{t[3]}"] .tk-keep-btn'); await page.wait_for_timeout(1200)
            txt = await page.evaluate("(document.querySelector('.h3-dlg') || {}).innerText || ''")
            check("…its window: what is kept, the choice of what is copied (tree, chain)", "keeping what follows" in txt and "whole tree (1 takes)" in txt, txt)
            await page.click(".h3-dlg button:has-text('whole tree')"); await page.wait_for_timeout(1500)
            jobs = call(S, P + "/jobs")["jobs"]
            check("…a choice launches the retake", len(jobs) == before + 1 and jobs[-1].get("retake_of") == t[3] or any(j.get("retake_of") == t[3] for j in jobs), jobs[-1:])
            await b.close()
    asyncio.run(ui())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
