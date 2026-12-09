"""0.63.4: the takes' records and the small project files stay in memory, read again only when they change."""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from encore import plans, projects, takes  # noqa: E402

passed = total = 0


def check(label, ok, info=""):
    global passed, total
    total += 1
    passed += bool(ok)
    print(("PASS " if ok else "FAIL ") + label + ("" if ok else f"  ({info})"))


def put(project, index, take_id, record, latent=True):
    folder = takes.clip_dir(project, index)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{take_id}.json").write_text(json.dumps(record), encoding="utf-8")
    if latent:
        (folder / f"{take_id}.safetensors").write_bytes(b"x")


root = Path(tempfile.mkdtemp())
try:
    p = root / "proj"
    for c in range(1, 4):
        for k in range(2):
            put(p, c, f"s{c}{k}_0000000{k}", {"clip": c, "seed": c * 10 + k, "studio": {"branch": "b1"}})
    put(p, 2, "s99_000000ff", {"clip": 2}, latent=False)          # no latent: not a take
    before = takes.READS["records"]
    first = takes.list_takes(p)
    check("first call reads the 6 records", takes.READS["records"] - before == 6, takes.READS["records"] - before)
    check("a record without its latent is not listed", "s99_000000ff" not in plans.records_by_id(p))
    before = takes.READS["records"]
    for _ in range(5):
        again = plans.records_by_id(p)
    check("calls without change read nothing", takes.READS["records"] == before, takes.READS["records"] - before)
    check("same content", sorted(again) == sorted(r["id"] for rs in first.values() for r in rs))

    put(p, 4, "s40_00000004", {"clip": 4, "studio": {"branch": "b2"}})              # a new clip folder
    put(p, 1, "s12_00000002", {"clip": 1, "studio": {"branch": "b2"}})              # a new take in a known one
    before = takes.READS["records"]
    known = plans.records_by_id(p)
    check("new takes seen", "s40_00000004" in known and "s12_00000002" in known, sorted(known))
    check("…only they are read", takes.READS["records"] - before == 2, takes.READS["records"] - before)

    meta = takes.clip_dir(p, 1) / "s10_00000000.json"
    time.sleep(0.01)
    meta.write_text(json.dumps({"clip": 1, "seed": 777, "studio": {"branch": "b1", "note": "rewritten"}}), encoding="utf-8")
    known = plans.records_by_id(p)
    check("a record rewritten in place is read again", known["s10_00000000"][1]["studio"].get("note") == "rewritten",
          known["s10_00000000"][1])

    (takes.clip_dir(p, 2) / "s21_00000001.json").unlink()
    (takes.clip_dir(p, 2) / "s21_00000001.safetensors").unlink()
    shutil.rmtree(takes.clip_dir(p, 3))
    known = plans.records_by_id(p)
    check("a deleted take and a deleted clip folder are gone",
          "s21_00000001" not in known and not any(i == 3 for i, _r in known.values()), sorted(known))

    (takes.clip_dir(p, 1) / "s11_00000001.mp4").write_bytes(b"v")
    listing = takes.listing(p)
    previews = {t["id"]: t["preview"] for c in listing["clips"] for t in c["takes"]}
    check("listing: preview of a take with its video", previews.get("s11_00000001") is not None, previews)
    check("listing: none without", previews.get("s12_00000002") is None, previews)

    plans.save(p, {"masters": {"b1": {"clips": [{"name": "a"}]}}})
    check("plans.json read", plans.load(p)["masters"]["b1"]["clips"][0]["name"] == "a")
    loaded = plans.load(p)
    loaded["masters"]["b1"]["clips"][0]["name"] = "changed by a caller"
    check("plans.load gives its own copy", plans.load(p)["masters"]["b1"]["clips"][0]["name"] == "a")
    plans.save(p, {"masters": {"b1": {"clips": [{"name": "b"}]}}})
    check("plans.json saved again: seen", plans.load(p)["masters"]["b1"]["clips"][0]["name"] == "b")
    (p / "project.json").write_text(json.dumps({"format": 8, "branches": [{"id": "b1", "name": "one"}]}), encoding="utf-8")
    check("project.json read", projects.read_meta(p)["branches"][0]["name"] == "one")
    time.sleep(0.01)
    (p / "project.json").write_text(json.dumps({"format": 8, "branches": [{"id": "b1", "name": "two"}, {"id": "b2", "name": "x"}]}),
                                    encoding="utf-8")
    check("project.json changed: seen", [b["name"] for b in projects.read_meta(p)["branches"]] == ["two", "x"])
finally:
    shutil.rmtree(root, ignore_errors=True)
print(f"{passed}/{total} passed")
sys.exit(0 if passed == total else 1)
