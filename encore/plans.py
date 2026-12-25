"""Encore - the plans of a project: master plans, suites, and the plan of a twig (chantier A).

A take never changes once made: its record keeps the *portion* of plan it was made with (studio.portion) and
the take before it in time (studio.predecessor: the take it continues, or the one it was timed after for a new
scene). What can still change is stored here, in plans.json:

    {"masters": {branch id: plan},                         the plan of a branch before any take (« plan maître »)
     "suites":  {take id: {"after": k, "plan": plan}},     what comes after a take: clips k+1..N, header included
     "frozen":  {}}   (0.48 to 0.53.7; 0.53.8: what is frozen is read from the generations, see frozen_of)

The master line (0.48): the takes made from the master plan itself (studio.line), one per clip, in a row at the
top of the branch; they have no suite of their own, what follows them is the master plan. Once a branch has a take
or a generation waiting, its master plan is frozen: its clips 1..k and its subjects (with the files they use) do not
change any more; clips can be added at the end, and new subjects. A master clip the line generates is frozen too.

A plan has the form of a plan file (header + "clips"); a suite holds only the clips after its take. The plan of
a twig 1 → … → k (a chain of takes ending with the « leaf ») is never stored: the portions of the chain are read
from the records, then the suite of the leaf is added (plan_of). A generation sends such a composed plan to the
plugin; nothing else ever reads a plan file.

Used by the engine (launching, sending, assemblies) and the server (plan routes).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .i18n import t as _t
from . import plan_core, takes
from .projects import StudioError

FILE = "plans.json"
# the generations still waiting, when the caller gives none: {take id: (clip, pseudo-record)} of a project (set by
# the engine). A selection can go through a take not made yet (0.45).
PENDING = None


def _pending_of(path: Path):
    try:
        return PENDING(path.name) if PENDING else {}
    except Exception:   # noqa: BLE001 - no engine (tests of the module alone): no generation waiting
        return {}
# header keys a branch fixes with its first take (A1: only checked; the branch settings window comes in A2), and
# edit_video (but its instruction and its sound)
FROZEN_HEADER = ("mode", "start_video", "context_frames")


def _copy(value):
    return json.loads(json.dumps(value))


def bare_clips(clips):
    """0.52.3: the clips of a master plan without the 'defs' a generated clip carries (the subjects and files it was
    made with): a clip to generate takes the subjects of the master plan. A duplicated branch's master plan starts
    from a twig's plan, whose generated clips have them."""
    out = []
    for clip in clips or []:
        if isinstance(clip, dict) and "defs" in clip:
            clip = {k: v for k, v in clip.items() if k != "defs"}
        out.append(clip)
    return out


def load(path: Path):
    try:
        data = json.loads(takes.read_text_cached(path / FILE))
    except (OSError, ValueError):
        data = {}
    data.setdefault("masters", {})
    data.setdefault("suites", {})
    data.setdefault("frozen", {})
    return data


def save(path: Path, data):
    takes.write_json_atomic(path / FILE, data, indent=1)


def head(plan):
    """The plan without its clips."""
    return {k: _copy(v) for k, v in (plan or {}).items() if k != "clips"}


# --------------------------------------------------------------------------- portions
def portion_of(record):
    """The portion of plan of a take: {"clip": raw entry, with its 'defs' (subjects, files and edit instruction it
    was made with)}, or None."""
    return ((record or {}).get("studio") or {}).get("portion")


def predecessor_of(record):
    return ((record or {}).get("studio") or {}).get("predecessor") or (record or {}).get("parent")


def branch_of(record, default=None):
    return takes.take_branch(record or {}, default)


def locked_entry(portion, record):
    """The clip entry of a generated take, as it was made (its 'defs' hold the subjects, files and edit
    instruction it used), with the visible frames of the take (0.64: generated minus its context) and no seed (it
    is in the record)."""
    entry = _copy(portion["clip"])
    entry.pop("seed", None)
    if record and record.get("frames"):
        entry["frames"] = int(record["frames"]) - int(((record.get("studio") or {}).get("context")) or 0)
    return entry


# --------------------------------------------------------------------------- chains
def records_by_id(path: Path):
    """{take id: (clip index, record)} of every visible take of the project."""
    out = {}
    for index, records in takes.list_takes(path).items():
        for record in records:
            out[record["id"]] = (index, record)
    return out


