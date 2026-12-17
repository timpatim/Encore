"""Encore - the takes of a project, stored in the project folder.

    takes/clip_NNN/<take id>.safetensors  latent (H3 video and audio latents, MultiRef's format; a .pt written by the
                                    plugin up to 0.49 until it is converted, see latents.py)
    takes/clip_NNN/<take id>.json   signature written by the plugin, plus a "studio" part
    takes/clip_NNN/<take id>.mp4    preview
    selection.json                  the selected twig: the take chosen for clips 1..k, a chain of predecessors

The "studio" part of a signature records what Encore sent: the project files used for each reference (with
their SHA-256), the picture size, the models, the portion of plan the take was made with (studio.portion) and
the take before it in time (studio.predecessor). A take never changes once made: nothing makes it invalid.
"""
from __future__ import annotations

from .i18n import t as _t
import hashlib
import json
import os
import re
import threading
from pathlib import Path

TAKE_ID_RE = re.compile(r"^s\d+_[0-9a-f]{8}$")
_SHA_CACHE = {}
_CACHE_LOCK = threading.RLock()
_MAX_SHA_CACHE = 4096
_MAX_TEXT_CACHE = 512


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8"):
    """Writes ``text`` to ``path`` via a temporary sibling file and ``os.replace``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding=encoding)
    os.replace(tmp, path)
    key_path = str(path)
    with _CACHE_LOCK:
        for k in [k for k in _TEXTS if k[0] == key_path]:
            _TEXTS.pop(k, None)


def write_json_atomic(path: Path, data, *, indent=1, ensure_ascii=False, trailing_newline=False):
    """Serializes ``data`` as JSON and replaces ``path`` atomically."""
    text = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii)
    if trailing_newline:
        text += "\n"
    write_text_atomic(path, text)


def _cache_put(cache: dict, key, value, limit: int):
    if key in cache:
        del cache[key]
    elif len(cache) >= limit:
        cache.pop(next(iter(cache)))
    cache[key] = value


def file_sha(path: Path) -> str:
    """SHA-256 of a file (cached by path, size and date)."""
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    with _CACHE_LOCK:
        hit = _SHA_CACHE.get(key)
    if hit is not None:
        return hit
    sha = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha.update(chunk)
    digest = sha.hexdigest()
    with _CACHE_LOCK:
        _cache_put(_SHA_CACHE, key, digest, _MAX_SHA_CACHE)
    return digest


def clip_dir(project: Path, index: int) -> Path:
    return project / "takes" / f"clip_{int(index):03d}"


def take_files(project: Path, index: int, take_id: str):
    base = clip_dir(project, index) / take_id
    return base.with_suffix(".safetensors"), base.with_suffix(".json"), base.with_suffix(".mp4")


def _has_latent(meta: Path):
    return meta.with_suffix(".safetensors").is_file() or meta.with_suffix(".pt").is_file()


def latent_ok(project: Path, index: int, take_id: str):
    """The take's latent can be continued: it is in MultiRef's format (an old .pt not converted cannot)."""
    return take_files(project, index, take_id)[0].is_file()


def old_latents(project: Path):
    """The .pt latents written by the plugin (up to 0.49), to convert."""
    return sorted(p for p in (project / "takes").glob("clip_*/*.pt") if TAKE_ID_RE.match(p.stem)) if (project / "takes").is_dir() else []


def all_take_ids(project: Path):
    """[(clip index, take id)] of every take on disk."""
    out = []
    for folder in sorted((project / "takes").glob("clip_*")):
        if not folder.is_dir() or not folder.name[5:].isdigit():
            continue
        for meta in sorted(folder.glob("*.json")):
            if TAKE_ID_RE.match(meta.stem) and _has_latent(meta):
                out.append((int(folder.name[5:]), meta.stem))
    return out


# 0.63.4: the takes' records stay in memory; a call only lists the clip folders and reads again the records whose file
# changed (date or size), or appeared. A record written by Encore or by hand is seen at the next call.
_TAKES = {}            # project path -> {folder name: {take id: ((mtime_ns, size), record)}}
_FILES = {}            # project path -> {clip index: set of file names}, as found by the last call
_TAKES_LOCK = threading.Lock()
READS = {"records": 0}         # records read from disk (tests)
CHECK = os.environ.get("ENCORE_CACHE_CHECK") == "1"     # tests: a cached record changed by a caller is an error
_SNAPSHOTS = {}


def list_takes(project: Path, plan=None):
    """{clip index: [record with "id"]} of every take on disk (a record and its latent). plan: ignored (kept for the
    callers of earlier versions). The records are shared (cache): a caller copies one before changing it."""
    key = str(project)
    out, files_of = {}, {}
    try:
        folders = sorted((e for e in os.scandir(project / "takes") if e.name.startswith("clip_") and e.name[5:].isdigit()
                          and e.is_dir()), key=lambda e: e.name)
    except OSError:
        folders = []
    with _TAKES_LOCK:
        cache = _TAKES.setdefault(key, {})
        for gone in set(cache) - {f.name for f in folders}:
            del cache[gone]
        for folder in folders:
            try:
                entries = {e.name: e for e in os.scandir(folder.path)}
            except OSError:
                continue
            index = int(folder.name[5:])
            files_of[index] = set(entries)
            known = cache.setdefault(folder.name, {})
            seen, records = set(), []
            for name in sorted(entries):
                take_id = name[:-5]
                if not name.endswith(".json") or not TAKE_ID_RE.match(take_id) \
                        or (take_id + ".safetensors" not in entries and take_id + ".pt" not in entries):
                    continue
                try:
                    st = entries[name].stat()
                except OSError:
                    continue
                stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
                hit = known.get(take_id)
                if hit is None or hit[0] != stamp:
                    try:
                        record = json.loads(Path(entries[name].path).read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        known.pop(take_id, None)
                        continue
                    READS["records"] += 1
                    record["id"] = take_id
                    hit = known[take_id] = (stamp, record)
                    if CHECK:
                        _SNAPSHOTS[(key, take_id)] = json.dumps(record, sort_keys=True)
                elif CHECK and json.dumps(hit[1], sort_keys=True) != _SNAPSHOTS.get((key, take_id)):
                    raise RuntimeError(f"cached take record changed by a caller: {take_id}")
                seen.add(take_id)
                records.append(hit[1])
            for gone in set(known) - seen:
                del known[gone]
            out[index] = records
        _FILES[key] = files_of
    return out


_TEXTS = {}


def read_text_cached(path: Path, encoding="utf-8"):
    """0.63.4: the text of a small project file (plans.json, project.json), read again only when its date or size
    changed. Raises OSError like read_text."""
    st = os.stat(path)
    stamp, key = (st.st_mtime_ns, st.st_size, st.st_ino), (str(path), encoding)
    with _CACHE_LOCK:
        hit = _TEXTS.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    text = Path(path).read_text(encoding=encoding)
    with _CACHE_LOCK:
        _cache_put(_TEXTS, key, (stamp, text), _MAX_TEXT_CACHE)
    return text


def has_file(project: Path, index: int, name: str):
    """True when the clip folder had this file at the last list_takes (0.63.4: no stat per take)."""
    with _TAKES_LOCK:
        files = _FILES.get(str(project), {}).get(int(index))
        found = name in files if files is not None else None
    return found if found is not None else (clip_dir(project, index) / name).is_file()


def read_selection(project: Path):
    """{clip index: take id, "branch": branch id (optional)}."""
    try:
        data = json.loads((project / "selection.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {int(k): v for k, v in data.items() if v and k != "branch" and str(k).isdigit()}
    if data.get("branch"):
        out["branch"] = str(data["branch"])
    return out


def write_selection(project: Path, selection):
    path = project / "selection.json"
    data = {str(k): v for k, v in sorted((int(a), b) for a, b in selection.items() if b and a != "branch")}
    if selection.get("branch"):
        data = {"branch": selection["branch"], **data}
    write_json_atomic(path, data, indent=1, ensure_ascii=True)


def followers(known, take_id):
    """0.63: the takes that continue a take, then those that continue them… (each record's parent: the take it
    continues; a new scene has none, so it stops there): [(clip index, take id)] in clip order."""
    children = {}
    for tid, (index, record) in known.items():
        if record.get("parent"):
            children.setdefault(record["parent"], []).append((index, tid))
    out, todo = [], [take_id]
    while todo:
        for item in sorted(children.get(todo.pop(0), [])):
            out.append(item)
            todo.append(item[1])
    return sorted(out)


def _records_by_id(project: Path):
    return {r["id"]: (i, r) for i, records in list_takes(project).items() for r in records}


def predecessor(record):
    """The take before this one in time: the take it continues, or the one it was timed after (new scene)."""
    studio = (record or {}).get("studio") or {}
    return studio.get("predecessor") or (record or {}).get("parent")


def lone(record, known):
    """0.54.2: a take with no take before it: a new scene made alone, or one whose take before was deleted (only a
    new scene outlives the take before it: the takes that continue one go with it)."""
    pred = predecessor(record)
    return not pred or pred not in known


def listing(project: Path, names=None):
    """What the Takes screen shows: every take (with its record and preview), by clip, and the selection.
    names: {clip index: name} for the column headers (from the selected twig's plan); the clips listed go
    up to the last clip with a take or a name."""
    by_clip = list_takes(project)
    selection = read_selection(project)
    names = names or {}
    last = max([0] + [i for i, records in by_clip.items() if records] + [int(i) for i in names])
    clips = []
    for index in range(1, last + 1):
        items = []
        for record in sorted(by_clip.get(index, []), key=lambda r: r.get("saved_at", 0)):
            mp4 = record["id"] + ".mp4"
            preview = {"subfolder": f"takes/clip_{index:03d}", "filename": mp4} if has_file(project, index, mp4) else None
            items.append({"id": record["id"], "record": record, "preview": preview,
                          "predecessor": predecessor(record), "branch": take_branch(record, None)})
        clips.append({"index": index, "name": names.get(index) or f"clip_{index:03d}", "takes": items,
                      "selected": selection.get(index)})
    return {"project": project.name, "clips": clips, "selection_branch": selection.get("branch")}


def follows(take_id, record, prev_id, fits=None):
    """True when a take can come right after prev_id in a twig: it was made after it, or it is a new scene that
    fits there (fits: {take id: [take ids]}, plans.fits_map)."""
    return predecessor(record) == prev_id or prev_id in ((fits or {}).get(take_id) or ())


def select_chain(project: Path, plan_raw, index: int, take_id: str, branch=None, fits=None):
    """Choose a take: the selection becomes the twig through it. Its predecessors are chosen (at a new scene that
    fits after the take already chosen before it, that one stays); the takes chosen after it stay chosen when they
    follow it, the others are dropped. A take of another branch switches the selection to that branch.
    plan_raw: ignored (kept for the callers of earlier versions). fits: plans.fits_map."""
    known = _records_by_id(project)
    if take_id not in known or known[take_id][0] != index:
        raise ValueError(_t("takes.clip_has_no_take", index=index, take_id=take_id))
    old = read_selection(project)
    branch = branch or take_branch(known[take_id][1], old.get("branch"))
    same = old.get("branch") in (None, branch)
    selection = {"branch": branch} if branch else {}
    # before: the predecessors
    cur, i = take_id, index
    while cur and cur in known:
        selection[i] = cur
        prev = predecessor(known[cur][1])
        alt = old.get(i - 1) if same else None
        if alt and alt != prev and alt in known and follows(cur, known[cur][1], alt, fits):
            prev = alt
        cur, i = prev, i - 1
    if same and i >= 1 and (not cur or cur not in known):
        # 0.53.9: a new scene made before the clips ahead of it: the takes chosen before it stay chosen
        for k in range(1, i + 1):
            if old.get(k) in known:
                selection[k] = old[k]
    # after: kept while each one follows the one before
    i, prev = index + 1, take_id
    while same and old.get(i) in known and follows(old[i], known[old[i]][1], prev, fits):
        selection[i] = prev = old[i]
        i += 1
    if same:
        # 0.53.9: after a gap (or a take dropped), the portions that start again at a new scene made alone stay chosen
        last = i - 1
        for k in sorted(x for x in old if isinstance(x, int) and x > i):
            t = old[k]
            if t not in known or known[t][0] != k:
                break
            if k == last + 1:
                if not follows(t, known[t][1], prev, fits):
                    break
            elif not lone(known[t][1], known):
                break
            selection[k], prev, last = t, t, k
    write_selection(project, selection)
    return selection


def save_selection(project: Path, plan_raw, selection, fits=None, pending=None):
    """A selection given whole (the Takes screen): kept only as far as it is a chain from clip 1 (a new scene may
    follow any take it fits after: fits, plans.fits_map). pending: {take id: (clip, pseudo-record)} of the
    generations still waiting: the selection can go through a take not made yet."""
    known = dict(pending or {}, **_records_by_id(project))
    clean = {}
    if (selection or {}).get("branch"):
        clean["branch"] = str(selection["branch"])
    # 0.53.9: a selection may have gaps: after a clip without a take it goes on at a new scene made before the clips
    # ahead of it (a take without a predecessor); a take right after another one must follow it, as before
    picks = {}
    for k, v in (selection or {}).items():
        if str(k).isdigit() and v:
            picks[int(k)] = v
    prev, last = None, 0
    for index in sorted(picks):
        take_id = picks[index]
        if take_id not in known or known[take_id][0] != index:
            break
        record = known[take_id][1]
        if index == 1:
            ok = not predecessor(record)
        elif index == last + 1 and prev:
            ok = follows(take_id, record, prev, fits)
        else:
            ok = lone(record, known)
        if not ok:
            break
        clean[index] = prev = take_id
        last = index
    write_selection(project, clean)
    return clean


def leaf(selection):
    """(clip index, take id) of the last take of a selection, or (0, None)."""
    picked = sorted((k, v) for k, v in (selection or {}).items() if k != "branch" and v)
    return picked[-1] if picked else (0, None)


def ancestors(project: Path, plan_raw, index: int, take_id: str):
    """[(clip index, record)] from the given take up to the start of its scene (the takes it continues)."""
    known = _records_by_id(project)
    out = []
    while take_id:
        if take_id not in known:
            raise ValueError(_t("takes.take_of_clip_no_longer_exists", take_id=take_id, index=index))
        index, record = known[take_id]
        out.append((index, record))
        take_id = record.get("parent")
    return out


def take_branch(record, default):
    return (record.get("studio") or {}).get("branch") or default


def plan_video(plan):
    """The plan's video (start_video or edit_video, never both), or None. It is the project's video file."""
    for key in ("start_video", "edit_video"):
        if isinstance(plan.get(key), dict):
            return plan[key]
    return None


# --------------------------------------------------------------------------- 0.60: a take copied into another branch
def new_take_id(seed):
    """A take id like those ComfyUI's outputs get: s<seed>_<8 hex digits>."""
    import secrets
    try:
        seed = int(seed)
    except (TypeError, ValueError):
        seed = 0
    return f"s{abs(seed)}_{secrets.token_hex(4)}"


def copy_take(project: Path, index: int, take_id: str, branch_id: str, renamed: dict, line: bool | None = True,
              new_index: int | None = None, raw_start: int | None = None):
    """0.60 (branch duplication): a real copy of a take in another branch: new id, its own files (video, latent,
    record, its versions made larger), on the master line of that branch; the take before it is the copy of the one
    before (renamed: {old id: new id}), none when that one was not copied (a new scene then starts alone).
    studio.copy_of says where it comes from (shown only). Returns the new id."""
    import shutil
    dst_index = int(new_index) if new_index is not None else int(index)
    latent, meta, video = take_files(project, index, take_id)
    record = json.loads(meta.read_text(encoding="utf-8"))
    st = record.setdefault("studio", {})
    new_id = new_take_id(record.get("seed"))
    while take_files(project, dst_index, new_id)[1].exists():
        new_id = new_take_id(record.get("seed"))
    n_latent, n_meta, n_video = take_files(project, dst_index, new_id)
    n_meta.parent.mkdir(parents=True, exist_ok=True)
    for src, dst in ((latent, n_latent), (video, n_video)):
        if src.is_file():
            shutil.copy2(src, dst)
    record["clip"] = dst_index
    old_branch = st.get("branch")
    st["copy_of"] = {"take": take_id, "branch": old_branch}
    st["branch"] = branch_id
    if line is True:
        st["line"] = True
    elif line is False:           # 0.63: a copy under a retake (same branch): not on the master line
        st.pop("line", None)
    if raw_start is not None:
        st["raw_start"] = int(raw_start)
    pred = st.get("predecessor")
    st["predecessor"] = renamed.get(pred) if pred else None
    if not st["predecessor"]:
        st.pop("predecessor", None)
    if record.get("parent"):
        record["parent"] = renamed.get(record["parent"])
    st.pop("prompt_id", None)
    write_json_atomic(n_meta, record, indent=1)
    # its versions made larger (RelayVSR)
    from . import vsr
    for scale in vsr.SCALES:
        src = vsr.file_of(project, take_id, scale)
        if src.is_file():
            shutil.copy2(src, vsr.file_of(project, new_id, scale))
    # 0.61: its version with the faces refined (video, list of faces, detection videos)
    from . import faces
    for src in faces.files_of(project, take_id):
        shutil.copy2(src, src.with_name(new_id + src.name[len(take_id):]))
    return new_id

