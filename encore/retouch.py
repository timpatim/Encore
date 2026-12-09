"""Encore - « Images à retoucher » (0.53): frames of an edited video, to retouch in an image editor outside Encore and
give back as anchors of the clips.

H3 edits a video better when some frames of the result are fixed: a character replaced, a style that drifts. Encore
cuts the exact frames the clips will start from, end on or pass through (from the original video, at the branch
size, framed as the slice H3 receives: resized to cover it, cropped in the middle), in a folder of the project and
a zip. The file names say where each frame goes:

    clip03_debut.png      the first frame of clip 3 (a scene start: its « first frame » anchor)
    clip03_04.500s.png    the frame 4.500 s into clip 3 (a keyframe anchor at 4.500 s)
    clip03_fin.png        the last frame of clip 3 (its « last frame » anchor)

The retouched files keep their names (anything after them is allowed: clip03_fin_v2.png); the page reads them back
and places them on the clips (H3Retouch in ui/plan_retouch.js). Encore only cuts pictures with ffmpeg here.
"""
from __future__ import annotations

import re
import subprocess
import time
import zipfile

from . import plan_core, previews, projects
from .i18n import t as _t
from .projects import StudioError

FPS = plan_core.FPS
FOLDER = "retouche"
KINDS = ("first", "key", "last")


def frame_name(index: int, kind: str, at=None) -> str:
    if kind == "first":
        return f"clip{index:02d}_debut.png"
    if kind == "last":
        return f"clip{index:02d}_fin.png"
    return f"clip{index:02d}_{float(at):06.3f}s.png"


def _frame_of(plan, index: int, kind: str, at):
    """(frame of the file, at) of a pick; at is the seconds of a keyframe, on the 24 fps grid."""
    found = plan_core.edit_slice(plan, index)
    if not found:
        raise StudioError(_t("retouch.not_edited", index=index))
    first, frames = found
    if kind == "first":
        return first, None
    if kind == "last":
        return first + frames - 1, None
    try:
        offset = int(round(float(at) * FPS))
    except (TypeError, ValueError):
        raise StudioError(_t("retouch.bad_time", index=index)) from None
    context = int(plan_core.timeline(plan)[index - 1]["context"])      # 0.64: the time counts from the visible start
    if offset <= 0 or context + offset >= frames:
        raise StudioError(_t("retouch.bad_time", index=index))
    return first + context + offset, round(offset / FPS, 3)


def export(root, name, branch_id, plan, picks, config):
    """Cut the frames `picks` ([{clip, kind: first|key|last, at}]) of `plan` (the plan open in the page, an edited
    video) into retouche/<branch>_<time>/ and a zip of the same name. Returns the folder, the zip and the files."""
    path = projects.project_dir(root, name)
    meta = projects.read_meta(path)
    branch = projects.find_branch(meta["branches"], branch_id)
    if not isinstance(plan, dict) or not isinstance(picks, list) or not picks:
        raise StudioError(_t("retouch.nothing"))
    try:
        normal = plan_core.normalize(plan)
    except plan_core.PlanError as exc:
        raise StudioError("; ".join(exc.errors)) from exc
    if not normal.get("edit_video"):
        raise StudioError(_t("retouch.no_edit"))
    rel = meta.get("start_video_file") or ""
    video = projects.safe_join(path, rel) if rel else None
    if not video or not video.is_file():
        raise StudioError(_t("retouch.no_video"))
    ffmpeg = previews.find_ffmpeg(config)
    if not ffmpeg:
        raise StudioError(_t("previews.no_ffmpeg"), code="no_ffmpeg")
    width, height = int(branch.get("width") or 960), int(branch.get("height") or 544)
    items, seen = [], set()
    for pick in picks:
        index, kind = int((pick or {}).get("clip") or 0), (pick or {}).get("kind")
        if kind not in KINDS or not 1 <= index <= len(normal["clips"]):
            raise StudioError(_t("retouch.bad_pick"))
        frame, at = _frame_of(normal, index, kind, pick.get("at"))
        file = frame_name(index, kind, at)
        if file not in seen:
            seen.add(file)
            items.append({"name": file, "clip": index, "kind": kind, "at": at, "frame": frame})
    label = re.sub(r"[^A-Za-z0-9_-]+", "_", projects.safe_filename(branch.get("name") or branch["id"])).strip("_") or branch["id"]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = path / FOLDER / f"{label}_{stamp}"
    number = 2
    while folder.exists():
        folder = path / FOLDER / f"{label}_{stamp}_{number}"
        number += 1
    folder.mkdir(parents=True)
    scale = f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height}"
    for item in items:
        cmd = [ffmpeg, "-v", "error", "-y", "-ss", f"{item['frame'] / FPS:.6f}", "-i", str(video),
               "-vf", f"fps={FPS},{scale}", "-frames:v", "1", "-an", str(folder / item["name"])]
        try:
            done = subprocess.run(cmd, capture_output=True, timeout=300, **previews._no_window())
        except (OSError, subprocess.SubprocessError) as exc:
            raise StudioError(_t("retouch.ffmpeg_failed", error=str(exc)[:300])) from exc
        if done.returncode != 0 or not (folder / item["name"]).is_file():
            raise StudioError(_t("retouch.ffmpeg_failed", error=done.stderr.decode("utf-8", "replace").strip()[-300:]))
    archive = folder.with_suffix(".zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as out:
        for item in items:
            out.write(folder / item["name"], item["name"])
    return {"folder": folder.relative_to(path).as_posix(), "folder_abs": str(folder),
            "zip": archive.relative_to(path).as_posix(), "size": [width, height],
            "files": items}