def is_cut(index, record):
    """True for a take of a new scene (✂): it does not continue the frames of the take before it."""
    if int(index) <= 1:
        return False
    clip = (portion_of(record) or {}).get("clip") or {}
    if "continue" in clip:
        return not clip["continue"]
    return not (record or {}).get("parent")


def _start_end(record):
    raw = ((record or {}).get("studio") or {}).get("raw_start")
    frames = (record or {}).get("frames")
    if raw is None or frames is None:
        return None, None
    return int(raw), int(raw) + int(frames)


def cut_fits(header, record, prev_record):
    """A new-scene take fits after prev_record when it would start there at the same moment of the song or of
    the edited video (in free mode, without an edited video: always)."""
    if (header or {}).get("mode") == "free" and not (header or {}).get("edit_video"):
        return True
    start, _end = _start_end(record)
    _pstart, pend = _start_end(prev_record)
    if start is None or pend is None:
        return False
    return pend == start            # 0.64: a new scene starts right at the end of the clip before (no lead-in)


def fits_map(path: Path, known=None, pending=None):
    """{take id of a new scene: [take ids of the clip before, same branch, after which it fits]} (the take it
    was made after is not listed)."""
    known = records_by_id(path) if known is None else known
    every = dict(pending or {}, **known)
    masters = load(path)["masters"]
    by_clip = {}
    for take_id, (index, record) in every.items():
        by_clip.setdefault(index, []).append((take_id, record))
    out = {}
    for take_id, (index, record) in known.items():
        if not is_cut(index, record):
            continue
        branch = branch_of(record)
        header = masters.get(branch) or {}
        own = predecessor_of(record)
        ok = [pid for pid, prev in by_clip.get(index - 1, [])
              if pid != own and branch_of(prev) == branch and cut_fits(header, record, prev)]
        if ok:
            out[take_id] = ok
    return out


def selection_prefer(path: Path, branch_id):
    """Where a twig meets a new scene, it follows the selection (when it is in this branch)."""
    sel = takes.read_selection(path)
    return {k: v for k, v in sel.items() if k != "branch"} if sel.get("branch") in (None, branch_id) else {}


def chain(path: Path, leaf_id, known=None, pending=None, prefer=None, partial=False):
    """[(clip index, take id, record or None)] from clip 1 to the leaf, following the predecessors; at a new scene
    (✂), the take chosen in `prefer` ({clip index: take id}, the selection) for the clip before when the new scene
    fits after it (cut_fits). known: records_by_id(path) if already read. pending: {take id: (clip index,
    pseudo-record)} for generations still waiting (their take id is known at launch). Raises StudioError when a
    link is missing. partial (0.53.6): a new scene launched before the clips ahead of it have a take ends the chain there (it starts
    at that scene) instead of raising; plan_of composes the clips before it from the master plan.
    """
    known = records_by_id(path) if known is None else known
    pending = _pending_of(path) if pending is None else pending
    prefer = prefer or {}
    masters = None
    out, take_id, seen, jumped = [], leaf_id, set(), False
    while take_id:
        if take_id in seen:
            raise StudioError(_t("plans.chain_loop", take_id=take_id))
        seen.add(take_id)
        if take_id in known:
            index, record = known[take_id]
        elif take_id in pending:
            index, record = pending[take_id]
        else:
            raise StudioError(_t("plans.take_missing", take_id=take_id))
        if out and index != out[-1][0] - 1 and not jumped:
            raise StudioError(_t("plans.chain_broken", take_id=take_id))
        jumped = False
        out.append((index, take_id, record))
        nxt = predecessor_of(record)
        if nxt and nxt not in known and nxt not in pending and is_cut(index, record):
            nxt = None          # 0.54.2: a new scene whose take before was deleted: alone, like one made first
        alt = prefer.get(index - 1)
        if not nxt and index > 1:
            # 0.53.6: a new scene launched before the clip ahead of it had a take: it follows the take of that clip
            # chosen in `prefer` when it is in its branch, else the one of its branch's master line
            own_branch = branch_of(record)
            cand = alt if alt and (alt in known or alt in pending) and int((known.get(alt) or pending.get(alt))[0]) == index - 1 \
                and branch_of((known.get(alt) or pending.get(alt))[1]) == own_branch else None
            if not cand:
                cand = line_of(path, own_branch, known, pending).get(index - 1)
            if not cand:
                if partial:
                    # 0.53.9: across the gap, the twig goes on with the take chosen before it (the selection)
                    back = [k for k, v in prefer.items() if isinstance(k, int) and k < index - 1 and v
                            and (v in known or v in pending) and int((known.get(v) or pending.get(v))[0]) == k
                            and branch_of((known.get(v) or pending.get(v))[1]) == own_branch]
                    if not back:
                        break
                    take_id, jumped = prefer[max(back)], True
                    continue
                raise StudioError(_t("plans.clip_before_missing", index=index - 1), code="clip_before_missing")
            take_id = cand
            continue
        if alt and alt != nxt and is_cut(index, record) and (alt in known or alt in pending):
            masters = load(path)["masters"] if masters is None else masters
            prev = (known.get(alt) or pending.get(alt))[1]
            if branch_of(prev) == branch_of(record) and cut_fits(masters.get(branch_of(record)) or {}, record, prev):
                nxt = alt
        take_id = nxt
    out.reverse()
    # 0.63.5: a new scene whose take before was deleted starts the chain too (alone, as in the walk above)
    first_pred = predecessor_of(out[0][2]) if out else None
    if out and out[0][0] != 1 and not (partial and is_cut(out[0][0], out[0][2])
                                       and (not first_pred or (first_pred not in known and first_pred not in pending))):
        raise StudioError(_t("plans.chain_broken", take_id=out[0][1]))
    return out


