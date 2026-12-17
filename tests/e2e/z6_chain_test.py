"""0.63.5: a new scene (✂) whose take before was deleted starts the chain, also when nothing chosen before it can take
over (selection empty or in another branch). The user's case: clips 1-6 made on the master line (5 a new scene),
🗑 on 4, 🗑 on 6, 6 launched again on the master line → was « the chain of takes is broken at <take of 5> »; the
assembly from 6 too. Restoring 4 from the trash gives the whole chain back (the link of 5 was kept)."""
import json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, fixture  # noqa: E402
S = "http://127.0.0.1:8284"; M = "http://127.0.0.1:8771"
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
def take_ids():
    return {t["id"] for c in call(S, P + "/takes")["clips"] for t in c["takes"]}

root = tmp("h3s_z6"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8284", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z6_srv.log", "w"))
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
    check("clip 5 is a new scene, 6 continues it", not m["plan"]["clips"][4].get("continue"), m["plan"]["clips"][4].get("continue"))
    t = {}
    for k in range(1, 7):
        t[k], _ = gen({"clip": k, "branch": "b1", "line": True})
    run()
    check("the line 1-6 made", all(t.values()) and all(j["status"] == "done" for j in jobs()))
    out = call(S, P + "/takes/delete", {"take": t[4], "confirm": True})
    check("🗑 on 4: 5 (new scene) and 6 stay", out.get("deleted") and t[4] not in take_ids() and {t[5], t[6]} <= take_ids(), out)
    out = call(S, P + "/takes/delete", {"take": t[6], "confirm": True})
    check("🗑 on 6", out.get("deleted") and t[6] not in take_ids(), out)
    call(S, P + "/selection", {"selection": {}}, "PUT")          # nothing chosen before the new scene can take over
    t6b, r6 = gen({"clip": 6, "branch": "b1", "line": True})
    check("6 launched again on the master line: no « chain broken »", t6b and "HTTP" not in r6, r6)
    run()
    check("…made", t6b in take_ids(), [(j["clip"], j["status"], j.get("error")) for j in jobs()][-2:])
    tw = call(S, P + f"/plan?branch=b1&leaf={t6b}")
    check("the plan of 6: the chain starts at 5 (1-4 from the master plan)", "HTTP" not in tw
          and tw.get("chain") == [None, None, None, None, t[5], t6b], tw.get("error") or tw.get("chain"))
    a = call(S, P + "/assemble", {"clip": 6, "take": t6b, "branch": "b1"})
    check("assembling from 6: clips 5-6", "HTTP" not in a and a.get("first") == 5, a)
    run()
    check("…done", all(j["status"] == "done" for j in jobs() if j.get("kind") == "assemble"),
          [(j.get("kind"), j["status"], j.get("error")) for j in jobs() if j.get("kind") == "assemble"])
    tr = call(S, P + "/trash")["entries"]
    four = next((e for e in tr if any(x[1] == t[4] for x in (e.get("list") or e.get("items") or []))), None) \
        or next((e for e in tr if "4" in str(e.get("label", ""))), None)
    out = call(S, P + f"/trash/{four['id']}/restore", {}) if four else {"error": tr}
    check("4 restored from the trash", out.get("restored") and t[4] in take_ids(), out)
    tw = call(S, P + f"/plan?branch=b1&leaf={t6b}")
    check("…the chain of 6 is whole again: 1 2 3 4 5 6", tw.get("chain") == [t[1], t[2], t[3], t[4], t[5], t6b], tw.get("chain"))
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
