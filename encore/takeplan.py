"""Encore - the portion of plan a take was made with (the ≡ window of a take or of a waiting generation).

A take keeps its portion of plan (studio.portion) and the take before it (studio.predecessor); see plans.py.
"""
from __future__ import annotations

from .i18n import t as _t
from . import plans, projects, takes


def _file_info(project, rel, sha=None):
    if not rel:
        return None
    file = projects.safe_join(project, rel)
    now = takes.file_sha(file) if file.is_file() else None
    return {"file": rel, "exists": now is not None, "sha": sha, "same": sha is None or now == sha}


def take_plan(root, name, index: int, take_id: str):
    """What the window of a take shows: its portion of plan, the files and the generation settings."""
    project = projects.project_dir(root, name)
    record = next((r for r in takes.list_takes(project).get(index, []) if r["id"] == take_id), None)
    if record is None:
        raise projects.StudioError(_t("takes.take_of_clip_no_longer_exists", take_id=take_id, index=index))
    return dict(_plan_view(project, index, record), take=take_id, source="record")


def job_plan(root, name, job):
    """The same for a generation still queued or running."""
    project = projects.project_dir(root, name)
    studio = job.get("studio") or {}
    record = {"studio": studio, "width": studio.get("width"), "height": studio.get("height"), "seed": job.get("seed"),
              "saved_at": job.get("created"), "parent": None, "frames": job.get("frames")}
    return dict(_plan_view(project, int(job["clip"]), record), job=job["id"], source="job")


def _plan_view(project, index, record):
    studio = record.get("studio") or {}
    portion = plans.portion_of(record) or {}
    entry = plans.locked_entry(portion, record) if portion.get("clip") else None
    refs = {}
    for ref, then in (studio.get("files") or {}).items():
        shas = (studio.get("refs") or {}).get(ref) or {}
        refs[ref] = {kind: {"then": _file_info(project, (then or {}).get(kind), shas.get(kind))} for kind in ("image", "voice")}
    return {"clip": index, "snapshot": entry, "edit_instruction": ((entry or {}).get("defs") or {}).get("edit_instruction"),
            "raw_start": studio.get("raw_start"), "branch": studio.get("branch"), "predecessor": studio.get("predecessor"),
            "size": [record.get("width"), record.get("height")], "refs": refs, "upscale": studio.get("upscale"),
            # what the generation used besides the plan (the « Generation » block of the window)
            "generation": {"models": studio.get("models"), "extra_loras": studio.get("extra_loras"),
                           "ref_image_size": studio.get("ref_image_size"), "song": studio.get("song_file"),
                           "tail": int(studio.get("tail") or 0)},
            "seed": record.get("seed"), "saved_at": record.get("saved_at"), "parent": record.get("parent")}


# --------------------------------------------------------------------------- 0.62.6: the mobile page's ⓘ Infos
def _compose(project, name, raw, index, studio, ffmpeg=None):
    """The prompt a generation sends (or sent) to H3, composed again from its plan (``raw``: the take's portion, or the
    frozen plan of a job) and its files, and the legend of its references: {"prompt", "pictures", "voices"}."""
    import json
    from . import plan_core
    sent = dict(json.loads(json.dumps(raw)), project=name, version=plan_core.PLAN_VERSION,
                ref_image_size=studio.get("ref_image_size") or projects.DEFAULT_REF_SIZE)
    plan = plan_core.normalize(sent)
    entry = plan["clips"][int(index) - 1]
    free = plan["mode"] == "free"
    files = studio.get("files") or {}
    has_image = {n for n, f in files.items() if (f or {}).get("image")}
    has_voice = {n for n, f in files.items() if (f or {}).get("voice")} if free else set()
    offset = 0
    edit = plan.get("edit_video") if plan_core.edit_slice(plan, int(index)) else None
    video = ((files.get(edit["ref"]) or {}).get("video") if edit else None)
    if video and ffmpeg:
        try:
            from . import prepare
            offset = 1 if prepare.probe(ffmpeg, projects.safe_join(project, video))[1] else 0
        except Exception:  # noqa: BLE001
            offset = 0
    prompt, image_names, voice_names, _notes = plan_core.resolve_prompt(entry["prompt"], entry["refs"], has_image, has_voice,
                                                                        use_voices=free, audio_offset=offset)
    return {"prompt": prompt, "mode": plan["mode"], "name": entry.get("name") or "",
            "pictures": [{"name": n, "file": (files.get(n) or {}).get("image")} for n in image_names],
            "voices": [{"name": n, "file": (files.get(n) or {}).get("voice")} for n in voice_names],
            "audio_offset": offset}


