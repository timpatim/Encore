"""0.62.5: an imported plan keeps the media of the plan it replaces. The subjects of the same name keep their pictures
and voice (with their real files), the other files of the same label and kind keep theirs; the rest is the new plan's.
Unticked: the new plan as it is. The same for a new branch from a file (the media of the branch chosen)."""
import copy, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, fixture  # noqa: E402
S = "http://127.0.0.1:8277"; M = "http://127.0.0.1:8771"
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

root = tmp("h3s_z1"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8277", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z1_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
RAW = json.load(open(fixture("rue_test_v1.plan.json"), encoding="utf-8"))
def plan_of(branch):
    return call(S, f"{P}/plan?branch={branch}")["plan"]
def new_file():
    """The plan of a next iteration: its texts changed, its files declared without their real file, a voice for
    @fillette that has no file, a subject more."""
    p = copy.deepcopy(RAW)
    p["files"] = {"fillette": {"kind": "image"}, "rue": {"kind": "image"}, "fillette_voice": {"kind": "voice"}, "chat": {"kind": "image"},
                  "decor": {"kind": "image"}, "ambiance": {"kind": "image"}}
    p["subjects"]["fillette"]["description"] = "the girl, now nine"
    p["subjects"]["fillette"]["voice"] = "fillette_voice"
    p["subjects"]["chat"] = {"kind": "object", "description": "a cat", "pictures": [{"file": "chat"}]}
    p["clips"][0]["summary"] = "Another summary."
    return json.dumps(p).encode()
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json&branch=b1", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    # the media given in Encore: a voice for @fillette (its real file), on top of the fixture's pictures
    p = plan_of("b1")
    p["files"]["voix_f"] = {"kind": "voice", "file": "refs/voices/voix_f.wav"}
    p["subjects"]["fillette"]["voice"] = "voix_f"
    p["files"]["decor"] = {"kind": "image", "file": "refs/images/rue.png"}           # a file no subject uses
    p["files"]["ambiance"] = {"kind": "voice", "file": "refs/voices/voix_f.wav"}     # same label, another kind
    r = call(S, P + "/plan", {"branch": "b1", "plan": p}, "PUT")
    check("the media set in Encore", "HTTP" not in r, r)
    # ---------------- import, kept (by default)
    r = call(S, P + "/import-plan?filename=v2.json&branch=b1", raw=new_file(), method="POST")
    p = plan_of("b1")
    f = p["subjects"]["fillette"]
    check("imported, kept: « fillette » keeps its picture and its voice, with their real files",
          f.get("pictures") == RAW["subjects"]["fillette"]["pictures"] and f.get("voice") == "voix_f"
          and p["files"].get("voix_f", {}).get("file") == "refs/voices/voix_f.wav"
          and p["files"].get("fillette", {}).get("file") == "refs/images/fillette.png", (f, p["files"]))
    check("…the rest is the new plan's: its description, the clip's summary, the subject added",
          f.get("description") == "the girl, now nine" and p["clips"][0]["summary"] == "Another summary."
          and p["subjects"].get("chat", {}).get("description") == "a cat", (f, p["clips"][0].get("summary")))
    check("…the other files of the same label and kind keep their real file (« decor »); another kind or a new one stays without",
          p["files"]["decor"].get("file") == "refs/images/rue.png" and p["files"]["ambiance"] == {"kind": "image"}
          and not p["files"]["chat"].get("file") and p["files"]["rue"].get("file") == "refs/images/rue.png", p["files"])
    check("…what was kept, said (2 subjects, 1 other file)", r.get("kept") == {"subjects": 2, "files": 1}, r.get("kept"))
    # ---------------- import, unticked: the new plan as it is
    r = call(S, P + "/import-plan?filename=v2.json&branch=b1&keep=0", raw=new_file(), method="POST")
    p = plan_of("b1")
    check("unticked: the new plan's definitions (the voice of the file, files without their real file), nothing said",
          p["subjects"]["fillette"].get("voice") == "fillette_voice" and not p["files"]["fillette"].get("file")
          and "voix_f" not in p["files"] and r.get("kept") is None, (p["subjects"]["fillette"], p["files"], r.get("kept")))
    # ---------------- a new branch from a file: the media of the branch chosen
    call(S, P + "/import-plan?filename=rue.json&branch=b1&keep=0", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    r = call(S, P + "/branches?how=file&filename=v2.json&name=v2&keep_from=b1", raw=new_file(), method="POST")
    b = (r.get("branch") or {}).get("id")
    p = plan_of(b) if b else {}
    check("a new branch from a file, kept: the pictures of the branch chosen, the rest the file's",
          b and p["files"]["fillette"].get("file") == "refs/images/fillette.png" and p["subjects"]["fillette"]["description"] == "the girl, now nine"
          and r.get("kept") == {"subjects": 2, "files": 0}, (r.get("kept"), p.get("files")))
    r = call(S, P + "/branches?how=file&filename=v2.json&name=v3", raw=new_file(), method="POST")
    b = (r.get("branch") or {}).get("id")
    p = plan_of(b) if b else {}
    check("…without keep_from: the file as it is", b and not p["files"]["fillette"].get("file") and r.get("kept") is None, (r.get("kept"), p.get("files")))
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
