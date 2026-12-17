"""0.64: clip lengths are visible lengths (plan v8). A clip that continues is generated with its context before it
(the length sent to H3 is frames + 39), a new scene as it is, right after the clip before it (no hidden lead-in, no
lead-in sentence); the times of the texts count from the visible start (moved by the context in the prompt of a clip
that continues); the assembled video lasts the sum of the lengths. A v7 plan is converted when imported; a project made
before 0.64 is listed but does not open."""
import json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, fixture  # noqa: E402
S = "http://127.0.0.1:8286"; M = "http://127.0.0.1:8771"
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
    return jobs()

root = tmp("h3s_z7"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8286", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z7_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
V8 = json.load(open(fixture("rue_test_v1.plan.json"), encoding="utf-8"))
try:
    # ---- a v7 plan (lengths with the overlap) is converted when imported
    v7 = json.loads(json.dumps(V8)); v7["version"] = 7; v7["crossfade_frames"] = 0
    for c in v7["clips"][1:]:
        if c.get("continue"):
            c["frames"] += 39
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    out = call(S, P + "/import-plan?filename=rue.json", raw=json.dumps(v7).encode(), method="POST")
    plan = call(S, P + "/plan?branch=b1")["plan"]
    check("a v7 plan imported: version 8, the visible lengths (continuations less 39, the new scene as it was)",
          plan.get("version") == 8 and [c["frames"] for c in plan["clips"]] == [209, 170, 170, 136, 175] and "crossfade_frames" not in plan,
          (plan.get("version"), [c["frames"] for c in plan["clips"]], out.get("error")))
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")

    # ---- times in the texts: from the visible start; moved by the context for a clip that continues
    plan["clips"][2]["description"] = plan["clips"][2]["description"].split("[Shot 1]")[0] + "[Shot 1] @fillette walks. [Shot 2] At 00:02.000, close-up on @fillette."
    plan["clips"][4]["description"] = plan["clips"][4]["description"].split("[Shot 1]")[0] + "[Shot 1] @fillette looks at the shop window. [Shot 2] At 00:02.000, wide shot of @rue."
    saved = call(S, P + "/plan", {"branch": "b1", "plan": plan}, "PUT")
    check("plan saved without error", not saved.get("HTTP") and not saved["validation"]["errors"], saved.get("validation") or saved)
    pre = call(S, P + "/plan/compose", {"plan": plan})
    p3, p5 = pre["clips"][2]["prompt"], pre["clips"][4]["prompt"]
    check("clip 3 (continues): its shot at 2 s is sent at 3.625 s (after the 1.625 s of context)", "[Shot 2] At 00:03.625," in p3, p3[-400:])
    check("clip 5 (new scene): its shot at 2 s stays at 2 s, no lead-in sentence", "[Shot 2] At 00:02.000," in p5 and "lead-in" not in p5.lower(), p5[-400:])
    bad = json.loads(json.dumps(plan)); bad["clips"][1]["frames"] = 175
    v = call(S, P + "/plan", {"branch": "b1", "plan": bad}, "PUT")
    check("a continuation of 17k + 5 frames is refused (17k)", any("multiple of 17" in e for e in (v.get("validation") or {}).get("errors", [])) or v.get("HTTP"), v.get("validation") or v)
    call(S, P + "/plan", {"branch": "b1", "plan": plan}, "PUT")

    # ---- the generations: frames + context for a continuation, frames for a new scene, one after the other
    t = {}
    for k in range(1, 6):
        r = call(S, P + "/generate", {"clip": k, "branch": "b1", "line": True, "random": True})
        t[k] = r.get("take_id")
    js = run()
    check("the line 1-5 made", all(t.values()) and all(j["status"] == "done" for j in js), [(j["clip"], j["status"], j.get("error")) for j in js])
    rec = {tk["id"]: tk["record"] for c in call(S, P + "/takes")["clips"] for tk in c["takes"]}
    gen = [rec[t[k]]["frames"] for k in range(1, 6)]
    ctx = [(rec[t[k]].get("studio") or {}).get("context") for k in range(1, 6)]
    raw = [(rec[t[k]].get("studio") or {}).get("raw_start") for k in range(1, 6)]
    check("generated lengths: 209, 170+39, 170+39, 136+39, 175", gen == [209, 209, 209, 175, 175], gen)
    check("contexts: 0, 39, 39, 39 and 0 for the new scene", ctx == [0, 39, 39, 39, 0], ctx)
    check("starts: the new scene right at the end of clip 4 (685), no lead-in", raw == [0, 170, 340, 510, 685], raw)
    plan5 = call(S, P + f"/plan?branch=b1&leaf={t[5]}")["plan"]
    check("the plan of a take shows the visible lengths", [c["frames"] for c in plan5["clips"]] == [209, 170, 170, 136, 175],
          [c["frames"] for c in plan5["clips"]])

    # ---- the assembled video: the sum of the visible lengths
    a = call(S, P + "/assemble", {"clip": 5, "take": t[5], "branch": "b1"})
    run()
    exp = call(S, P + "/exports")["exports"]
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                f"{root}/projets/rue/{exp[0]['file']}"], capture_output=True, text=True).stdout.strip() or 0) if exp else 0
    want = (209 + 170 + 170 + 136 + 175) / 24
    check("the video lasts the sum of the lengths (35.83 s)", exp and abs(dur - want) < 0.1, (dur, want, a))

    # ---- a project made before 0.64: listed with a message, not opened
    old = f"{root}/projets/ancien"; os.makedirs(old + "/takes")
    json.dump({"studio_version": "0.63.5", "created": 0, "branches": [{"id": "b1", "name": "b1"}], "settings": {}}, open(old + "/project.json", "w"))
    listed = {p["name"]: p for p in call(S, "/api/projects")["projects"]}
    check("an old project is listed, marked too old", listed.get("ancien", {}).get("too_old") and "0.63.5" in listed["ancien"].get("error", ""), listed.get("ancien"))
    opened = call(S, "/api/projects/ancien")
    check("…and refused when opened, with the reason", opened.get("HTTP") and "0.64" in (opened.get("error") or ""), opened)
    check("the new project opens", "HTTP" not in call(S, P))
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
