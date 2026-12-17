"""Encore - interactive plan merge (new branch) and clip import into « new take ».

Pure domain logic for:
  1. Analyzing differences between a branch's current plan/takes and an imported plan file,
     including clip splits (1 -> N), insertions, deletions, label mismatches, continuity cascade
     checks (↪ vs ✂), per-interval musical timing constraints, and subject conflict detection.
  2. Applying a validated merge into a new branch, copying all compatible takes with clip index
     remapping, updated raw_start positions, and automatic subject/file renaming on conflicts.
  3. Extracting a matching clip (by name or manual pick) from a plan file for « new take ».
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

from . import plan_core, plans, previews, projects, takes
from .i18n import t as _t
from .projects import StudioError

_MENTION_SUB_RE = re.compile(r"(?<![\w@])@([^\W_](?:[\w-]*\w)?)")


def _copy(value):
    return json.loads(json.dumps(value))


def _clip_label(clip, index: int) -> str:
    return str((clip or {}).get("name") or f"clip_{index:03d}")


def _subject_equal(a: dict, b: dict) -> bool:
    norm = lambda s: {  # noqa: E731
        "kind": (s or {}).get("kind", "person"),
        "description": str((s or {}).get("description") or "").strip(),
        "pictures": (s or {}).get("pictures") or [],
        "voice": (s or {}).get("voice"),
        "note": str((s or {}).get("note") or "").strip(),
    }
    return norm(a) == norm(b)


def _file_equal(a: dict, b: dict) -> bool:
    norm = lambda f: {k: v for k, v in (f or {}).items() if k != "note"}  # noqa: E731
    return norm(a) == norm(b)


def _rewrite_subject_in_clip(clip: dict, old_name: str, new_name: str):
    pat = re.compile(rf"(?<![\w@])@{re.escape(old_name)}(?![\w-])")
    for key in ("summary", "description", "soundscape", "music", "prompt_override"):
        if isinstance(clip.get(key), str) and clip[key]:
            clip[key] = pat.sub(f"@{new_name}", clip[key])
    for item in clip.get("subjects") or []:
        if isinstance(item, dict) and item.get("name") == old_name:
            item["name"] = new_name
            if isinstance(item.get("note"), str) and item["note"]:
                item["note"] = pat.sub(f"@{new_name}", item["note"])
    for line in clip.get("dialogue") or []:
        if isinstance(line, dict) and line.get("speaker") == old_name:
            line["speaker"] = new_name


def _rewrite_file_in_clip(clip: dict, old_file: str, new_file: str):
    anchors = clip.get("anchors")
    if isinstance(anchors, dict):
        for k in ("first", "last"):
            if anchors.get(k) == old_file:
                anchors[k] = new_file
        for kf in anchors.get("keyframes") or []:
            if isinstance(kf, dict) and kf.get("file") == old_file:
                kf["file"] = new_file


def _rewrite_file_in_subject(sub: dict, old_file: str, new_file: str):
    for pic in sub.get("pictures") or []:
        if isinstance(pic, dict) and pic.get("file") == old_file:
            pic["file"] = new_file
    if sub.get("voice") == old_file:
        sub["voice"] = new_file


def _alloc_name(base: str, taken: set) -> str:
    n = 2
    cand = f"{base}_{n}"
    while cand in taken:
        n += 1
        cand = f"{base}_{n}"
    taken.add(cand)
    return cand


def _branch_takes_by_clip(path: Path, branch_id: str, clip_count: int):
    by_clip = {i: [] for i in range(1, clip_count + 1)}
    for idx, records in takes.list_takes(path).items():
        if idx not in by_clip:
            continue
        for r in sorted(records, key=lambda x: x.get("saved_at") or 0):
            if plans.branch_of(r) != branch_id:
                continue
            st = r.get("studio") or {}
            mp4 = takes.take_files(path, idx, r["id"])[2]
            by_clip[idx].append({
                "id": r["id"],
                "clip": idx,
                "seed": r.get("seed"),
                "saved_at": r.get("saved_at") or 0,
                "frames": r.get("frames"),
                "context": int(st.get("context") or 0),
                "parent": r.get("parent"),
                "predecessor": takes.predecessor(r),
                "is_cut": plans.is_cut(idx, r),
                "line": bool(st.get("line")),
                "has_preview": mp4.is_file(),
                "record": r,
            })
    return by_clip


def _auto_blocks(old_clips: list, new_clips: list):
    old_names = [_clip_label(c, i + 1) for i, c in enumerate(old_clips)]
    new_names = [_clip_label(c, i + 1) for i, c in enumerate(new_clips)]
    sm = difflib.SequenceMatcher(None, old_names, new_names, autojunk=False)
    blocks = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for oi, ni in zip(range(i1 + 1, i2 + 1), range(j1 + 1, j2 + 1)):
                same = plans.bare_clips([old_clips[oi - 1]])[0] == plans.bare_clips([new_clips[ni - 1]])[0]
                blocks.append({"old": [oi], "new": [ni], "kind": "same" if same else "modified", "label_mismatch": False})
        elif tag == "replace":
            o_list = list(range(i1 + 1, i2 + 1))
            n_list = list(range(j1 + 1, j2 + 1))
            if len(o_list) == 1 and len(n_list) > 1:
                blocks.append({"old": o_list, "new": n_list, "kind": "split", "label_mismatch": False})
            elif len(o_list) == 1 and len(n_list) == 1:
                blocks.append({"old": o_list, "new": n_list, "kind": "mismatch", "label_mismatch": True})
            else:
                blocks.append({"old": o_list, "new": n_list, "kind": "replace", "label_mismatch": True})
        elif tag == "delete":
            for oi in range(i1 + 1, i2 + 1):
                blocks.append({"old": [oi], "new": [], "kind": "delete", "label_mismatch": False})
        elif tag == "insert":
            for ni in range(j1 + 1, j2 + 1):
                blocks.append({"old": [], "new": [ni], "kind": "insert", "label_mismatch": False})
    return blocks


def _song_duration(path: Path, branch: dict, new_plan: dict):
    song_rel = branch.get("song") or ""
    if song_rel:
        try:
            f = projects.safe_join(path, song_rel)
            if f.is_file():
                d = previews.duration_of(f, projects.CONFIG)
                if d:
                    return float(d)
        except (OSError, StudioError):
            pass
    dur = (new_plan.get("song") or {}).get("duration_seconds")
    return float(dur) if isinstance(dur, (int, float)) else None


def analyze(root, name: str, branch_id: str, data: bytes, filename: str = "plan.json"):
    """Analyzes merging ``filename`` into a new branch derived from ``branch_id``."""
    path = projects.project_dir(root, name)
    meta = projects.read_meta(path)
    branch = projects.find_branch(meta["branches"], branch_id)
    old_plan = plans.master(path, branch_id)
    if not old_plan:
        raise StudioError(_t("plans.no_master", branch_id=branch_id))
    new_plan = projects.read_plan_file(data, filename)
    old_mode, new_mode = plan_core.plan_mode(old_plan), plan_core.plan_mode(new_plan)
    if old_mode != new_mode:
        raise StudioError(_t("merge.mode_mismatch", old=old_mode, new=new_mode))
    if bool(old_plan.get("edit_video")) != bool(new_plan.get("edit_video")):
        raise StudioError(_t("merge.edit_mismatch"))

    old_clips = old_plan.get("clips") or []
    new_clips = new_plan.get("clips") or []
    takes_by_clip = _branch_takes_by_clip(path, branch_id, len(old_clips))
    sel = takes.read_selection(path)
    sel_branch = sel.get("branch") == branch_id

    old_summary = []
    for i, clip in enumerate(old_clips, start=1):
        tlist = takes_by_clip[i]
        pub_takes = [
            {k: t[k] for k in ("id", "seed", "frames", "context", "parent", "is_cut", "line", "has_preview")}
            for t in tlist
        ]
        selected_id = sel.get(i) if sel_branch else None
        old_summary.append({
            "index": i,
            "name": _clip_label(clip, i),
            "frames": int(clip.get("frames") or 0),
            "continue": bool(clip.get("continue")) and i > 1,
            "summary": str(clip.get("summary") or ""),
            "description": str(clip.get("description") or ""),
            "soundscape": str(clip.get("soundscape") or ""),
            "music": str(clip.get("music") or ""),
            "takes": pub_takes,
            "selected_take": selected_id or (pub_takes[0]["id"] if pub_takes else None),
            "subjects": sorted(plan_core.mentioned_subjects(clip)),
        })

    new_summary = [
        {
            "index": j,
            "name": _clip_label(clip, j),
            "frames": int(clip.get("frames") or 0),
            "continue": bool(clip.get("continue")) and j > 1,
            "summary": str(clip.get("summary") or ""),
            "description": str(clip.get("description") or ""),
            "soundscape": str(clip.get("soundscape") or ""),
            "music": str(clip.get("music") or ""),
            "subjects": sorted(plan_core.mentioned_subjects(clip)),
        }
        for j, clip in enumerate(new_clips, start=1)
    ]

    blocks = _auto_blocks(old_clips, new_clips)
    # Default decisions: keep takes where 1-to-1 matched (and continuity chain holds) & has takes
    old_keep = {}
    for b in blocks:
        if len(b["old"]) == 1 and len(b["new"]) == 1 and not b["label_mismatch"]:
            oi = b["old"][0]
            if takes_by_clip[oi]:
                can_cont = oi == 1 or not old_summary[oi - 1]["continue"] or bool(old_keep.get(oi - 1))
                if can_cont:
                    old_keep[str(oi)] = True

    return {
        "branch": {"id": branch["id"], "name": branch["name"], "color": branch.get("color")},
        "filename": filename,
        "mode": old_mode,
        "timed": plans.timed(old_plan),
        "song_duration": _song_duration(path, branch, new_plan),
        "old_clips": old_summary,
        "new_clips": new_summary,
        "blocks": blocks,
        "default_old_keep": old_keep,
        "old_plan": old_plan,
        "new_plan": new_plan,
    }


def _collect_kept_subjects(old_plan: dict, old_indices: set, takes_by_clip: dict) -> set:
    used = set()
    old_clips = old_plan.get("clips") or []
    for oi in old_indices:
        if not (1 <= oi <= len(old_clips)):
            continue
        clip = old_clips[oi - 1]
        used.update(plan_core.mentioned_subjects(clip))
        for item in clip.get("subjects") or []:
            if isinstance(item, dict) and item.get("name"):
                used.add(item["name"])
        for t in takes_by_clip.get(oi) or []:
            defs = (((t.get("record") or {}).get("studio") or {}).get("portion") or {}).get("clip", {}).get("defs") or {}
            used.update((defs.get("subjects") or {}).keys())
    return used


def _resolve_subjects_and_files(old_plan: dict, new_plan: dict, merged_clips: list, clip_source: dict,
                                kept_indices: set, takes_by_clip: dict, keep_media: bool):
    new_base = projects.keep_media(new_plan, old_plan)[0] if keep_media else _copy(new_plan)
    old_subjects = _copy(old_plan.get("subjects") or {})
    new_subjects = _copy(new_base.get("subjects") or {})
    old_files = _copy(old_plan.get("files") or {})
    new_files = _copy(new_base.get("files") or {})

    old_text_indices = set(kept_indices)
    for src_val in clip_source.values():
        if str(src_val).startswith("old:") and str(src_val)[4:].isdigit():
            old_text_indices.add(int(str(src_val)[4:]))
    kept_subjects = _collect_kept_subjects(old_plan, old_text_indices, takes_by_clip)
    merged_subjects = {}
    merged_files = {}
    kept_file_labels = set()

    for sname in sorted(kept_subjects):
        if sname in old_subjects:
            merged_subjects[sname] = _copy(old_subjects[sname])
            for pic in merged_subjects[sname].get("pictures") or []:
                if isinstance(pic, dict) and pic.get("file"):
                    kept_file_labels.add(pic["file"])
            if merged_subjects[sname].get("voice"):
                kept_file_labels.add(merged_subjects[sname]["voice"])
    for oi in old_text_indices:
        if not (1 <= oi <= len(old_plan.get("clips") or [])):
            continue
        anchors = (old_plan.get("clips") or [])[oi - 1].get("anchors") or {}
        for k in ("first", "last"):
            if anchors.get(k):
                kept_file_labels.add(anchors[k])
        for kf in anchors.get("keyframes") or []:
            if isinstance(kf, dict) and kf.get("file"):
                kept_file_labels.add(kf["file"])
    for key in ("start_video", "edit_video"):
        if isinstance(old_plan.get(key), dict) and old_plan[key].get("ref"):
            kept_file_labels.add(old_plan[key]["ref"])

    for flabel in sorted(kept_file_labels):
        if flabel in old_files:
            merged_files[flabel] = _copy(old_files[flabel])

    taken_subjects = set(merged_subjects) | set(new_subjects)
    taken_files = set(merged_files) | set(new_files)
    renamed_subjects = {}
    renamed_files = {}

    # For subjects referenced by new/replaced clips: rename only if in kept_subjects AND definition differs
    new_clip_indices = [ni for ni in range(1, len(merged_clips) + 1) if not str(clip_source.get(str(ni), "new")).startswith("old:")]
    for ni in new_clip_indices:
        c = merged_clips[ni - 1]
        needed_subs = sorted(plan_core.mentioned_subjects(c))
        for sname in needed_subs:
            if sname not in new_subjects:
                continue
            if sname in merged_subjects and not _subject_equal(merged_subjects[sname], new_subjects[sname]):
                if sname not in renamed_subjects:
                    renamed_subjects[sname] = _alloc_name(sname, taken_subjects)
                target_sub = renamed_subjects[sname]
                _rewrite_subject_in_clip(c, sname, target_sub)
            else:
                target_sub = sname
            if target_sub not in merged_subjects:
                sub_def = _copy(new_subjects[sname])
                # Check files of this subject for label conflicts
                sub_files = [p.get("file") for p in sub_def.get("pictures") or [] if isinstance(p, dict) and p.get("file")]
                if sub_def.get("voice"):
                    sub_files.append(sub_def["voice"])
                for flabel in sub_files:
                    if flabel not in new_files:
                        continue
                    if flabel in merged_files and not _file_equal(merged_files[flabel], new_files[flabel]):
                        if flabel not in renamed_files:
                            renamed_files[flabel] = _alloc_name(flabel, taken_files)
                        tfile = renamed_files[flabel]
                        _rewrite_file_in_subject(sub_def, flabel, tfile)
                    else:
                        tfile = flabel
                    if tfile not in merged_files:
                        merged_files[tfile] = _copy(new_files[flabel])
                merged_subjects[target_sub] = sub_def

        # Check anchor files of new clip
        anchors = c.get("anchors") or {}
        anchor_files = [anchors.get("first"), anchors.get("last")] + [
            k.get("file") for k in anchors.get("keyframes") or [] if isinstance(k, dict)
        ]
        for flabel in [f for f in anchor_files if f]:
            if flabel not in new_files:
                continue
            if flabel in merged_files and not _file_equal(merged_files[flabel], new_files[flabel]):
                if flabel not in renamed_files:
                    renamed_files[flabel] = _alloc_name(flabel, taken_files)
                tfile = renamed_files[flabel]
                _rewrite_file_in_clip(c, flabel, tfile)
            else:
                tfile = flabel
            if tfile not in merged_files:
                merged_files[tfile] = _copy(new_files[flabel])

    # Keep song/video refs from old_plan header if present
    for key in ("start_video", "edit_video"):
        if isinstance(old_plan.get(key), dict) and old_plan[key].get("ref"):
            ref = old_plan[key]["ref"]
            if ref in old_files and ref not in merged_files:
                merged_files[ref] = _copy(old_files[ref])

    return merged_subjects, merged_files, renamed_subjects, renamed_files


def validate_merge(path: Path, branch_id: str, new_plan: dict, blocks: list, old_keep: dict, clip_source: dict,
                   keep_media: bool = True):
    """Validates a proposed merge configuration; returns (merged_plan, blockers, warnings, meta_info)."""
    meta = projects.read_meta(path)
    branch = projects.find_branch(meta["branches"], branch_id)
    old_plan = plans.master(path, branch_id)
    if not old_plan:
        raise StudioError(_t("plans.no_master", branch_id=branch_id))
    old_clips = old_plan.get("clips") or []
    new_clips = new_plan.get("clips") or []
    takes_by_clip = _branch_takes_by_clip(path, branch_id, len(old_clips))
    timed = plans.timed(old_plan)
    blockers = []
    warnings = []

    seen_old = [oi for b in blocks for oi in (b.get("old") or [])]
    seen_new = [ni for b in blocks for ni in (b.get("new") or [])]
    if seen_old != list(range(1, len(old_clips) + 1)) or seen_new != list(range(1, len(new_clips) + 1)):
        blockers.append({"kind": "mapping", "reason": _t("merge.err_mapping_invalid")})
        return None, blockers, warnings, {}

    old_to_new = {}
    new_to_old = {}
    kept_indices = set()
    for b in blocks:
        bo, bn = b.get("old") or [], b.get("new") or []
        for oi in bo:
            if old_keep.get(str(oi)):
                if len(bo) != 1 or len(bn) != 1:
                    blockers.append({
                        "kind": "keep_shape",
                        "old_clip": oi,
                        "reason": _t("merge.err_keep_not_1to1", clip=oi),
                    })
                    continue
                if not takes_by_clip[oi]:
                    blockers.append({
                        "kind": "no_takes",
                        "old_clip": oi,
                        "reason": _t("merge.err_no_takes", clip=oi),
                    })
                    continue
                kept_indices.add(oi)
                old_to_new[oi] = bn[0]
                new_to_old[bn[0]] = oi

    # Build merged clips
    merged_clips = []
    for ni in range(1, len(new_clips) + 1):
        src_val = str(clip_source.get(str(ni), "new"))
        if ni in new_to_old and old_keep.get(str(new_to_old[ni])):
            oi = new_to_old[ni]
            c = _copy(plans.bare_clips([old_clips[oi - 1]])[0])
        elif src_val.startswith("old:") and src_val[4:].isdigit() and 1 <= int(src_val[4:]) <= len(old_clips):
            oi = int(src_val[4:])
            c = _copy(plans.bare_clips([old_clips[oi - 1]])[0])
        else:
            c = _copy(plans.bare_clips([new_clips[ni - 1]])[0])
        c.pop("seed", None)
        merged_clips.append(c)

    # Continuity checks for kept takes
    for oi in sorted(kept_indices):
        ni = old_to_new[oi]
        old_cont = oi > 1 and bool(old_clips[oi - 1].get("continue"))
        new_cont = ni > 1 and bool(merged_clips[ni - 1].get("continue"))
        if old_cont:
            if (oi - 1) not in kept_indices:
                blockers.append({
                    "kind": "continuity",
                    "old_clip": oi,
                    "new_clip": ni,
                    "reason": _t("merge.err_continuity_broken", clip=oi, prev=oi - 1),
                })
            elif old_to_new.get(oi - 1) != ni - 1:
                blockers.append({
                    "kind": "continuity",
                    "old_clip": oi,
                    "new_clip": ni,
                    "reason": _t("merge.err_continuity_gap", clip=oi, prev=oi - 1),
                })
            elif not new_cont:
                blockers.append({
                    "kind": "continuity",
                    "old_clip": oi,
                    "new_clip": ni,
                    "reason": _t("merge.err_continuity_lost", clip=oi),
                })

    # Per-interval duration checks in musical / timed mode
    if timed and kept_indices:
        anchor_block_idxs = [idx for idx, b in enumerate(blocks) if any(oi in kept_indices for oi in b.get("old") or [])]
        last_anchor = anchor_block_idxs[-1]
        start = 0
        for end in anchor_block_idxs:
            seg = blocks[start:end + 1]
            seg_old = [oi for b in seg for oi in (b.get("old") or [])]
            seg_new = [ni for b in seg for ni in (b.get("new") or [])]
            old_f = sum(int(old_clips[oi - 1].get("frames") or 0) for oi in seg_old)
            new_f = sum(int(merged_clips[ni - 1].get("frames") or 0) for ni in seg_new)
            if old_f != new_f:
                blockers.append({
                    "kind": "duration",
                    "old_clips": seg_old,
                    "new_clips": seg_new,
                    "old_frames": old_f,
                    "new_frames": new_f,
                    "delta": new_f - old_f,
                    "reason": _t("merge.err_interval_duration", old_f=old_f, new_f=new_f, delta=f"{new_f - old_f:+d}"),
                })
            start = end + 1

    # Resolve subjects and files (renaming conflicting new subjects)
    merged_subjects, merged_files, renamed_subjects, renamed_files = _resolve_subjects_and_files(
        old_plan, new_plan, merged_clips, clip_source, kept_indices, takes_by_clip, keep_media
    )

    merged_plan = plans.head(old_plan)
    merged_plan["version"] = plan_core.PLAN_VERSION
    merged_plan["project"] = path.name
    merged_plan["subjects"] = merged_subjects
    merged_plan["files"] = merged_files
    merged_plan["clips"] = merged_clips

    song_dur = _song_duration(path, branch, new_plan) if plan_core.plan_mode(merged_plan) == "music_video" else None
    val_errors, val_warnings = plan_core.validate(_copy(merged_plan), song_duration=song_dur)
    for err in val_errors:
        blockers.append({"kind": "validation", "reason": err})
    warnings.extend(val_warnings)

    # Deleted clips warning
    dropped = [oi for b in blocks if not b.get("new") for oi in (b.get("old") or [])]
    if dropped:
        dropped_takes = sum(len(takes_by_clip[oi]) for oi in dropped)
        warnings.append(_t("merge.warn_deleted", clips=len(dropped), takes=dropped_takes))

    return merged_plan, blockers, warnings, {
        "old_to_new": old_to_new,
        "kept_indices": sorted(kept_indices),
        "renamed_subjects": renamed_subjects,
        "renamed_files": renamed_files,
        "takes_by_clip": takes_by_clip,
    }


def apply(root, name: str, payload: dict):
    """Creates a new branch with the merged plan and copies all compatible kept takes."""
    path = projects.project_dir(root, name)
    branch_id = str(payload.get("branch") or "")
    new_plan = plan_core.upgrade(payload.get("new_plan"))
    if not isinstance(new_plan, dict) or not isinstance(new_plan.get("clips"), list):
        raise StudioError(_t("projects.the_plan_must_be_a_json"))
    blocks = payload.get("blocks") or []
    old_keep = {str(k): bool(v) for k, v in (payload.get("old_keep") or {}).items()}
    clip_source = {str(k): str(v) for k, v in (payload.get("clip_source") or {}).items()}
    keep_media = bool(payload.get("keep_media", True))
    label = payload.get("name")

    merged_plan, blockers, _warnings, info = validate_merge(
        path, branch_id, new_plan, blocks, old_keep, clip_source, keep_media=keep_media
    )
    if blockers:
        raise StudioError(blockers[0]["reason"])

    created = projects.create_branch(root, name, master=merged_plan, source=branch_id, label=label)
    new_branch = created["branch"]
    norm = plan_core.normalize(_copy(merged_plan))
    rows = plan_core.timeline(norm)
    takes_by_clip = info["takes_by_clip"]
    old_to_new = info["old_to_new"]

    renamed = {}
    copied_by_old = {}
    copied_count = 0
    skipped_takes = 0

    for oi in sorted(info["kept_indices"]):
        ni = old_to_new[oi]
        raw_start = int(rows[ni - 1]["raw_start"])
        for t in takes_by_clip[oi]:
            parent = t.get("parent")
            if parent and parent not in renamed:
                skipped_takes += 1
                continue
            new_id = takes.copy_take(
                path, oi, t["id"], new_branch["id"], renamed,
                line=None, new_index=ni, raw_start=raw_start,
            )
            renamed[t["id"]] = new_id
            copied_by_old.setdefault(ni, []).append((t["id"], new_id))
            plans.set_suite(path, new_id, ni, plans.suite_from(merged_plan, ni))
            copied_count += 1

    # Preserve selection chain on the new branch for copied takes
    old_sel = takes.read_selection(path)
    if old_sel.get("branch") == branch_id:
        new_sel = {"branch": new_branch["id"]}
        for oi in sorted(info["kept_indices"]):
            ni = old_to_new[oi]
            old_tid = old_sel.get(oi)
            if old_tid and old_tid in renamed:
                new_sel[ni] = renamed[old_tid]
        if len(new_sel) > 1:
            takes.save_selection(path, None, new_sel, fits=plans.fits_map(path))

    return {
        "branch": new_branch,
        "branches": projects.read_meta(path)["branches"],
        "project": projects.read_project(root, name),
        "copied": copied_count,
        "skipped_takes": skipped_takes,
        "renamed_subjects": info["renamed_subjects"],
        "renamed_files": info["renamed_files"],
    }


def extract_clip(root, name: str, branch_id: str, data: bytes, filename: str = "plan.json", *,
                 leaf_id=None, clip_index: int = 1, target_name: str = "", pick_index: int | None = None,
                 expected_frames: int | None = None, expected_continue: bool | None = None,
                 adapt_timing: bool = False):
    """Finds a clip by label (or explicit 1-based ``pick_index``) in ``filename`` for « new take »."""
    path = projects.project_dir(root, name)
    imported = projects.read_plan_file(data, filename)
    imp_clips = imported.get("clips") or []
    if not imp_clips:
        raise StudioError(_t("merge.import_empty_plan", filename=filename))

    twig = plans.plan_of(path, branch_id, leaf_id or None, project_name=name)
    cur_plan = twig["plan"]
    cur_mode = plan_core.plan_mode(cur_plan)
    imp_mode = plan_core.plan_mode(imported)
    if cur_mode != imp_mode:
        raise StudioError(_t("merge.mode_mismatch", old=cur_mode, new=imp_mode))

    choices = [
        {
            "index": i,
            "name": _clip_label(c, i),
            "frames": int(c.get("frames") or 0),
            "continue": bool(c.get("continue")) and i > 1,
            "summary": str(c.get("summary") or "")[:120],
        }
        for i, c in enumerate(imp_clips, start=1)
    ]
    matches = [ch["index"] for ch in choices if target_name and ch["name"] == target_name]
    matched_index = matches[0] if len(matches) == 1 else None
    chosen_idx = int(pick_index) if pick_index is not None else matched_index

    if chosen_idx is None or not (1 <= chosen_idx <= len(imp_clips)):
        return {
            "needs_pick": True,
            "filename": filename,
            "target_name": target_name,
            "matches": matches,
            "choices": choices,
        }

    raw_clip = _copy(plans.bare_clips([imp_clips[chosen_idx - 1]])[0])
    raw_clip.pop("seed", None)
    timed = plans.timed(cur_plan)
    blockers = []
    notes = []

    imp_frames = int(raw_clip.get("frames") or 0)
    imp_cont = bool(raw_clip.get("continue")) and clip_index > 1
    if expected_frames is not None and timed:
        exp_f = int(expected_frames)
        exp_c = bool(expected_continue) if expected_continue is not None else imp_cont
        if imp_frames != exp_f or (expected_continue is not None and imp_cont != exp_c):
            if not adapt_timing:
                if imp_frames != exp_f:
                    blockers.append(_t("merge.launch_frames_mismatch", got=imp_frames, expected=exp_f))
                if expected_continue is not None and imp_cont != exp_c:
                    blockers.append(_t("merge.launch_continue_mismatch", got=imp_cont, expected=exp_c))
            else:
                raw_clip["frames"] = exp_f
                raw_clip["continue"] = exp_c
                notes.append(_t("merge.launch_adapted_timing", frames=exp_f))
    if clip_index == 1 and not cur_plan.get("start_video") and raw_clip.get("continue"):
        raw_clip["continue"] = False
        notes.append(_t("merge.launch_clip1_no_continue"))
    if raw_clip.get("continue") and isinstance(raw_clip.get("anchors"), dict) and raw_clip["anchors"].get("first"):
        raw_clip["anchors"].pop("first", None)
        if not raw_clip["anchors"]:
            raw_clip.pop("anchors", None)
        notes.append(_t("merge.launch_dropped_first_anchor"))

    # Keep branch media for matching subject/file labels, and capture clip's subjects/files
    kept_plan, kept_counts = projects.keep_media(imported, cur_plan)
    imp_files, imp_subjects = plan_core.clip_definitions(kept_plan, raw_clip)
    used_subs = sorted(plan_core.mentioned_subjects(raw_clip))
    for u in raw_clip.get("subjects") or []:
        if isinstance(u, dict) and u.get("name") and u["name"] not in used_subs:
            used_subs.append(u["name"])
    clip_subs = {n: _copy(imp_subjects[n]) for n in used_subs if n in imp_subjects}
    needed_files = set()
    for sub in clip_subs.values():
        for pic in sub.get("pictures") or []:
            if isinstance(pic, dict) and pic.get("file"):
                needed_files.add(pic["file"])
        if sub.get("voice"):
            needed_files.add(sub["voice"])
    anchors = raw_clip.get("anchors") or {}
    for k in ("first", "last"):
        if anchors.get(k):
            needed_files.add(anchors[k])
    for kf in anchors.get("keyframes") or []:
        if isinstance(kf, dict) and kf.get("file"):
            needed_files.add(kf["file"])
    clip_files = {f: _copy(imp_files[f]) for f in sorted(needed_files) if f in imp_files}

    if clip_subs or clip_files:
        raw_clip["defs"] = {"subjects": clip_subs, "files": clip_files}

    return {
        "needs_pick": False,
        "filename": filename,
        "target_name": target_name,
        "matched_index": matched_index,
        "selected_index": chosen_idx,
        "choices": choices,
        "entry": raw_clip,
        "subjects": clip_subs,
        "files": clip_files,
        "kept": kept_counts,
        "blockers": blockers,
        "notes": notes,
    }