def gaps_of(links):
    """0.53.9: the clips without a take in a partial chain ([(index, take id, record)]), before its last clip."""
    have = {i for i, _t, _r in links}
    last = max(have) if have else 0
    return [i for i in range(1, last + 1) if i not in have]


# --------------------------------------------------------------------------- the master line, the frozen master
def is_line(record):
    return bool(((record or {}).get("studio") or {}).get("line"))


def line_of(path: Path, branch_id, known=None, pending=None):
    """{clip index: take id} of the master line of a branch: its takes made from the master plan (generations
    waiting included; 0.60: the takes copied into a duplicated branch too), the oldest one when there are several."""
    known = records_by_id(path) if known is None else known
    pending = _pending_of(path) if pending is None else pending
    out = {}
    found = [(index, record.get("saved_at") or 0, take_id) for take_id, (index, record) in known.items()
             if is_line(record) and branch_of(record) == branch_id]
    found += [(index, float("inf"), take_id) for take_id, (index, record) in pending.items()
              if is_line(record) and branch_of(record) == branch_id and take_id not in known]
    for index, _at, take_id in sorted(found):
        out.setdefault(int(index), take_id)
    return out


def line_end(line):
    """The last clip of a master line, from clip 1 without a gap (0: nothing generated yet)."""
    k = 0
    while (k + 1) in line:
        k += 1
    return k


def has_own_takes(path: Path, branch_id, known=None, pending=None):
    """True when a branch has a take or a generation waiting."""
    known = records_by_id(path) if known is None else known
    pending = _pending_of(path) if pending is None else pending
    return (any(branch_of(r) == branch_id for _t, (_i, r) in known.items())
            or any(branch_of(r) == branch_id for _t, (_i, r) in pending.items()))


def frozen_of(path: Path, branch_id, known=None, pending=None):
    """What of a branch's master plan no longer changes, or None while the branch has no take of its own and no
    generation waiting: {"clips": k, "launched": [indices], "subjects": [names]}.
    0.53.6: only the clips launched on the master line are frozen (a take, or a generation waiting or running), not
    the whole plan; k is the last of them. The clips before k that were not launched stay editable, but nothing is
    inserted, removed or moved before k (the launched clips keep their place), and in a timed plan (music video,
    edited video) their length and link stay (the launched clips keep their moment). The subjects stay frozen from
    the first generation of the branch: it is the contract of the branch."""
    known = records_by_id(path) if known is None else known
    pending = _pending_of(path) if pending is None else pending
    draft_clips = []
    try:
        meta = json.loads((path / "project.json").read_text(encoding="utf-8")) if (path / "project.json").is_file() else {}
        br = next((b for b in meta.get("branches") or [] if b.get("id") == branch_id), None)
        du_takes = ((br or {}).get("draft_upscale") or {}).get("takes") or {}
        draft_clips = sorted(int(k) for k in du_takes if str(k).isdigit())
    except (OSError, ValueError):
        draft_clips = []
    if not has_own_takes(path, branch_id, known, pending) and not draft_clips:
        return None
    launched = sorted(set(line_of(path, branch_id, known, pending)) | set(draft_clips))
    subs = set(used_subjects(path, branch_id, known, pending))
    if draft_clips:
        master_plan = load(path)["masters"].get(branch_id) or {}
        m_clips = master_plan.get("clips") or []
        m_subs = set((master_plan.get("subjects") or {}).keys())
        for i in draft_clips:
            if 0 < i <= len(m_clips):
                text = " ".join(str(v or "") for v in (m_clips[i - 1].get("description"), m_clips[i - 1].get("prompt_override")))
                for s in m_subs:
                    if f"@{s}" in text:
                        subs.add(s)
                for ln in m_clips[i - 1].get("lines") or []:
                    sp = (ln or {}).get("speaker")
                    if sp in m_subs:
                        subs.add(sp)
    return {"clips": max(launched) if launched else 0, "launched": launched,
            "subjects": sorted(subs)}