def _record(project, index, take_id):
    return next((r for r in takes.list_takes(project).get(int(index), []) if r["id"] == take_id), None) if index and take_id else None


def generation_info(engine, root, job_id, ffmpeg=None):
    """What the mobile page shows of a generation (running, waiting or finished): its header, the prompt sent to H3
    (or about to be), the legend of its references, its models; for a VSR or a refinement of faces, those of the take
    it starts from and its own settings."""
    import json
    with engine.lock:
        job = engine.jobs.get(job_id)
        job = json.loads(json.dumps(job, default=str)) if job else None
        done = next((dict(e) for e in engine.finished if e.get("id") == job_id), None)
    src = job or done
    if not src:
        raise projects.StudioError(_t("server.not_found"))
    name, kind, index = src["project"], src["kind"], src.get("clip")
    project = projects.project_dir(root, name)
    out = {"id": job_id, "project": name, "kind": kind, "clip": index, "status": (done or job or {}).get("status"),
           "branch_name": (done or {}).get("branch_name") or (job or {}).get("branch_name"), "seed": src.get("seed"),
           "frames": src.get("frames"), "created": src.get("created"), "ended": (done or {}).get("ended"),
           "took": (done or {}).get("took"), "error": (done or {}).get("error") or (job or {}).get("error")}
    if kind == "assemble":
        out.update(first=src.get("first"), clips=src.get("clips"))
        return out
    take_id = src.get("source_take") if kind in ("vsr", "faces") else (src.get("take") or (job or {}).get("take_id"))
    record = _record(project, index, take_id)
    studio, raw = None, None
    if record is not None:
        studio = record.get("studio") or {}
        out.update(take=take_id, seed=record.get("seed") if record.get("seed") is not None else out["seed"],
                   size=[record.get("width"), record.get("height")], frames=record.get("frames") or out["frames"],
                   saved_at=record.get("saved_at"))
        try:
            raw = plans.plan_of(project, takes.take_branch(record, None) or studio.get("branch") or "b1", take_id, project_name=name)["plan"]
        except Exception as exc:  # noqa: BLE001
            out["prompt_error"] = str(exc)
    elif job and kind == "clip" and (job.get("spec") or {}).get("raw"):
        studio, raw = job.get("studio") or {}, job["spec"]["raw"]
        out.update(take=job.get("take_id"), size=[studio.get("width"), studio.get("height")])
    if raw is not None:
        try:
            out.update(_compose(project, name, raw, index, studio, ffmpeg))
        except Exception as exc:  # noqa: BLE001
            out["prompt_error"] = "; ".join(getattr(exc, "errors", None) or [str(exc)])
    if studio:
        models = studio.get("models") or {}
        out["generation"] = {"models": models, "extra_loras": studio.get("extra_loras"), "upscale": (studio.get("upscale") or {}).get("summary")
                             if isinstance(studio.get("upscale"), dict) else studio.get("upscale"),
                             "ref_image_size": studio.get("ref_image_size"), "song": studio.get("song_file")}
    if kind == "vsr":
        out["vsr"] = src.get("vsr")
    if kind == "faces":
        faces_list = (job or {}).get("faces")
        if not faces_list:
            try:
                from . import faces
                faces_list = (faces.read_sheet(project, take_id) or {}).get("faces")
            except Exception:  # noqa: BLE001
                faces_list = None
        out["faces"] = faces_list or []
    return out
