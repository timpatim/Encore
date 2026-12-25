"""Internal event-following and take/faces/VSR harvesting mixin for Engine."""
from __future__ import annotations

import base64
import os
import time
import traceback

from . import comfy, comfy_setup, faces, latents, log, plans, previews, projects, takes, trash, vsr
from ._engine_queue import ACTIVE, STEP_KEYS, WORK_DIR, _branch, _failed_dep
from .diagnostic import image_size
from .i18n import t as _t
from .projects import StudioError
from .workflows import saved_latent_name


class _HarvestMixin:
    """Polls ComfyUI, handles websocket events, and harvests takes, refined faces, and VSR outputs."""

    def _running_job(self, prompt_id=None):
        with self.lock:
            job = self._by_prompt(prompt_id)
            if job:
                return job
            running = [j for j in self.jobs.values() if j["status"] == "running" and j.get("dispatched")]
            return running[0] if len(running) == 1 else None

    def _keep_preview(self, job, data, mime):
        with self.lock:
            self.previews[job["id"]] = (data, mime)
            job["preview"] = (job.get("preview") or 0) + 1
            job["previewMime"] = mime

    def _logging(self):
        return self.diagnostic is not None and any(j["status"] in ACTIVE for j in self.jobs.values())

    def _on_binary(self, payload):
        info = comfy.parse_binary(payload)
        if self._logging():
            self.diagnostic.binary_message(info, payload)
        if info.get("image"):
            job = self._running_job((info.get("metadata") or {}).get("prompt_id"))
            if job and job["status"] in ACTIVE:
                self._keep_preview(job, info["image"], info.get("mime") or comfy.sniff_mime(info["image"]))

    def _images_in(self, value, found):
        """data:image/... strings inside a JSON message (custom preview widgets send them this way)."""
        if isinstance(value, str) and value.startswith("data:image/") and ";base64," in value:
            head, _, body = value.partition(";base64,")
            try:
                found.append((base64.b64decode(body), head[5:]))
            except ValueError:
                pass
        elif isinstance(value, dict):
            for v in value.values():
                self._images_in(v, found)
        elif isinstance(value, list):
            for v in value:
                self._images_in(v, found)
        return found

    def _on_event(self, msg):
        data = msg.get("data") or {}
        kind = msg.get("type")
        if self._logging():
            self.diagnostic.json_message(msg)
        if kind == "kj_preview_override" and isinstance(data, dict) and data.get("image"):
            try:
                image = base64.b64decode(data["image"])
            except ValueError:
                image = None
            if image:
                mime = data.get("mime") or "image/jpeg"
                if self._logging():
                    saved = self.diagnostic.save_image(image, mime, "kj")
                    self.diagnostic.note(
                        _t(
                            "engine.kjnodes_preview_step_bytes_x_fps",
                            v0=data.get("step"), v1=data.get("total"), mime=mime, v3=len(image),
                            v4=data.get("w"), v5=data.get("h"), v6=data.get("fps"), v7=data.get("audio"),
                        ) + (f" -> {saved}" if saved else "")
                    )
                job = self._running_job()
                if job and job["status"] in ACTIVE:
                    self._keep_preview(job, image, mime)
            return
        if kind not in (
            "status", "progress", "executing", "execution_start", "execution_cached", "executed",
            "execution_success", "execution_error", "execution_interrupted", "progress_state", "crystools.monitor",
        ):
            images = self._images_in(data, [])
            if images:
                job = self._running_job(data.get("prompt_id") if isinstance(data, dict) else None)
                if self._logging():
                    for img, mime in images:
                        saved = self.diagnostic.save_image(img, mime, f"json_{kind}")
                        self.diagnostic.note(
                            _t("engine.image_in_the_json_message_bytes", kind=kind, mime=mime, v2=len(img), v3=image_size(img))
                            + (f" -> {saved}" if saved else "")
                        )
                if job and job["status"] in ACTIVE:
                    self._keep_preview(job, images[-1][0], images[-1][1])
        if kind == "status":
            self.wake.set()
            return
        prompt_id = data.get("prompt_id")
        with self.lock:
            job = self._by_prompt(prompt_id)
            if not job or job["status"] not in ACTIVE:
                return
            now = time.time()
            if kind == "execution_start":
                job["status"] = "running"
                job["step"] = job.get("step") or _t("engine.preparing")
                job.setdefault("t_start", now)
            elif kind == "executing":
                if data.get("node") is None:
                    self.wake.set()
                else:
                    job["status"] = "running"
                    job.setdefault("t_start", now)
                    node = str(data.get("node"))
                    job["step"] = _t(STEP_KEYS[node]) if node in STEP_KEYS else (job.get("step") or _t("engine.preparing"))
                    if node == "25" or (node == "75" and job.get("draft_upscale")):
                        job.setdefault("t_sample", now)
                    elif node in ("26", "27", "28") and job.get("t_sample"):
                        job.setdefault("t_sample_end", now)
            elif kind == "progress":
                job["status"] = "running"
                job.setdefault("t_start", now)
                job["progress"] = {"value": data.get("value"), "max": data.get("max")}
                pnode = str(data.get("node"))
                if (pnode == "25" or (pnode == "75" and job.get("draft_upscale"))) and data.get("value"):
                    job.setdefault("t_sample", now)
                    job["t_step"] = [int(data["value"]), int(data.get("max") or 0), now]
                if pnode in STEP_KEYS:
                    job["step"] = _t(STEP_KEYS[pnode])
            elif kind in ("execution_success", "execution_error", "execution_interrupted"):
                self.wake.set()

    def _poll_loop(self):
        while True:
            self.wake.wait(1.0)
            self.wake.clear()
            try:
                with self.lock:
                    self._sweep_finished()
                self._poll()
            except Exception as exc:  # noqa: BLE001 - keep following
                traceback.print_exc()
                log.error("engine: following the queue failed", exc=exc)
                time.sleep(1.0)

    def _poll(self):
        self._follow()
        self._local_assemblies()
        self._dispatch_next()
        self._notify_sweep()
        self._log_sweep()

    def _follow(self):
        with self.lock:
            active = [j for j in self.jobs.values() if j["status"] in ACTIVE and j.get("dispatched")]
            pending = [j for j in self.jobs.values() if j["status"] == "harvest"]
        if not active and not pending:
            return
        client = self.client
        try:
            state = client.queue_state()
        except comfy.ComfyError as exc:
            if exc.unreachable:
                self._comfy_down()
            return
        running = {row[1] for row in state.get("queue_running") or []}
        queued = {row[1] for row in state.get("queue_pending") or []}
        self._count_foreign(state)
        touched = set()
        for job in active:
            pid = job["prompt_id"]
            if pid in running:
                with self.lock:
                    if job["status"] != "running":
                        job["status"] = "running"
                        job["step"] = job.get("step") or _t("engine.preparing")
                continue
            if pid in queued:
                continue
            try:
                entry = client.history(pid).get(pid)
            except comfy.ComfyError:
                continue
            if job.get("requeue") and entry is not None:       # interrupted by « pause immédiate »
                self._requeue(job)
                continue
            with self.lock:
                if entry is None:
                    job["missing"] = job.get("missing", 0) + 1
                    if job.get("requeue") and job["missing"] >= 2:      # interrupted before it started
                        self._requeue(job)
                        continue
                    restarted = (self.comfy_down_at or 0) > (job.get("dispatched_at") or 0)
                    if job["missing"] >= 5 and restarted and job.get("lost", 0) < 2:   # ComfyUI restarted: its queue is gone
                        job["lost"] = job.get("lost", 0) + 1
                        self._requeue(job)
                        continue
                    if job["missing"] >= 5:
                        job["status"], job["error"] = "error", _t("engine.gone_from_the_comfyui_queue_comfyui")
                        for jid in self._dependents(job["id"]):
                            self.jobs[jid].update(status="error", error=_failed_dep(job), dep_of=job["id"])
                            if jid in self.order:
                                self.order.remove(jid)
                        touched.add((job["project"], _branch(job)))
                    continue
                status = entry.get("status") or {}
                if status.get("status_str") == "error" or not status.get("completed", True):
                    messages = status.get("messages") or []
                    err = next((m[1] for m in messages if m and m[0] == "execution_error"), None)
                    interrupted = any(m and m[0] == "execution_interrupted" for m in messages)
                    if err:
                        trace = err.get("traceback") or []
                        job["error_detail"] = (
                            f"ComfyUI node {err.get('node_id')} ({err.get('node_type')}): {err.get('exception_type', '')} "
                            f"{err.get('exception_message', '')}\n" + ("".join(trace) if isinstance(trace, list) else str(trace))
                        )
                    job["status"] = "error"
                    job["error"] = _t("engine.interrupted") if interrupted and not err else (
                        f"{err.get('node_type', '')} : {err.get('exception_message', _t('engine.error'))}".strip()
                        if err else _t("engine.error")
                    )
                    for jid in self._dependents(job["id"]):
                        self.jobs[jid].update(status="error", error=_failed_dep(job), dep_of=job["id"])
                        if jid in self.order:
                            self.order.remove(jid)
                    self._save_queue()
                else:
                    job["status"] = "harvest"
                    pending.append(job)
                touched.add((job["project"], _branch(job)))
        for job in pending:
            if job.get("kind") == "vsr":
                self._harvest_vsr(client, job)
            elif job.get("kind") == "faces":
                self._harvest_faces(client, job)
            else:
                self._harvest(client, job)
            touched.add((job["project"], _branch(job)))
        with self.lock:
            for name in {n for n, _b in touched}:
                self._save(name)
        for name in {n for n, _b in touched}:
            self._purge_if_idle(client, name)

    @staticmethod
    def _output_video(outputs, node):
        out = outputs.get(node) or {}
        found = [f for f in (out.get("gifs") or out.get("videos") or []) if str(f.get("filename", "")).lower().endswith(".mp4")]
        return found[-1] if found else None

    def _harvest_faces_analysis(self, client, job, outputs, target, ffmpeg, size, count, first, t0, comfy_secs):
        curves, scratch = [], []
        for n, (area, detect) in enumerate(zip(faces.area_nodes(count), faces.detect_nodes(count))):
            found = self._output_video(outputs, area)
            if not found:
                raise StudioError(_t("faces.no_output"))
            measured = target.with_name(f"{target.stem}.area{n}.mp4")
            client.download(found["filename"], found.get("subfolder", ""), str(measured), found.get("type", "output"))
            scratch.append(measured)
            sizes = faces.sizes_from(ffmpeg, measured, size)
            strength, weight = faces.curves(sizes, job["passes"][n]["strength"], job["passes"][n].get("near", faces.LOW_STRENGTH))
            curves.append({"strength": strength, "weight": weight, "sizes": sizes})
            found = self._output_video(outputs, detect)
            if found:
                det_path = target.with_name(f"{target.stem}.detect{first + n}.part.mp4")
                client.download(found["filename"], found.get("subfolder", ""), str(det_path), found.get("type", "output"))
        for f in scratch:
            f.unlink(missing_ok=True)
        log.info(f"faces timing: analysis ComfyUI {comfy_secs:.1f}s, curves {time.time() - t0:.1f}s", **self._log_fields(job))
        with self.lock:
            job.update(phase="refine", curves=curves, status="queued", dispatched=False, prompt_id=None, progress=None, step=_t("faces.analysed"))
            self.order.insert(0, job["id"])
            self._save(job["project"])
            self._save_queue()
        self.wake.set()

    def _harvest_faces_refine(self, client, job, path, index, outputs, target, ffmpeg, size, count, first, t0, comfy_secs):
        final = self._output_video(outputs, faces.OUT_NODE)
        masks = [self._output_video(outputs, n) for n in faces.mask_nodes(count)]
        if not final or not all(masks):
            raise StudioError(_t("faces.no_output"))
        part = target.with_name(target.stem + ".part.mp4")
        client.download(final["filename"], final.get("subfolder", ""), str(part), final.get("type", "output"))
        take_mp4 = takes.take_files(path, index, job["source_take"])[2]
        adding = job.get("how") == "add" and target.is_file()
        mask_new = target.with_name(target.stem + ".mask.part.mp4")
        for n, found in enumerate(masks):
            raw = target.with_name(f"{target.stem}.m{n}.mp4")
            client.download(found["filename"], found.get("subfolder", ""), str(raw), found.get("type", "output"))
            weighed = target.with_name(f"{target.stem}.mw{n}.mp4")
            faces.weighted_mask(ffmpeg, raw, (job.get("curves") or [{}] * count)[n].get("weight") or [], size, weighed)
            raw.unlink()
            if n == 0:
                weighed.replace(mask_new)
            else:
                faces.mask_union(ffmpeg, mask_new, weighed, mask_new)
                weighed.unlink()
        t1 = time.time()
        mixed = target.with_name(target.stem + ".new.mp4")
        faces.compose(ffmpeg, target if adding else take_mp4, part, mask_new, take_mp4, mixed)
        old_mask = faces.mask_of(path, job["source_take"])
        if adding and old_mask.is_file():
            faces.mask_union(ffmpeg, old_mask, mask_new, mask_new)
        if not adding:
            for old in faces.files_of(path, job["source_take"]):
                old.unlink()
        log.info(
            f"faces timing: refinement ComfyUI {comfy_secs:.1f}s, masks {t1 - t0:.1f}s, compose {time.time() - t1:.1f}s",
            **self._log_fields(job),
        )
        mixed.replace(target)
        mask_new.replace(old_mask)
        part.unlink(missing_ok=True)
        for n in range(count):
            got = target.with_name(f"{target.stem}.detect{first + n}.part.mp4")
            if got.is_file():
                got.replace(faces.detect_of(path, job["source_take"], first + n))
        old_curves = ((faces.read_sheet(path, job["source_take"]) or {}).get("curves") or []) if adding else []
        curves = old_curves + [{"strength": c["strength"], "weight": c["weight"], "sizes": c.get("sizes")} for c in job.get("curves") or []]
        takes.write_json_atomic(
            faces.sheet_of(path, job["source_take"]),
            {"faces": job["faces"], "made": time.time(), "size": job.get("size"), "frames": job.get("frames"),
             "curves": curves, "plus": bool(job.get("faces_plus")), "tonematch": bool(job.get("faces_tonematch"))},
            indent=1,
            ensure_ascii=True,
        )
        trash.upscaled_stale(path, job["source_take"])
        with self.lock:
            job["status"], job["ended"], job["progress"] = "done", time.time(), None
            self._record_timing(job)
            self.previews.pop(job["id"], None)

    def _harvest_faces(self, client, job):
        """The analysis: each face's crop window measured on every frame, its two curves (strength of H3, weight of the
        paste) kept on the job, which goes back to the head of the queue for the refinement. The refinement: the version
        comes into the project (faces/): the take's pixels everywhere but the faces (their masks weighed by their
        curves), the take's own sound, its list of faces; a version made larger from the old one goes to the trash."""
        try:
            path = self._project(job["project"])
            entry = client.history(job["prompt_id"]).get(job["prompt_id"]) or {}
            outputs = entry.get("outputs") or {}
            known = plans.records_by_id(path)
            if job["source_take"] not in known:
                raise StudioError(_t("engine.take_no_longer_exists", leaf_id=job["source_take"]))
            index, record = known[job["source_take"]]
            target = faces.file_of(path, job["source_take"])
            target.parent.mkdir(parents=True, exist_ok=True)
            ffmpeg = previews.find_ffmpeg(self.studio.config)
            count = len(job["passes"])
            first = len(job["faces"]) - count + 1
            size = job.get("video_size") or [int(record.get("width") or 0), int(record.get("height") or 0)]
            t0 = time.time()
            comfy_secs = t0 - (job.get("dispatched_at") or t0)
            if job.get("phase") != "refine":
                self._harvest_faces_analysis(client, job, outputs, target, ffmpeg, size, count, first, t0, comfy_secs)
            else:
                self._harvest_faces_refine(client, job, path, index, outputs, target, ffmpeg, size, count, first, t0, comfy_secs)
        except (StudioError, comfy.ComfyError, OSError, ValueError) as exc:
            log.error(f"refined video not collected (try {job.get('harvest_tries', 0) + 1} of 3): {exc}", exc=exc, **self._log_fields(job))
            with self.lock:
                job["harvest_tries"] = job.get("harvest_tries", 0) + 1
                if job["harvest_tries"] >= 3:
                    job["status"], job["error"] = "error", _t("faces.not_collected", exc=exc)
                    self._save_queue()

    def _harvest_vsr(self, client, job):
        """The take's video made larger comes into the project (upscaled/)."""
        try:
            path = self._project(job["project"])
            entry = client.history(job["prompt_id"]).get(job["prompt_id"]) or {}
            out = (entry.get("outputs") or {}).get(vsr.OUT_NODE) or {}
            videos = [f for f in (out.get("gifs") or out.get("videos") or []) if str(f.get("filename", "")).lower().endswith(".mp4")]
            if not videos:
                raise StudioError(_t("vsr.no_output"))
            target = vsr.file_of(path, job["source_take"], job["vsr"])
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.stem + ".part.mp4")
            client.download(videos[-1]["filename"], videos[-1].get("subfolder", ""), str(part), videos[-1].get("type", "output"))
            os.replace(part, target)
            with self.lock:
                job["status"], job["ended"], job["progress"] = "done", time.time(), None
                self._record_timing(job)
                self.previews.pop(job["id"], None)
        except (StudioError, comfy.ComfyError, OSError, ValueError) as exc:
            log.error(f"upscaled video not collected (try {job.get('harvest_tries', 0) + 1} of 3): {exc}", exc=exc, **self._log_fields(job))
            with self.lock:
                job["harvest_tries"] = job.get("harvest_tries", 0) + 1
                if job["harvest_tries"] >= 3:
                    job["status"], job["error"] = "error", _t("vsr.not_collected", exc=exc)
                    self._save_queue()

    def _harvest(self, client, job):
        """A generation over: its latent (MultiRef's file) and its preview (VHS) come into the project, with the
        record Encore writes (0.50: the plugin wrote it before)."""
        name, branch = job["project"], _branch(job)
        try:
            path = self._project(name)
            take_id = job["take_id"]
            entry = client.history(job["prompt_id"]).get(job["prompt_id"]) or {}
            st, meta, mp4 = takes.take_files(path, job["clip"], take_id)
            st.parent.mkdir(parents=True, exist_ok=True)
            sub, file_name = saved_latent_name(job.get("save_prefix") or f"{WORK_DIR}/{name}/takes/{take_id}")
            part = st.with_suffix(".part")
            client.download(file_name, sub, str(part))
            latents.check_av(part)
            os.replace(part, st)
            out = (entry.get("outputs") or {}).get("28") or {}
            videos = [f for f in (out.get("gifs") or out.get("videos") or []) if str(f.get("filename", "")).lower().endswith(".mp4")]
            if videos:
                client.download(videos[-1]["filename"], videos[-1].get("subfolder", ""), str(mp4), videos[-1].get("type", "output"))
            studio = job.get("studio") or {}
            record = {
                "clip": job["clip"], "name": job.get("clip_name") or "", "seed": job.get("seed"), "saved_at": time.time(),
                "fingerprint": job.get("fingerprint"), "frames": job.get("frames"), "width": studio.get("width"),
                "height": studio.get("height"), "refs": studio.get("refs") or {}, "parent": job.get("parent"),
                "notes": job.get("notes") or [],
                "studio": dict(studio, prompt_id=job.get("prompt_id")),
            }
            # 0.53.5: the record and the selection are written under the project's lock (the page may change the
            # selection at the same moment); the downloads above are not (they only make the take's own files)
            with projects.project_lock(name):
                takes.write_json_atomic(meta, record, indent=1)
                # 0.63: a retake: the takes that continued the one it replaces are copied after it
                renamed = self._copy_followers(path, job, take_id) if (job.get("spec") or {}).get("copy") else {}
                try:
                    # the new take is chosen (with its twig), unless the selection is in another branch; after a retake,
                    # the copies of the chain that was chosen after the old take
                    old = takes.read_selection(path)
                    if old.get("branch") in (None, branch):
                        at, chosen = job["clip"], take_id
                        for k in sorted(i for i in old if isinstance(i, int) and i > job["clip"]):
                            if old[k] in renamed:
                                at, chosen = k, renamed[old[k]]
                        takes.select_chain(path, None, at, chosen, branch=branch, fits=plans.fits_map(path))
                except (ValueError, IndexError, KeyError, StudioError):
                    pass
            with self.lock:
                job["status"], job["take"], job["ended"] = "done", take_id, time.time()
                for other in self.jobs.values():               # planned assemblies waiting for this take
                    pending = other.get("pending") or {}
                    for clip_key, jid in list(pending.items()):
                        if jid == job["id"]:
                            other["takes"][clip_key] = take_id
                            del pending[clip_key]
                            self._save(other["project"])
                self._record_timing(job)
                job["progress"] = None
                self.previews.pop(job["id"], None)
        except (StudioError, comfy.ComfyError, OSError, ValueError) as exc:
            log.error(f"take not collected (try {job.get('harvest_tries', 0) + 1} of 3): {exc}", exc=exc, **self._log_fields(job))
            with self.lock:
                job["harvest_tries"] = job.get("harvest_tries", 0) + 1
                if job["harvest_tries"] >= 3:
                    job["status"], job["error"] = "error", _t("engine.cannot_collect_the_take", exc=exc)

    def _copy_followers(self, path, job, new_id):
        """0.63: after a retake, its copies of the takes that continued the take it replaces (chosen at the launch:
        the tree or the selected chain), each after the copy before it, with their versions and the plans after them
        (the old take's goes to the new one). Returns {old id: copy id} (the old take: the new one)."""
        spec = job.get("spec") or {}
        old_id = (spec.get("end_lock") or {}).get("take")
        branch = _branch(job)
        known = plans.records_by_id(path)
        renamed = {old_id: new_id}
        for tid in (spec.get("copy") or {}).get("ids") or []:
            if tid not in known or known[tid][1].get("parent") not in renamed:
                continue            # deleted since, or what it continued was not copied
            try:
                renamed[tid] = takes.copy_take(path, known[tid][0], tid, branch, renamed, line=False)
            except (OSError, ValueError) as exc:
                log.error(f"retake: copy of {tid} failed: {exc}", exc=exc, **self._log_fields(job))
        plans.copy_suites(path, renamed)
        with self.lock:
            job["copied"] = len(renamed) - 1
        return {k: v for k, v in renamed.items() if k != old_id}

    def _purge_if_idle(self, client, name, branch=None):
        """When no generation of the project is waiting any more, what it left in ComfyUI's output folder (its takes,
        previews and the latents sent to be continued) is removed: they are in the project. Only when ComfyUI's
        folder is known (welcome screen): ComfyUI has no route to delete files, so with a ComfyUI elsewhere they
        stay (the project settings say so)."""
        if not self.studio.config.get("purge_comfy_copy", True):
            return
        root = comfy_setup.comfy_root(self.studio.config.get("comfy_dir"))
        if root is None:
            return
        with self.launch_lock:
            with self.lock:
                mine = [j for j in self.jobs.values() if j["project"] == name]
                if any(j["status"] in ACTIVE + ("harvest",) for j in mine):
                    return
                # takes whose copy into the project failed are kept (their files can still be fetched by hand)
                keep = {j["take_id"] for j in mine if j.get("harvest_tries") and j.get("take_id")}
            folder = root / "output" / WORK_DIR / name
            for kind in ("takes", "previews", "latents", "upscaled"):
                for file in (folder / kind).glob("*") if (folder / kind).is_dir() else []:
                    if file.is_file() and not any(file.name.startswith(t) for t in keep):
                        try:
                            file.unlink()
                        except OSError:
                            pass
            url = self.studio.config.get("comfy_url")
            for key in [k for k in self.uploaded if k[0] == url and k[1] == f"{WORK_DIR}/{name}/latents"]:
                self.uploaded.pop(key, None)