def used_subjects(path: Path, branch_id, known=None, pending=None):
    """0.53.8: the subjects of a branch's master plan that a generation used: those of its own takes and of its
    generations waiting or running (each one keeps the names it used). The others stay free. A take that does not
    say (made before the subjects were recorded) holds them all."""
    known = records_by_id(path) if known is None else known
    pending = _pending_of(path) if pending is None else pending
    names = set(((load(path)["masters"].get(branch_id) or {}).get("subjects") or {}).keys())
    used = set()
    for take_id, (_index, record) in list(known.items()) + list(pending.items()):
        if branch_of(record) != branch_id or ((record.get("studio") or {}).get("copy_of")):
            continue        # 0.60: a take copied into a duplicated branch keeps the subjects it was made with
        defs = (((portion_of(record) or {}).get("clip") or {}).get("defs") or {})
        if "subjects" not in defs:
            return sorted(names)
        used |= set(defs.get("subjects") or [])
    return sorted(used & names)


def timed(plan):
    """0.53.6: a plan whose clips have a moment (music video, edited video): lengths before a clip place it."""
    plan = plan or {}
    return plan.get("mode") == "music_video" or isinstance(plan.get("edit_video"), dict)


def locked_timing_clips(plan, frozen):
    """0.69: 1-based indices of non-launched clips before frozen['clips'] whose length/link must stay fixed so
    later launched clips keep their moment. In edit_video mode, a clip before an explicitly anchored (edit_start)
    launched clip stays free to resize/move."""
    if not frozen or not timed(plan):
        return set()
    k = int(frozen.get("clips") or 0)
    launched = set(frozen.get("launched") or range(1, k + 1))
    if (plan or {}).get("mode") == "music_video":
        return {i for i in range(1, k) if i not in launched}
    clips = (plan or {}).get("clips") or []
    lock = set()
    for i in range(1, min(k, len(clips))):
        if i in launched:
            continue
        for j in sorted(launched):
            if j <= i or j > len(clips):
                continue
            cj = clips[j - 1] or {}
            if cj.get("edit") is False:
                continue
            anchored = any(isinstance((clips[m - 1] or {}).get("edit_start"), (int, float))
                           and not isinstance((clips[m - 1] or {}).get("edit_start"), bool)
                           for m in range(i + 1, j + 1))
            if not anchored:
                lock.add(i)
                break
    return lock


def freeze(path: Path, branch_id, index=None, subjects=(), known=None, pending=None):
    """0.53.8: nothing to write: what a generation freezes is read from the generations themselves (frozen_of:
    the clips launched on the master line, the subjects the takes and the generations waiting used). The record
    of the frozen parts kept by older versions is dropped."""
    data = load(path)
    if branch_id in data["frozen"]:
        del data["frozen"][branch_id]
        save(path, data)


def _frozen_files(plan, item):
    """The file labels the frozen part of a master plan uses: pictures and voices of its frozen subjects, anchors
    of its frozen clips, the edited video."""
    out = set()
    subjects = plan.get("subjects") or {}
    for name in item["subjects"]:
        subject = subjects.get(name) or {}
        out.update(p.get("file") for p in subject.get("pictures") or [] if isinstance(p, dict))
        if subject.get("voice"):
            out.add(subject["voice"])
    clips = plan.get("clips") or []
    for clip in [clips[i - 1] for i in item.get("launched", range(1, int(item.get("clips") or 0) + 1)) if 0 < i <= len(clips)]:
        anchors = (clip or {}).get("anchors") or {}
        out.update(x for x in (anchors.get("first"), anchors.get("last")) if x)
        out.update(k.get("file") for k in anchors.get("keyframes") or [] if isinstance(k, dict))
    for key in ("edit_video", "start_video"):
        if isinstance(plan.get(key), dict) and plan[key].get("ref"):
            out.add(plan[key]["ref"])
    out.discard(None)
    return out


