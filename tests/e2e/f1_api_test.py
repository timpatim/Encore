"""0.49 (API): a duplicate takes over portions of a twig, each from the start of a scene; the clips left free are
made in the new branch (lengths locked), the portions after them follow its own takes."""
import json, os, shutil, subprocess, sys, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, fixture, restart_mock  # noqa: E402
S = "http://127.0.0.1:8252"; M = "http://127.0.0.1:8771"
FAILS = []


def call(base, path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-Encore": "1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}


def check(label, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + label + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(label)


restart_mock()
root = tmp("h3s_f1api"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"
json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
os.makedirs(os.path.join(ENCORE, "tests", "e2e", "out"), exist_ok=True)
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8252", "--no-browser", "--config", cfg], cwd=ENCORE,
                       stdout=subprocess.DEVNULL, stderr=open(os.path.join(ENCORE, "tests", "e2e", "out", "f1_srv.log"), "w"))
time.sleep(1.5)
P = "/api/projects/rue"


def run():
    for _ in range(80):
        time.sleep(0.3)
        call(M, "/test/run", {})
        jobs = call(S, P + "/jobs")["jobs"]
        if not any(j["status"] in ("queued", "running", "harvest") for j in jobs):
            break
    time.sleep(0.3)


try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png"), fixture("v20_beach.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    master = call(S, P + "/plan?branch=b1")["plan"]
    master["clips"][2]["continue"] = False; master["clips"][2]["frames"] = 175     # 1 → 2 | 3 → 4 | 5
    call(S, P + "/plan", {"branch": "b1", "leaf": None, "plan": master}, "PUT")
    call(S, P + "/branches/b1/fill", {"dry_run": False, "assemble": False}); run()
    line = {int(c["index"]): t["id"] for c in call(S, P + "/takes")["clips"] for t in c["takes"]}
    check("the master line of branch 1 is made", sorted(line) == [1, 2, 3, 4, 5], line)
    t = line
    call(S, P + "/selection", {"selection": {"branch": "b1", **{str(i): t[i] for i in t}}}, "PUT")
    before = json.dumps(call(S, P + "/plan?branch=b1"), sort_keys=True)

    # ---------------- what can be taken over: portions that start a scene
    dup = lambda keep: call(S, P + "/branches", {"how": "clips", "source": "b1", "leaf": t[5], "keep": keep})  # noqa: E731
    bad = dup([2])
    check("clip 2 alone is refused (it continues clip 1)", bad.get("HTTP") == 400 and "continues clip 1" in bad.get("error", ""), bad)
    check("clips 3 and 5 without 4 is fine, 4 without 3 is not", dup([4]).get("HTTP") == 400 and dup([]).get("HTTP") == 400)
    b = dup([1, 3, 4])
    B = b["branch"]["id"]
    cp = {int(k): v for k, v in (b.get("copies") or {}).items()}
    recs = lambda: {t["id"]: t.get("record") or t for c in call(S, P + "/takes")["clips"] for t in c["takes"]}  # noqa: E731
    r = recs()
    check("0.60: portions 1 and 3 → 4 copied, clip 2 left free", sorted(cp) == [1, 3, 4]
          and all(r[cp[k]]["studio"]["branch"] == B for k in cp), cp)
    check("…the copy of clip 3 (a scene start after a clip left free) has no take before it; 4 follows it",
          not r[cp[3]]["studio"].get("predecessor") and r[cp[4]]["studio"].get("predecessor") == cp[3], (r[cp[3]]["studio"].get("predecessor"), r[cp[4]]["studio"].get("predecessor")))
    mv = call(S, P + f"/plan?branch={B}")
    check("its master plan: the clips copied read-only, clip 2 left free and editable", mv.get("locked") == 4 and mv.get("free") == [2]
          and mv.get("takes") == {"1": cp[1], "3": cp[3], "4": cp[4]}, {k: mv.get(k) for k in ("locked", "free", "takes")})
    out = call(S, P + "/generate", {"clip": 5, "after": cp[4], "branch": B}); run()
    check("clip 5 after the portion: no wait for clip 2 (the portion starts a scene)", out.get("HTTP") is None and out.get("status") in ("queued", "running", "done"), out)
    n5 = next((j.get("take") for j in call(S, P + "/jobs")["jobs"] if j["id"] == out.get("id")), None)
    todo = call(S, P + f"/branches/{B}/fill", {"dry_run": True})
    check("▶▶ fills clips 2 and 5 of the line (the take of clip 5 made before is a variant)", [i["clip"] for i in todo.get("items") or []] == [2, 5], todo)
    done = call(S, P + f"/branches/{B}/fill", {"dry_run": False, "assemble": True}); run()
    jobs = {j["id"]: j for j in call(S, P + "/jobs")["jobs"]}
    made = [jobs[i] for i in done.get("launched") or []]
    check("clip 2 is made after the copy of clip 1, clip 5 after the copy of clip 4", [j.get("predecessor") for j in made] == [cp[1], cp[4]]
          and all(j["status"] == "done" for j in made), [(j.get("predecessor"), j["status"], j.get("error")) for j in made])
    n2, n5 = (j["take"] for j in made)
    tw = call(S, P + f"/plan?branch={B}&leaf={n5}")
    check("the twig goes through its own clip 2, then the portion", tw.get("chain") == [cp[1], n2, cp[3], cp[4], n5], tw.get("chain"))
    asm = jobs.get(done.get("assembly")) or {}
    check("the assembly of the master line has the 5 clips", asm.get("clips") == 5 and asm.get("status") == "done", (asm.get("clips"), asm.get("status"), asm.get("error")))
    out = call(S, P + "/generate", {"clip": 4, "after": cp[3], "branch": B}); run()
    check("a new take of the copied clip 4 is made in the branch", out.get("HTTP") is None and out["record"]["studio"]["branch"] == B, out)
    check("branch 1 does not change", json.dumps(call(S, P + "/plan?branch=b1"), sort_keys=True) == before)
    # ---------------- a portion at the end: 1 → 2 and 5, clips 3 → 4 free
    c = dup([1, 2, 5])
    C = c["branch"]["id"]
    check("portions 1 → 2 and 5 copied", sorted(int(k) for k in (c.get("copies") or {})) == [1, 2, 5], c.get("copies"))
    # 0.52.3: a clip left free takes the subjects of the master plan of the copy (not those it was made with first)
    mc = call(S, P + f"/plan?branch={C}")
    m = mc["plan"]
    check("the clips left free carry no 'defs' in the master plan of the copy", all("defs" not in m["clips"][i - 1] for i in (3, 4)), [sorted(c) for c in m["clips"]])
    old3 = call(S, P + f"/plan?branch=b1&leaf={t[3]}")["plan"]["clips"][2].get("defs") or {}
    who = next((n for n, x in (old3.get("subjects") or {}).items() if x.get("pictures")), None)
    beach = next(f["path"] for f in call(S, P + "/resources")["images"] if f["name"].startswith("v20_beach"))
    m["files"]["beach"] = {"kind": "image", "file": beach}
    m["subjects"][who]["pictures"][0]["file"] = "beach"
    out = call(S, P + "/plan", {"branch": C, "leaf": None, "plan": m}, "PUT")
    check("the picture of a subject changed in the master plan of the copy", out.get("HTTP") is None and who, (who, out))
    done = call(S, P + f"/branches/{C}/fill", {"dry_run": False, "assemble": True}); run()
    jobs = {j["id"]: j for j in call(S, P + "/jobs")["jobs"]}
    made3 = next(jobs[i]["take"] for i in done.get("launched") or [] if jobs[i]["clip"] == 3)
    d3 = call(S, P + f"/plan?branch={C}&leaf={made3}")["plan"]["clips"][2].get("defs") or {}
    pic = ((d3.get("subjects") or {}).get(who) or {}).get("pictures", [{}])[0].get("file")
    check(f"…the clip left free is made with the new picture of @{who}", ((d3.get("files") or {}).get(pic) or {}).get("file") == beach, (pic, d3.get("files")))
    check("▶▶ makes clips 3 and 4", [jobs[i]["clip"] for i in done.get("launched") or []] == [3, 4])
    asm = jobs.get(done.get("assembly")) or {}
    check("its assembly ends with the clip 5 taken over", asm.get("clips") == 5 and asm.get("status") == "done", (asm.get("clips"), asm.get("status"), asm.get("error")))
finally:
    srv.terminate()
print("FAILED" if FAILS else "ALL OK", len(FAILS))
sys.exit(1 if FAILS else 0)
