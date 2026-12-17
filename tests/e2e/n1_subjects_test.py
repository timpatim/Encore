"""0.53.8: the master plan keeps free what no generation uses yet. A subject is frozen only when a take of the
branch or a generation waiting or running used it; a generation cancelled frees what nothing else uses."""
import json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, fixture  # noqa: E402
S = "http://127.0.0.1:8258"; M = "http://127.0.0.1:8771"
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

root = tmp("h3s_n1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8258", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("n1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
def save(change):
    plan = call(S, P + "/plan?branch=b1")["plan"]
    change(plan)
    return call(S, P + "/plan", {"branch": "b1", "plan": plan}, "PUT")
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    # clip 5 uses @fillette, @homme and @rue; « chien » is in the plan but no clip names it
    r = save(lambda p: p["subjects"].__setitem__("chien", {"kind": "object", "description": "a small dog", "pictures": []}))
    check("a subject no clip uses, added", "HTTP" not in r, r)
    job = call(S, P + "/generate", {"clip": 5, "branch": "b1", "line": True, "random": True})
    check("clip 5 waiting", "take_id" in job, job)
    frozen = call(S, P + "/plan?branch=b1").get("frozen") or {}
    check("frozen: only the subjects clip 5 uses", frozen.get("subjects") == ["fillette", "homme", "rue"], frozen)
    r = save(lambda p: p["subjects"]["chien"].__setitem__("description", "a big dog"))
    check("the subject nothing uses can change", "HTTP" not in r, r)
    r = save(lambda p: p["subjects"]["rue"].__setitem__("description", "another street"))
    check("a subject a generation uses cannot", r.get("HTTP") == 400 and "@rue" in r.get("error", ""), r)
    r = save(lambda p: p["clips"][1].__setitem__("summary", "changed"))
    check("a clip not launched can change", "HTTP" not in r, r)
    # the generation cancelled: nothing uses the subjects any more
    call(S, P + "/cancel", {"ids": [job["id"]]})
    time.sleep(1.0)
    check("cancelled: nothing frozen any more", not call(S, P + "/plan?branch=b1").get("frozen"), call(S, P + "/plan?branch=b1").get("frozen"))
    r = save(lambda p: p["subjects"]["rue"].__setitem__("description", "another street"))
    check("…the subject is free again", "HTTP" not in r, r)
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