def master_frozen_problems(path: Path, branch_id, new_plan):
    """What a new master plan changes in the frozen part of the old one ([] when nothing, or not frozen)."""
    item = frozen_of(path, branch_id)
    if not item:
        return []
    old = load(path)["masters"].get(branch_id) or {}
    old_clips, new_clips = old.get("clips") or [], new_plan.get("clips") or []
    problems = []
    k = min(item["clips"], len(old_clips))
    old_clips, new_clips = bare_clips(old_clips), bare_clips(new_clips)
    launched = [i for i in item.get("launched", range(1, k + 1)) if i <= k]
    if len(new_clips) < k or any(_copy(new_clips[i - 1]) != _copy(old_clips[i - 1]) for i in launched):
        problems.append(_t("plans.frozen_clips_launched", clips=", ".join(map(str, launched)) or str(k)))
    elif timed(old):
        # 0.53.6 / 0.69: only free clips whose timing would shift a later launched clip keep their length/link
        locked_t = locked_timing_clips(old, item)
        moved = [i for i in sorted(locked_t)
                 if any((new_clips[i - 1] or {}).get(f) != (old_clips[i - 1] or {}).get(f)
                        for f in ("frames", "continue", "edit", "edit_start"))]
        if moved:
            problems.append(_t("plans.frozen_lengths", clips=", ".join(map(str, moved)), k=k))
    old_subjects, new_subjects = old.get("subjects") or {}, new_plan.get("subjects") or {}
    changed = [n for n in item["subjects"] if n in old_subjects and _copy(new_subjects.get(n)) != _copy(old_subjects[n])]
    if changed:
        problems.append(_t("plans.frozen_subjects", names=", ".join("@" + n for n in changed)))
    old_files, new_files = old.get("files") or {}, new_plan.get("files") or {}
    def filled(f):         # a file declared without its path (an imported plan) may get one: that changes nothing made
        o, n = old_files[f] or {}, new_files.get(f) or {}
        return not o.get("file") and n.get("file") and {k: v for k, v in n.items() if k != "file"} == {k: v for k, v in o.items() if k != "file"}
    files = [f for f in sorted(_frozen_files(old, item)) if f in old_files and _copy(new_files.get(f)) != _copy(old_files[f]) and not filled(f)]
    if files:
        problems.append(_t("plans.frozen_files", names=", ".join(files)))
    return problems


# --------------------------------------------------------------------------- plans
def master(path: Path, branch_id):
    plan = load(path)["masters"].get(branch_id)
    return _copy(plan) if plan else None


def set_master(path: Path, branch_id, plan):
    data = load(path)
    plan = _copy(plan)
    plan["clips"] = bare_clips(plan.get("clips") or [])
    data["masters"][branch_id] = plan
    save(path, data)


def suite(path: Path, take_id):
    item = load(path)["suites"].get(take_id)
    return _copy(item) if item else None


def set_suite(path: Path, take_id, after: int, plan):
    data = load(path)
    data["suites"][take_id] = {"after": int(after), "plan": _copy(plan)}
    save(path, data)


def copy_suites(path: Path, renamed):
    """0.60: the takes copied into a duplicated branch keep the plan after them (renamed: {old id: new id})."""
    data = load(path)
    for old, new in renamed.items():
        if old in data["suites"]:
            data["suites"][new] = _copy(data["suites"][old])
    save(path, data)


def drop_suites(path: Path, take_ids):
    data = load(path)
    for take_id in take_ids:
        data["suites"].pop(take_id, None)
    save(path, data)


