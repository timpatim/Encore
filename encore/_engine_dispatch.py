"""Internal dispatch, media preparation, upload, and local assembly mixin for Engine."""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from pathlib import Path

from . import assembler, comfy, comfy_setup, faces, latents, plan_core, plans, prepare, previews, projects, takes, vsr
from ._engine_queue import ACTIVE, WORK_DIR, _failed_dep
from .exports import write_infos
from .i18n import t as _t
from .projects import StudioError
from .workflows import clip_workflow, latent_frames, ref_inputs


class _DispatchMixin:
    """Dispatches ready jobs to ComfyUI or local ffmpeg assembly and uploads inputs."""

    def _validate_clip_files(self, path: Path, spec: dict):
        local = {}
        for ref_name in spec["refs"]:
            f = spec["files"].get(ref_name) or {}
            for kind in ("image", "voice", "video"):
                if f.get(kind):
                    local_file = projects.safe_join(path, f[kind])
                    if not local_file.is_file() or takes.file_sha(local_file) != f.get(kind + "_sha"):
                        raise StudioError(_t("engine.the_file_of_has_changed_or", ref_name=ref_name, v1=f[kind]))
                    local[(ref_name, kind)] = (local_file, f[kind + "_sha"])
        return local

    def _prepare_clip_source(self, client, ffmpeg, path, name, plan, entry, index, width, height, local, job):
        root_prefix = f"{WORK_DIR}_{name}_"
        start_spec = plan.get("start_video")
        if index == 1 and entry["continue"] and start_spec:
            if (start_spec["ref"], "video") not in local:
                raise StudioError(_t("engine.start_video_not_chosen"))
            frames = min(int(start_spec["frames"]), prepare.START_CONTEXT_SOURCE)
            self._inside_video(local[(start_spec["ref"], "video")][0], int(start_spec["end_frame"]), index)
            piece = prepare.video_piece(
                ffmpeg, path, *local[(start_spec["ref"], "video")], int(start_spec["end_frame"]) - frames, frames, width, height, sound=True
            )
            return {"video": self._send_input(client, piece, takes.file_sha(piece), "", prefix=root_prefix, job=job)}, None
        if entry["continue"] and index > 1:
            parent = job["spec"].get("parent_take") or self._parent_of(path, job)
            return {"latent": self._send_latent(client, path, name, index - 1, parent, job)}, parent
        return None, None

    def _prepare_end_lock(self, client, ffmpeg, path, name, plan, index, width, height, free, source, spec, row, job):
        el = spec.get("end_lock")
        if not el:
            return None
        _l, _m, old_mp4 = takes.take_files(path, index, el["take"])
        if not old_mp4.is_file():
            raise StudioError(_t("engine.retake_video_missing", take=el["take"]))
        root_prefix = f"{WORK_DIR}_{name}_"
        total = int(el["frames"]) + int(el["tail"])
        insert = int(el["frames"]) - int(el["context"])
        piece = prepare.video_piece(ffmpeg, path, old_mp4, takes.file_sha(old_mp4), insert, total - insert, width, height, sound=True)
        vmask, amask = prepare.lock_masks(
            ffmpeg, path, total, int(row["context"]) if source else 0, insert, free, int(plan.get("audio_feather_ticks", 8))
        )
        return {
            "video": self._send_input(client, piece, takes.file_sha(piece), "", prefix=root_prefix, job=job),
            "video_mask": self._send_input(client, vmask, takes.file_sha(vmask), "", prefix=root_prefix, job=job),
            "audio_mask": self._send_input(client, amask, takes.file_sha(amask), "", prefix=root_prefix, job=job),
            "frames": total - insert,
            "insert": insert,
            "steps": latent_frames(total),
            "insert_step": insert // 17 * 5,
        }

    def _dispatch_clip(self, client, job):
        """Prepares and sends what a frozen generation needs (pictures, voices, song, the video or the take it
        continues), builds its workflow and queues it (0.50: ComfyUI's own nodes, MultiRef and VHS)."""
        name, spec = job["project"], job["spec"]
        path, raw, index = self._project(name), spec["raw"], job["clip"]
        studio = job.get("studio") or {}
        width = int(studio.get("width") or spec["settings"]["width"])
        height = int(studio.get("height") or spec["settings"]["height"])
        ffmpeg = previews.find_ffmpeg(self.studio.config)
        sent = dict(
            json.loads(json.dumps(raw)),
            project=name,
            version=plan_core.PLAN_VERSION,
            ref_image_size=studio.get("ref_image_size") or projects.DEFAULT_REF_SIZE,
        )
        try:
            plan = plan_core.normalize(sent)
        except plan_core.PlanError as exc:
            raise StudioError(_t("engine.the_plan_has_error_s", v0=len(exc.errors), v1=exc.errors[0])) from exc
        entry, row = plan["clips"][index - 1], plan_core.timeline(plan)[index - 1]
        free = plan["mode"] == "free"
        local = self._validate_clip_files(path, spec)
        has_image = {n for (n, kind) in local if kind == "image"}
        has_voice = {n for (n, kind) in local if kind == "voice"} if free else set()
        edit_spec = plan.get("edit_video") if plan_core.edit_slice(plan, index) else None
        edit_sound = False
        if edit_spec:
            if (edit_spec["ref"], "video") not in local:
                raise StudioError(_t("engine.edit_video_not_chosen"))
            prepare.need_ffmpeg(ffmpeg, _t("prepare.what_video"))
            edit_sound = prepare.probe(ffmpeg, local[(edit_spec["ref"], "video")][0])[1]
        try:
            prompt, image_names, voice_names, notes = plan_core.resolve_prompt(
                entry["prompt"], entry["refs"], has_image, has_voice, use_voices=free, audio_offset=1 if edit_sound else 0
            )
        except plan_core.PlanError as exc:
            raise StudioError("; ".join(exc.errors)) from exc
        if len(image_names) > plan_core.MAX_REFS or len(voice_names) > plan_core.MAX_VOICES or len(image_names) + len(voice_names) > plan_core.MAX_REF_FILES:
            raise StudioError(_t("engine.too_many_refs", index=index, images=len(image_names), voices=len(voice_names)))
        here, root_prefix = f"{WORK_DIR}/{name}", f"{WORK_DIR}_{name}_"
        images = [self._send_input(client, *local[(n, "image")], here, job=job) for n in image_names]
        cut, more = prepare.voices(ffmpeg, path, [(n, *local[(n, "voice")]) for n in voice_names])
        notes += more
        voices = [self._send_input(client, f, takes.file_sha(f), "", prefix=root_prefix, job=job) for f in cut]
        song = None
        if not free:
            song_file = projects.safe_join(path, spec["song"] or "")
            if not song_file.is_file() or takes.file_sha(song_file) != spec.get("song_sha"):
                raise StudioError(_t("engine.the_song_has_changed_or_disappeared", v0=spec["song"]))
            shifted = prepare.shifted_song(ffmpeg, path, song_file, spec["song_sha"], plan_core.song_offset(plan), pad_frames=int(spec.get("tail") or 0))
            song = self._send_input(client, shifted, takes.file_sha(shifted), "", prefix=root_prefix, job=job)
        source, parent = self._prepare_clip_source(client, ffmpeg, path, name, plan, entry, index, width, height, local, job)
        silent = None
        if free and int(spec.get("tail") or 0) and not spec.get("end_lock") and not spec.get("draft_upscale"):
            context = int(row["context"]) if source else 0
            wav, mask = prepare.silent_tail(ffmpeg, path, int(entry["frames"]), context, int(spec["tail"]), feather=int(plan.get("audio_feather_ticks", 8)))
            silent = {
                "silence": self._send_input(client, wav, takes.file_sha(wav), "", prefix=root_prefix, job=job),
                "mask": self._send_input(client, mask, takes.file_sha(mask), "", prefix=root_prefix, job=job),
            }
        draft_upscale = None
        if spec.get("draft_upscale"):
            draft_upscale = dict(spec["draft_upscale"])
            v_lat, a_lat = self._send_draft_latents(
                client, path, name, draft_upscale["branch"], draft_upscale["clip_index"], draft_upscale["draft_take"],
                job, need_audio=free,
            )
            draft_upscale["video_latent"] = v_lat
            if a_lat:
                draft_upscale["audio_latent"] = a_lat
            if free and draft_upscale.get("lock_audio"):
                amask = prepare.locked_audio_mask(ffmpeg, path, int(entry["frames"]) + int(spec.get("tail") or 0))
                draft_upscale["audio_mask"] = self._send_input(client, amask, takes.file_sha(amask), "", prefix=root_prefix, job=job)
        end_lock = self._prepare_end_lock(client, ffmpeg, path, name, plan, index, width, height, free, source, spec, row, job)
        edit = None
        if edit_spec:
            first, count = plan_core.edit_slice(plan, index)
            self._inside_video(local[(edit_spec["ref"], "video")][0], first + count, index)
            piece = prepare.video_piece(ffmpeg, path, *local[(edit_spec["ref"], "video")], first, count, width, height, sound=edit_sound)
            edit = {"video": self._send_input(client, piece, takes.file_sha(piece), "", prefix=root_prefix, job=job), "sound": edit_sound}
        try:
            info = self._object_info()
        except comfy.ComfyError as exc:
            raise StudioError(str(exc)) from exc
        take_id = job["take_id"]
        save_prefix = f"{here}/takes/{take_id}"
        workflow = clip_workflow({
            "settings": spec["settings"], "mode": spec["mode"], "prompt": prompt,
            "length": int(entry["frames"]) + int(spec.get("tail") or 0),
            "ref_image_size": plan.get("ref_image_size"), "seed": job["seed"], "images": images, "voices": voices,
            "song": song, "clip_start": row["raw_start_seconds"], "context": int(row["context"]),
            "feather": int(plan.get("audio_feather_ticks", 8)), "source": source, "edit": edit,
            "save_prefix": save_prefix, "preview_prefix": f"{here}/previews/{take_id}", "names": ref_inputs(info),
            "upscale": spec.get("upscale"), "draft_upscale": draft_upscale, "context_latent": spec.get("context_latent") or 0,
            "sigmas": spec.get("sigmas"), "silent_tail": silent, "end_lock": end_lock,
        })
        missing = sorted({n["class_type"] for n in workflow.values() if n["class_type"] not in info})
        if missing:
            raise StudioError(_t("engine.nodes_missing_from_comfyui") + ", ".join(missing))
        notes = ([spec["tail_note"]] if spec.get("tail_note") else []) + notes
        with self.lock:
            job.update(
                save_prefix=save_prefix,
                notes=notes,
                fingerprint=plan_core.take_fingerprint(plan, index),
                clip_name=entry.get("name") or "",
                parent=parent if source and source.get("latent") else None,
            )
        return client.queue_prompt(workflow, self.client_id, {"project": name, "clip": index, "token": job["token"]})

    def _dispatch_vsr(self, client, job):
        """Sends a take's video to ComfyUI and queues its RelayVSR workflow."""
        name = job["project"]
        path = self._project(name)
        mp4 = faces.video_of(path, job["clip"], job["source_take"])     # 0.61: the faces refined, when they are
        if not mp4.is_file():
            raise StudioError(_t("vsr.no_video", index=job["clip"]))
        info = self._object_info()
        available = vsr.availability(info)[job["vsr"]]
        if not available["ok"]:
            raise StudioError(_t("vsr.missing", scale=job["vsr"], what=", ".join(available["missing"])))
        video = self._send_input(client, mp4, takes.file_sha(mp4), "", prefix=f"{WORK_DIR}_{name}_", job=job)
        prefix = f"{WORK_DIR}/{name}/upscaled/{job['source_take']}_x{job['vsr']}"
        with self.lock:
            job.update(save_prefix=prefix, step=_t("vsr.step", scale=job["vsr"]))
        return client.queue_prompt(vsr.workflow(video, job["vsr"], job.get("crf") or 19, prefix), self.client_id,
                                   {"project": name, "clip": job["clip"], "token": None})

    def _dispatch_faces(self, client, job):
        """Sends the take (or its refined version, to add faces) and queues, first the analysis (each face followed, its
        crop window measured), then the refinement (0.62: each face's strength mask from its size, its pictures)."""
        name = job["project"]
        path = self._project(name)
        known = plans.records_by_id(path)
        if job["source_take"] not in known:
            raise StudioError(_t("engine.take_no_longer_exists", leaf_id=job["source_take"]))
        index, record = known[job["source_take"]]
        source = faces.file_of(path, job["source_take"]) if job.get("how") == "add" else takes.take_files(path, index, job["source_take"])[2]
        if not source.is_file():
            raise StudioError(_t("vsr.no_video", index=index))
        info = self._object_info()
        available = faces.availability(info)
        if not available["ok"]:
            raise StudioError(_t("faces.missing", what=", ".join(available["missing"])))
        ffmpeg = previews.find_ffmpeg(self.studio.config)
        here, root_prefix = f"{WORK_DIR}/{name}", f"{WORK_DIR}_{name}_"
        ready = faces.sound_ready(ffmpeg, path, source, takes.file_sha(source))
        video = self._send_input(client, ready, takes.file_sha(ready), "", prefix=root_prefix, job=job)
        size = faces.video_size(ffmpeg, source) or [int(record.get("width") or 0), int(record.get("height") or 0)]
        passes = faces.scaled(job["passes"], job.get("size"), size)
        prefix = f"{here}/faces/{job['source_take']}"
        first = len(job["faces"]) - len(job["passes"]) + 1          # the number of the first face this run makes
        count = len(passes)
        if job.get("phase") != "refine":
            workflow = faces.analysis_workflow(
                video, passes, available["detector"], size,
                [f"{prefix}_area{first + n}" for n in range(count)],
                [f"{prefix}_detect{first + n}" for n in range(count)],
                (record.get("studio") or {}).get("models"),
            )
            step = _t("faces.step_analyse", count=count)
        else:
            prompt, pictures = faces.take_prompt(path, name, index, job["source_take"], record)
            images = [self._send_input(client, f, takes.file_sha(f), here, job=job) for _n, f in pictures]
            strengths = []
            for curve in job.get("curves") or []:
                mask = faces.strength_video(ffmpeg, path, curve["strength"])
                strengths.append(self._send_input(client, mask, takes.file_sha(mask), here, job=job))
            if len(strengths) != count:
                raise StudioError(_t("faces.mask_failed"))
            use_plus = bool(available.get("plus") and faces.plus_of(self.studio.config))
            use_tonematch = bool(use_plus and available.get("plus_tonematch") and faces.tonematch_of(self.studio.config))
            use_ffmpeg_loader = bool(use_tonematch and available.get("plus_ffmpeg"))
            workflow = faces.workflow(
                video, passes, prompt, images, (record.get("studio") or {}).get("models"), job.get("seed") or 0,
                prefix, [f"{prefix}_mask{first + n}" for n in range(count)], strengths, available["detector"], size,
                ref_inputs(info)["ref_image"],
                ref_size=(record.get("studio") or {}).get("ref_image_size") or projects.DEFAULT_REF_SIZE,
                margin=faces.margin_of(self.studio.config),
                use_plus=use_plus,
                use_tonematch=use_tonematch,
                use_ffmpeg_loader=use_ffmpeg_loader,
            )
            with self.lock:
                job["faces_plus"], job["faces_tonematch"] = use_plus, use_tonematch
            step = _t("faces.step", count=count)
        missing = sorted({n["class_type"] for n in workflow.values() if n["class_type"] not in info})
        if missing:
            raise StudioError(_t("engine.nodes_missing_from_comfyui") + ", ".join(missing))
        with self.lock:
            job.update(save_prefix=prefix, step=step, video_size=size)
        return client.queue_prompt(workflow, self.client_id, {"project": name, "clip": index, "token": None})

    def _parent_of(self, path, job):
        """The take a generation continues when it was launched after a generation then still waiting (its take is
        known now: _ready waited for it)."""
        token = job.get("parentToken")
        local = takes.list_takes(path).get(job["clip"] - 1, [])
        record = next((r for r in local if token and r["id"].endswith("_" + token)), None)
        if record is None:
            raise StudioError(_t("engine.the_take_of_clip_this_clip", v0=job["clip"] - 1))
        return record["id"]

    def _inside_video(self, file, end_frame, index):
        """0.53.3: a clip whose piece of the video goes past its end is refused (it would get a short or empty piece)."""
        try:
            duration = previews.duration_of(Path(file), self.studio.config)
        except (OSError, StudioError):
            return
        if duration and end_frame / plan_core.FPS > duration + 0.5 / plan_core.FPS:
            raise StudioError(_t("engine.past_video_end", index=index, end=f"{end_frame / plan_core.FPS:.2f}", duration=f"{duration:.2f}"))

    @staticmethod
    def _starts_scene(path, branch_id, index, known, pending):
        """0.53.6: True when clip `index` of the branch's master plan starts a scene (it does not continue the one
        before)."""
        if not branch_id:
            return False
        try:
            clips = plans.plan_of(path, branch_id, None, known, pending)["plan"].get("clips") or []
        except StudioError:
            return False
        clip = clips[index - 1] if 0 < index <= len(clips) else None
        return bool(clip) and not clip.get("continue")

    def _send_latent(self, client, path, name, index, take_id, job):
        """The latent of the take a generation continues, into ComfyUI's output folder (MultiRef's loader reads it
        there), sent once per ComfyUI; returns its path from the output folder."""
        if not take_id or not takes.latent_ok(path, index, take_id):
            raise StudioError(_t("engine.take_cannot_be_continued", take=take_id or "?"))
        file, meta, _mp4 = takes.take_files(path, index, take_id)
        sub = f"{WORK_DIR}/{name}/latents"
        remote, key_id = file.name, take_id
        # 0.56: a take made longer (Geiru drop) is continued from the end of its planned part: its latent cut back
        try:
            record = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        tail = int(((record.get("studio") or {}).get("tail")) or 0)
        if tail:
            frames = int(record.get("frames") or 0)
            cut = prepare._cache(path, ("latent_cut", take_id, frames, file.stat().st_size), ".safetensors")
            if not cut.is_file():
                try:
                    latents.cut_end(file, cut, frames)
                except latents.LatentError as exc:
                    raise StudioError(_t("engine.geiru_cut_failed", take=take_id, error=str(exc))) from exc
            file, remote, key_id = cut, f"{take_id}_cut.safetensors", take_id + "_cut"
        key = (self.studio.config["comfy_url"], sub, key_id)
        if key not in self.uploaded:
            def progress(sent, total):
                if total > 8 * 1024 * 1024:
                    job["step"] = _t("engine.sending_to_comfyui", file=remote, v1=int(100 * sent / total))
            self._put(client, file, remote, sub, "output", progress)
            self.uploaded[key] = True
        return f"{sub}/{remote}"

    def _send_draft_latents(self, client, path, name, branch_id, index, draft_take_id, job, need_audio=True):
        """0.73.2: split the uncut draft AV .safetensors into stock ComfyUI .latent files (video + optional audio)
        and upload them to ComfyUI's input folder for built-in LoadLatent."""
        file, _mp4 = projects.draft_upscale_files(path, branch_id, index)
        if not file.is_file():
            file = takes.take_files(path, index, draft_take_id)[0]
        if not file.is_file():
            raise StudioError(_t("projects.draft_upscale_no_latent", index=index, take=draft_take_id or "?"))
        src_sha = takes.file_sha(file)
        vid_local = prepare._cache(path, ("draft_vid", branch_id, int(index), src_sha), ".latent")
        aud_local = prepare._cache(path, ("draft_aud", branch_id, int(index), src_sha), ".latent") if need_audio else None
        if not vid_local.is_file() or (aud_local is not None and not aud_local.is_file()):
            try:
                latents.split_to_comfy_latents(file, vid_local, aud_local)
            except latents.LatentError as exc:
                raise StudioError(_t("projects.draft_upscale_no_latent", index=index, take=f"{draft_take_id}: {exc}")) from exc
        root_prefix = f"{WORK_DIR}_{name}_"
        remote_v = self._send_input(client, vid_local, takes.file_sha(vid_local), "", prefix=root_prefix, job=job)
        remote_a = self._send_input(client, aud_local, takes.file_sha(aud_local), "", prefix=root_prefix, job=job) if aud_local else None
        return remote_v, remote_a

    def _resolve_assembly(self, job):
        """The takes of a planned assembly (generations it waited for), known only now."""
        for clip_key, jid in list((job.get("pending") or {}).items()):
            other = self.jobs.get(jid)
            if not other or not other.get("take"):
                raise StudioError(_t("engine.the_take_of_clip_does_not", clip_key=clip_key))
            job["takes"][clip_key] = other["take"]

    def _local_assemblies(self):
        """Assemblies Encore makes itself with ffmpeg from the takes' previews, beside ComfyUI's work (one at a
        time). One that cannot (no ffmpeg, a take without preview) fails with the reason (0.50: no other way)."""
        self._sweep_orphans()
        with self.lock:
            if self.paused or any(j.get("local") and j["status"] == "running" for j in self.jobs.values()):
                return
            job = next(
                (self.jobs[i] for i in self.order if i in self.jobs and self.jobs[i]["kind"] == "assemble" and self._ready(self.jobs[i])),
                None,
            )
            if job is None:
                return
            try:
                self._resolve_assembly(job)
            except (StudioError, OSError, ValueError) as exc:
                return self._fail(job, str(exc))
            path = self._project(job["project"])
            ffmpeg, why = assembler.ready_for(path, job, self.studio.config)
            if ffmpeg is None:
                return self._fail(job, why)
            job.update(local=True, status="running", t_start=time.time(), step=_t("assembler.step", pct=0), progress={"value": 0, "max": 100})
            if job["id"] in self.order:
                self.order.remove(job["id"])
            self._save(job["project"])
            self._save_queue()
        threading.Thread(target=self._run_local_assembly, args=(job, path, ffmpeg), daemon=True, name=f"encore-assemble-{job['id']}").start()

    def _run_local_assembly(self, job, path, ffmpeg):
        def progress(share):
            pct = int(100 * share)
            job["step"], job["progress"] = _t("assembler.step", pct=pct), {"value": pct, "max": 100}
        try:
            target = path / "exports" / f"{job['export']}.mp4"
            report = assembler.build(path, job, ffmpeg, target, on_progress=progress, procs=self.local_procs)
            if job["id"] not in self.jobs:          # cancelled meanwhile
                target.unlink(missing_ok=True)
                return
            self._write_export(path, job, report)
            with self.lock:
                job["status"], job["ended"], job["progress"], job["step"] = "done", time.time(), None, None
                self._save(job["project"])
        except Exception as exc:  # noqa: BLE001 - the job shows the error
            if job["id"] in self.jobs:
                self._fail(job, str(exc), exc)
        finally:
            self.wake.set()

    def _write_export(self, path, job, report):
        """The information file of an assembled video (exports/<name>.json and its infos)."""
        info = {
            "name": job["export"],
            "created": time.time(),
            "branch": job.get("branch"),
            "branch_name": job.get("branch_name"),
            "clips": job.get("clips"),
            "first": job.get("first") or 1,
            "takes": {str(k): v for k, v in (job.get("takes") or {}).items()},
            "size": job.get("size"),
            "report": report,
            "prompt_id": job.get("prompt_id"),
            "assembled_by": "ffmpeg",
            # 0.55: what it was made of (to make it again ×f), and an upscaled one's origin
            "assembly": vsr.keep_of(job),
            **({"vsr": job["vsr"], "vsr_of": job.get("vsr_of")} if job.get("vsr") else {}),
        }
        takes.write_json_atomic(path / "exports" / f"{job['export']}.json", info, indent=1)
        try:
            write_infos(path, job, report)
        except Exception as exc:          # never lose a video because of its information file
            print(_t("engine.encore_infos_of_not_written", v0=job["export"], exc=exc), flush=True)

    def _ready(self, job):
        """Can this waiting job be sent? (the generation it continues must be over and harvested)"""
        if job.get("suspended"):
            return False
        for dep in self._deps(job):
            other = self.jobs.get(dep)
            if other is not None and other["status"] != "done":
                return False
            if other is None and dep in (job.get("pending") or {}).values():
                return False          # cannot know its take any more: _sweep_orphans fails it
        return True

    def _sweep_orphans(self):
        """Waiting jobs whose dependency failed (or vanished before giving its take) cannot run: error, with their
        own dependents. Only them: what does not depend on the failed generation keeps going."""
        with self.lock:
            doomed = []
            for jid in self.order:
                job = self.jobs.get(jid)
                if not job:
                    continue
                for dep in self._deps(job):
                    other = self.jobs.get(dep)
                    if (other is not None and other["status"] == "error") or (other is None and dep in (job.get("pending") or {}).values()):
                        clip = other.get("clip") if other else None
                        doomed.append((job, _t("engine.clip_it_depends_on_has_failed_2", clip=clip) if clip else _t("engine.a_generation_it_depends_on_did")))
                        break
        for job, message in doomed:
            if job["status"] in ACTIVE:
                self._fail(job, message)

    def _dispatch_next(self):
        """One job at a time in ComfyUI: when ours are all over, the first ready job of the queue is sent."""
        self._sweep_orphans()
        with self.launch_lock:
            with self.lock:
                if self.paused or any(j.get("dispatched") and j["status"] in ACTIVE for j in self.jobs.values()):
                    return
                if any(j["status"] == "harvest" for j in self.jobs.values()):
                    return
                job = next(
                    (self.jobs[i] for i in self.order if i in self.jobs and self._ready(self.jobs[i]) and self.jobs[i]["kind"] != "assemble"),
                    None,
                )
                if job is None:
                    return
            client = self.client
            self._ensure_socket()
            try:
                answer = (
                    self._dispatch_vsr(client, job)
                    if job["kind"] == "vsr"
                    else self._dispatch_faces(client, job)
                    if job["kind"] == "faces"
                    else self._dispatch_clip(client, job)
                )
            except comfy.ComfyError as exc:
                if exc.unreachable:
                    self._comfy_down()
                    return                              # ComfyUI unreachable: try again later
                return self._fail(job, str(exc), exc)
            except (StudioError, OSError, ValueError) as exc:
                return self._fail(job, str(exc), exc)
            with self.lock:
                job.update(prompt_id=answer["prompt_id"], dispatched=True, dispatched_at=time.time())
                if job["id"] in self.order:
                    self.order.remove(job["id"])
                self._save(job["project"])
                self._save_queue()

    def _fail(self, job, message, exc=None):
        """A job that cannot run: error, and the jobs that depend on it are taken out of the queue."""
        if exc is not None and not isinstance(exc, StudioError):
            job["error_detail"] = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        with self.lock:
            job.update(status="error", error=message)
            dependents = self._dependents(job["id"])
            for jid in dependents:
                self.jobs[jid].update(status="error", error=_failed_dep(job), dep_of=job["id"])
            for jid in [job["id"]] + dependents:
                if jid in self.order:
                    self.order.remove(jid)
            self._save(job["project"])
            self._save_queue()

    def _send_input(self, client, local_file: Path, sha, subfolder, prefix="", job=None):
        """A project file in ComfyUI's input folder, named after its content (sent once; a big file shows its
        progress on the job)."""
        stem, ext = os.path.splitext(local_file.name)
        name = f"{prefix}{stem[:40]}_{sha[:10]}{ext.lower()}"
        key = (self.studio.config["comfy_url"], subfolder, name)
        if self.uploaded.get(key) != sha:
            def progress(sent, total):
                if job is not None and total > 8 * 1024 * 1024:
                    job["step"] = _t("engine.sending_to_comfyui", file=local_file.name, v1=int(100 * sent / total))
            self._put(client, local_file, name, subfolder, "input", progress, named_by_content=True)
            self.uploaded[key] = sha
        return f"{subfolder}/{name}" if subfolder else name

    def _put(self, client, data, name, subfolder, kind, progress=None, named_by_content=False):
        """A file (bytes, or the path of a file) into ComfyUI's input or output folder; returns its path there.
        When ComfyUI's folder is known (configuration) the file is written straight into it: no size limit. Otherwise,
        or if ComfyUI does not see that copy (another input folder, another machine), it goes through ComfyUI's upload
        route, which refuses files over its --max-upload-size (100 MB by default)."""
        rel = f"{subfolder}/{name}" if subfolder else name
        if self._copy_into(client, data, name, subfolder, kind, progress, named_by_content):
            return rel
        try:
            return client.upload(data, name, subfolder, kind, progress=progress)
        except comfy.ComfyError as exc:
            if exc.status == 413:
                size = len(data) if isinstance(data, (bytes, bytearray)) else Path(data).stat().st_size
                label = name if isinstance(data, (bytes, bytearray)) else Path(data).name
                raise StudioError(_t("engine.upload_too_big", file=label, v1=f"{size / 1024 ** 2:.0f}")) from exc
            raise

    def _copy_into(self, client, data, name, subfolder, kind, progress, named_by_content):
        root = comfy_setup.comfy_root(self.studio.config.get("comfy_dir"))
        if root is None:
            return False
        folder = root / kind / subfolder if subfolder else root / kind
        target = folder / name
        try:
            size = len(data) if isinstance(data, (bytes, bytearray)) else Path(data).stat().st_size
            if not (named_by_content and target.is_file() and target.stat().st_size == size):
                folder.mkdir(parents=True, exist_ok=True)
                part = target.with_name(target.name + ".part")
                if isinstance(data, (bytes, bytearray)):
                    part.write_bytes(data)
                else:
                    sent = 0
                    with open(data, "rb") as src, open(part, "wb") as dst:
                        for chunk in iter(lambda: src.read(8 * 1024 * 1024), b""):
                            dst.write(chunk)
                            sent += len(chunk)
                            if progress:
                                progress(sent, size)
                os.replace(part, target)
        except OSError:
            return False
        return client.exists(name, subfolder, kind)