def plan_of(path: Path, branch_id, leaf_id=None, known=None, pending=None, project_name=None, prefer=None):
    """The plan of a twig: {"plan": raw plan (header of the leaf's suite, portions of the chain, then the
    suite), "locked": k (clips 1..k generated, read-only), "chain": [take ids], "takes": {index: take id}}.
    Without a leaf: the master plan of the branch (nothing locked). prefer: see chain (default: the selection)."""
    data = load(path)
    if not leaf_id:
        plan = _copy(data["masters"].get(branch_id) or {})
        if not plan:
            raise StudioError(_t("plans.no_master", branch_id=branch_id))
        plan.setdefault("clips", [])
        if project_name:
            plan["project"] = project_name
        plan["clips"] = bare_clips(plan["clips"])
        frozen = frozen_of(path, branch_id, known, pending)
        out = {"plan": plan, "locked": 0, "chain": [], "takes": {}}
        if frozen:
            # a frozen master plan: its clips launched on the master line are read-only (with their take); 0.53.6:
            # those before the last one that were not launched stay editable ("free")
            out["locked"] = max(out["locked"], min(frozen["clips"], len(plan["clips"])))
            out["takes"] = line_of(path, branch_id, known, pending)
            out["frozen"] = frozen
        launched = set(frozen["launched"]) if frozen else set()
        free = [i for i in range(1, out["locked"] + 1) if i not in launched] if frozen else []
        if free:
            # 0.49: the clips left free stay editable like any clip of a master plan (until the master line freezes
            # them); only their length and link are locked (lock_length)
            out["free"] = sorted(free)
        return out
    links = chain(path, leaf_id, known, pending, selection_prefer(path, branch_id) if prefer is None else prefer,
                  partial=True)
    # 0.53.6/0.53.9: a twig with clips that have no take yet (before a new scene launched early): those clips come
    # from the master plan of its branch, read-only here, without a take (chain: None)
    by = {i: (t, r) for i, t, r in links}
    gaps = gaps_of(links)
    master_clips = _copy((data["masters"].get(branch_of(links[-1][2]) if links else branch_id) or {}).get("clips") or [])
    if gaps and len(master_clips) < max(gaps):
        raise StudioError(_t("plans.clip_before_missing", index=max(gaps)), code="clip_before_missing")
    last = links[-1][0] if links else 0
    item = data["suites"].get(leaf_id)
    if item is None:
        # a take without a suite (made before its suite was written): the master after its clip
        base = _copy(data["masters"].get(branch_id) or {"clips": []})
        item = {"after": last, "plan": dict(base, clips=(base.get("clips") or [])[last:])}
    plan = head(item["plan"])
    clips = []
    for index in range(1, last + 1):
        if index not in by:
            clips += bare_clips([master_clips[index - 1]])
            continue
        _take_id, record = by[index]
        portion = portion_of(record)
        if not portion:
            raise StudioError(_t("plans.take_without_portion", take_id=_take_id))
        clips.append(locked_entry(portion, record))
    clips += _copy(item["plan"].get("clips") or [])
    plan["clips"] = clips
    if project_name:
        plan["project"] = project_name
    return {"plan": plan, "locked": last, "chain": [by[i][0] if i in by else None for i in range(1, last + 1)],
            "takes": {i: t for i, t, _r in links}, **({"gaps": gaps} if gaps else {})}


def suite_from(plan, locked: int):
    """The editable part of a twig's plan: header + clips after the locked ones."""
    out = head(plan)
    out["clips"] = _copy((plan.get("clips") or [])[locked:])
    return out


def save_twig_plan(path: Path, branch_id, leaf_id, plan, known=None):
    """Saves what can change in the plan of a twig (or the master plan without a leaf). The clips 1..k of a
    twig are the portions of its takes: they are not stored again."""
    if not isinstance(plan, dict) or not isinstance(plan.get("clips"), list):
        raise StudioError(_t("projects.the_plan_must_be_a_json"))
    if not leaf_id:
        set_master(path, branch_id, plan)
        return 0
    links = chain(path, leaf_id, known, prefer=selection_prefer(path, branch_id), partial=True)
    locked = links[-1][0] if links else 0
    set_suite(path, leaf_id, locked, suite_from(plan, locked))
    return locked


def frozen_problems(path: Path, branch_id, new_plan, has_takes: bool):
    """Header changes a branch with takes refuses (A1: mode, start video, context; the edited video except its
    instruction)."""
    if not has_takes:
        return []
    old = load(path)["masters"].get(branch_id) or {}
    # what only the assembly uses stays free: the start video in the final video or not, the edited video's sound
    loose = {"start_video": ("in_assembly",), "edit_video": ("instruction", "sound")}
    strip = lambda key, v: {k: x for k, x in v.items() if k not in loose.get(key, ())} if isinstance(v, dict) else v  # noqa: E731
    problems = []
    for key in FROZEN_HEADER + ("edit_video",):
        if _copy(strip(key, old.get(key))) != _copy(strip(key, new_plan.get(key))):
            problems.append(key)
    return problems
