"""Encore - generations: the Studio decides, ComfyUI only computes.

For each generation the Studio (0.50: without the ComfyUI-H3-ClipPlan plugin)
  1. composes the clip's H3 prompt and prepares its files with ffmpeg (prepare.py: voices cut to H3's limits,
     the song shifted on the plan's timeline, the end of the start video or the slice of the edited video);
  2. sends them to ComfyUI, with the latent of the take it continues;
  3. builds the workflow (ComfyUI's own nodes, MultiRef, VHS: workflows.clip_workflow) and queues it; ComfyUI does
     all the inference;
  4. follows it (websocket for the progress, /queue and /history for the end);
  5. fetches the new take (latent, preview) into the project, writes its record and chooses it.

ComfyUI's side, under names of its own:
    input/encore/<project>/ (pictures), input/encore_<project>_* (voices, song, pieces of video)
    output/encore/<project>/ (latents sent, takes and previews made)
When no generation of the project is waiting any more, Encore empties it (configurable), when it knows ComfyUI's
folder: ComfyUI cannot delete files through its API.
"""
from __future__ import annotations

from .i18n import t as _t
import base64
import json
import os
import random
import threading
import traceback
import time
import uuid
from pathlib import Path

from . import assembler, comfy, comfy_setup, faces, latents, log, notify, plan_core, plans, prepare, previews, projects, sigmas, takeplan, takes, trash, vsr
from .diagnostic import Diagnostic, image_size
from .exports import export_name, write_infos
from .projects import StudioError
from .workflows import (clip_needs, clip_workflow, kj_frames_value, latent_frames, missing_nodes, ref_inputs,
                        saved_latent_name, upscale_plan)

# ComfyUI's side (0.50): input/encore/<project>/ (pictures), input/encore_<project>_* (voices, song, pieces of video),
# output/encore/<project>/latents (takes continued), takes, previews (what a generation makes, fetched at its end)
WORK_DIR = "encore"
STEP_KEYS = {"20": "engine.preparing", "19": "engine.preparing", "25": "engine.generating", "26": "engine.saving",
             "27": "engine.decoding", "28": "engine.preview"}
ACTIVE = ("queued", "running")


# --------------------------------------------------------------------------- engine
FINISHED_MAX = 200      # 0.57: the finished generations the queue keeps (in memory: empty again after a restart)


def _failed_dep(job):
    """Error message of a job that waited for `job`, which failed."""
    if job.get("kind") == "clip" and job.get("clip"):
        return _t("engine.clip_it_depends_on_has_failed", v0=job['clip'])
    return _t("engine.the_generation_it_depended_on_did")


def _ranges(numbers):
    """[3, 4, 5, 9] -> "3 à 5, 9" """
    runs = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(f"{a}" if a == b else _t("engine.to", a=a, b=b) for a, b in runs)


class Engine:
    def __init__(self, studio):
        self.studio = studio
        self.lock = threading.RLock()
        self.launch_lock = threading.RLock()
        # 0.52.1: the same client id from one start to the next (kept in config.json): ComfyUI tells the progress of a
        # generation only to the client that queued it, and tells it the node running again when it reconnects
        self.client_id = str(studio.config.get("comfy_client_id") or "")
        if not self.client_id.startswith("encore-"):
            self.client_id = "encore-" + uuid.uuid4().hex
            studio.config["comfy_client_id"] = self.client_id
            try:
                projects.save_config(studio.config_path, studio.config)
            except OSError:
                pass
        plans.PENDING = self._pending_takes      # a twig (the selection) can go through a take still being made
        self.jobs = {}              # job id -> job (job["prompt_id"]: its prompt in ComfyUI once dispatched)
        self.order = []             # ids of the jobs waiting in the Studio's own queue, in order (all projects)
        self.paused = False         # nothing new is sent to ComfyUI
        self.loaded = set()         # projects whose jobs.json was read
        self.comfy_down_at = None   # last time ComfyUI did not answer while jobs were running there
        self.uploaded = {}          # (comfy url, subfolder, name) -> sha already sent
        self.socket = None
        self.socket_url = None
        self.info = None
        self.info_time = 0
        self.previews = {}          # prompt id -> (image bytes, mime type)
        self.finished = []          # 0.57: what ended (done, error, cancelled), newest first, in memory only (FINISHED_MAX)
        self.local_procs = {}       # job id -> ffmpeg process of an assembly made by Encore
        self.diagnostic = Diagnostic(Path(studio.config_path).resolve().parent) if studio.config.get("diagnostic_preview", False) else None
        self.wake = threading.Event()
        self._load_queue()
        self.listener = notify.Listener(lambda: self.studio.config, self.notify_state)     # 0.52: « 📊 State »
        self.poller = threading.Thread(target=self._poll_loop, daemon=True, name="encore-poll")
        self.poller.start()

    # ------------------------------------------------------------------ helpers
    @property
    def client(self):
        return comfy.ComfyClient(self.studio.config["comfy_url"])

    def _project(self, name):
        return projects.project_dir(self.studio.root, name)

    def _comfy_down(self):
        """ComfyUI does not answer: it may come back restarted, or reinstalled with empty folders. A job gone from
        its queue after this was lost by the restart, and what Encore sent it before is sent again."""
        with self.lock:
            if not self.comfy_down_at or time.time() - self.comfy_down_at > 60:
                log.warning("ComfyUI does not answer", url=self.studio.config.get("comfy_url"))
            self.comfy_down_at = time.time()
            self.uploaded.clear()

    def _ensure_socket(self):
        url = self.studio.config["comfy_url"]
        if self.socket and self.socket_url == url and self.socket.is_alive():
            return
        if self.socket:
            self.socket.stop()
        self.socket = comfy.EventSocket(url, self.client_id, self._on_event, on_binary=self._on_binary, on_state=self._socket_state)
        self.socket_url = url
        self.socket.start()

    def _socket_state(self, connected):
        with self.lock:
            active = [j["id"] for j in self.jobs.values() if j["status"] in ACTIVE and j.get("dispatched")]
        (log.info if connected else log.warning)(f"ComfyUI event connection {'opened' if connected else 'lost'}",
                                                 url=self.socket_url, client=self.client_id, jobs_sent=",".join(active))

    def _object_info(self, force=False):
        if force or not self.info or time.time() - self.info_time > 60:
            self.info = self.client.object_info()
            self.info_time = time.time()
        return self.info

    # ------------------------------------------------------------------ persistence of the jobs
    def _jobs_file(self, name):
        return self._project(name) / "jobs.json"

    def _load(self, name):
        if name in self.loaded:
            return
        self.loaded.add(name)
        try:
            data = json.loads(self._jobs_file(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for job in data.get("jobs") or []:
            if job.get("id") and job["id"] not in self.jobs:
                job["progress"] = None
                if job.get("local") and job["status"] in ACTIVE:     # Encore closed during its own assembly
                    job.update(status="queued", local=None, step=None)
                if "dispatched" not in job:         # jobs of earlier versions: sent to ComfyUI at once
                    job["dispatched"], job["prompt_id"] = True, job["id"]
                self.jobs[job["id"]] = job
                if not job.get("dispatched") and job["status"] in ACTIVE and job["id"] not in self.order:
                    self.order.append(job["id"])
        mine = [j for j in self.jobs.values() if j["project"] == name and j["status"] in ACTIVE + ("harvest",)]
        if mine:
            log.info(f"jobs taken over from the last run: {len(mine)}", project=name,
                     jobs=", ".join(f"{j['id']}:{j.get('kind')}{j.get('clip') or ''}:{j['status']}{':sent' if j.get('dispatched') else ''}" for j in mine))
        if any(j["status"] in ACTIVE for j in self.jobs.values()):
            self._ensure_socket()
            self.wake.set()

    def _save(self, name):
        keep = [{k: v for k, v in j.items() if k != "progress"} for j in self.jobs.values()
                if j["project"] == name and j["status"] in ACTIVE + ("harvest",)]
        path = self._jobs_file(name)
        try:
            if keep:
                tmp = path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps({"jobs": keep}, indent=1, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)
            elif path.exists():
                path.unlink()
        except OSError:
            pass

    def _queue_file(self):
        return Path(self.studio.config_path).resolve().parent / "queue.json"

    def _load_queue(self):
        """The Studio's queue (all projects): order of the waiting jobs, pause."""
        try:
            data = json.loads(self._queue_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.paused = bool(data.get("paused"))
        wanted = [(p, i) for p, i in data.get("order") or []]
        for project in dict.fromkeys(p for p, _i in wanted):
            try:
                self._load(project)
            except Exception:  # noqa: BLE001 - a project that cannot be read
                continue
        known = [i for _p, i in wanted if i in self.jobs and not self.jobs[i].get("dispatched") and self.jobs[i]["status"] in ACTIVE]
        self.order = known + [i for i in self.order if i not in known]

    def _save_queue(self):
        data = {"paused": self.paused, "order": [[self.jobs[i]["project"], i] for i in self.order if i in self.jobs]}
        try:
            tmp = self._queue_file().with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            os.replace(tmp, self._queue_file())
        except OSError:
            pass

    def _by_prompt(self, prompt_id):
        if not prompt_id:
            return None
        return next((j for j in self.jobs.values() if j.get("prompt_id") == prompt_id), None)

    # ------------------------------------------------------------------ the Studio's queue
    @staticmethod
    def _deps(job):
        """The jobs this one waits for: the generation it continues, and for a planned assembly every generation
        that makes one of its takes."""
        return [d for d in [job.get("parentJob")] + list(job.get("waitFor") or []) if d]

    def _dependents(self, job_id):
        """Jobs waiting for this one (and those waiting for them)."""
        out, todo = [], [job_id]
        while todo:
            current = todo.pop()
            for j in self.jobs.values():
                if current in self._deps(j) and j["status"] in ACTIVE and j["id"] not in out:
                    out.append(j["id"])
                    todo.append(j["id"])
        return out

    def _group_root(self, job):
        """First job of the group: going up the parents still waiting in the queue. A lot (what a ▶▶ launched, with
        its assembly) is one group whatever the links inside it."""
        if job.get("lot"):
            return "L" + job["lot"]
        seen = set()
        while job.get("parentJob") in self.order and job["parentJob"] not in seen:
            seen.add(job["parentJob"])
            job = self.jobs[job["parentJob"]]
        return job["id"]

    def _groups(self):
        """[(root id, [job ids in order])] for the waiting jobs."""
        groups, index = [], {}
        for jid in self.order:
            job = self.jobs.get(jid)
            if not job:
                continue
            root = self._group_root(job)
            if not job.get("lot"):
                top = job
                while top.get("parentJob") in self.jobs and not top.get("lot"):
                    top = self.jobs[top["parentJob"]]
                if top.get("lot") and top["id"] in self.order:
                    root = "L" + top["lot"]
            if root not in index:
                index[root] = len(groups)
                groups.append((root, []))
            groups[index[root]][1].append(jid)
        return groups

    def _enqueue(self, job):
        """A new job: after the last job of its group when it depends on a waiting one, else at the end."""
        parent = job.get("parentJob")
        if parent in self.jobs and self.jobs[parent].get("lot") and not job.get("lot") and parent in self.order:
            job["lot"], job["lot_label"] = self.jobs[parent]["lot"], self.jobs[parent].get("lot_label")
        if job.get("lot"):
            members = [i for i in self.order if self.jobs.get(i, {}).get("lot") == job["lot"]]
            if members and job.get("kind") == "assemble" and parent:
                # an assembly planned on a waiting generation of the lot: right after it, not after the whole lot
                at = self.order.index(parent) + 1 if parent in self.order else self.order.index(members[0])
                self.order.insert(at, job["id"])
                job["suspended"] = bool(self.jobs[members[0]].get("suspended"))
            elif members:
                self.order.insert(max(self.order.index(m) for m in members) + 1, job["id"])
                job["suspended"] = bool(self.jobs[members[0]].get("suspended"))
            else:
                self.order.append(job["id"])
            self._save_queue()
            return
        if parent in self.order:
            root = self._group_root(self.jobs[parent])
            members = dict(self._groups()).get(root, [])
            position = max(self.order.index(m) for m in members) + 1
            self.order.insert(position, job["id"])
            job["suspended"] = bool(self.jobs[parent].get("suspended"))
        else:
            self.order.append(job["id"])
        self._save_queue()

    def queue_state(self):
        """Everything the generation manager shows (all projects)."""
        with self.lock:
            now = time.time()
            estimates = self._estimates(now)
            branch_names = {}
            def describe(job):
                key = job["project"]
                if key not in branch_names:
                    try:
                        branch_names[key] = {b["id"]: (b["name"], b.get("color")) for b in projects.read_meta(self._project(key))["branches"]}
                    except Exception:  # noqa: BLE001
                        branch_names[key] = {}
                name, color = branch_names[key].get(job.get("branch"), (job.get("branch_name") or job.get("branch"), None))
                return dict(self._public(job), **estimates.get(job["id"], {}), project=job["project"], branch_name=name,
                            branch_color=color, dependents=len(self._dependents(job["id"])))
            sent = [describe(j) for j in sorted(self.jobs.values(), key=lambda j: j.get("dispatched_at", 0))
                    if j.get("dispatched") and j["status"] in ACTIVE + ("harvest",)]
            groups = [{"id": root, "suspended": all(self.jobs[i].get("suspended") for i in ids),
                       "label": next((self.jobs[i].get("lot_label") for i in ids if self.jobs[i].get("lot_label")), None),
                       "jobs": [describe(self.jobs[i]) for i in ids]} for root, ids in self._groups()]
            errors = [{"id": j["id"], "project": j["project"], "clip": j.get("clip"), "kind": j["kind"], "error": j.get("error")}
                      for j in self.jobs.values() if j["status"] == "error"]
            self._sweep_finished()
            finished = [dict(e) for e in self.finished]
        return {"paused": self.paused, "comfy_foreign": getattr(self, "comfy_foreign", 0), "sent": sent, "groups": groups, "waiting": sum(len(g["jobs"]) for g in groups), "errors": errors,
                "finished": finished,
                "socket": bool(self.socket and self.socket.connected)}

    # ------------------------------------------------------------------ 0.57: the finished generations
    def _finished_entry(self, job, status=None, names=None):
        """What the queue shows of a job that ended: enough to show it (and its video) when the job itself is gone."""
        st = job.get("studio") or {}
        status = status or job["status"]
        ended = job.get("ended") or time.time()
        began = job.get("t_start") or job.get("dispatched_at") or job.get("created") or ended
        names = names if names is not None else {}
        key = job["project"]
        if key not in names:
            try:
                names[key] = {b["id"]: (b["name"], b.get("color")) for b in projects.read_meta(self._project(key))["branches"]}
            except Exception:  # noqa: BLE001
                names[key] = {}
        bname, color = names[key].get(job.get("branch"), (job.get("branch_name") or job.get("branch"), None))
        out = {"id": job["id"], "project": job["project"], "kind": job["kind"], "status": status, "clip": job.get("clip"),
               "clips": job.get("clips"), "first": job.get("first"), "branch": job.get("branch"), "branch_name": bname,
               "branch_color": color, "take": job.get("take") or job.get("take_id"), "export": job.get("export"),
               "vsr": job.get("vsr"), "vsr_of": job.get("vsr_of"), "source_take": job.get("source_take"),
               "faces": len(job.get("faces") or []) or None,
               "lot_label": job.get("lot_label"), "seed": job.get("seed"), "error": job.get("error") if status == "error" else None,
               "created": job.get("created"), "ended": ended, "took": max(0.0, ended - began) if status == "done" else None,
               "frames": job.get("frames"), "upscale": job.get("upscale"), "loras": job.get("loras"),
               "parentToken": job.get("parentToken"), "file": None, "record": None}
        if status == "done":
            if job["kind"] == "clip" and out["take"] and job.get("clip"):
                out["file"] = f"takes/clip_{int(job['clip']):03d}/{out['take']}.mp4"
                out["record"] = {"id": out["take"], "clip": int(job["clip"]), "frames": job.get("frames"), "seed": job.get("seed"),
                                 "studio": {k: st.get(k) for k in ("context", "tail", "portion", "branch", "raw_start") if st.get(k) is not None}}
            elif job["kind"] == "assemble" and job.get("export"):
                out["file"] = f"exports/{job['export']}.mp4"
            elif job["kind"] == "vsr" and job.get("source_take") and job.get("vsr"):
                out["file"] = f"{vsr.DIR}/{job['source_take']}_x{int(job['vsr'])}.mp4"
            elif job["kind"] == "faces" and job.get("source_take"):
                out["file"] = f"{faces.DIR}/{job['source_take']}.mp4"
        return out

    def _sweep_finished(self):
        """(lock held) The jobs that ended since the last look join the finished list (once each)."""
        names = {}
        for job in sorted(self.jobs.values(), key=lambda j: j.get("ended") or 0):
            if job["status"] in ("done", "error") and not job.get("listed"):
                job["listed"] = True
                self.finished.insert(0, self._finished_entry(job, names=names))
        del self.finished[FINISHED_MAX:]

    def finished_list(self):
        with self.lock:
            self._sweep_finished()
            return [dict(e) for e in self.finished]

    def finished_clear(self):
        with self.lock:
            self._sweep_finished()
            self.finished.clear()
            log.info("queue: the finished list was cleared")
        return self.queue_state()

    def queue_pause(self, mode):
        """mode "after": the job running ends, nothing else starts; "now": it is interrupted and goes back to the
        head of the queue (it will start again from the beginning, same seed)."""
        with self.lock:
            self.paused = True
            self._save_queue()
            sent = [j for j in self.jobs.values() if j.get("dispatched") and j["status"] in ACTIVE] if mode == "now" else []
        if sent:
            client = self.client
            try:
                state = client.queue_state()
                running = {row[1] for row in state.get("queue_running") or []}
                waiting = [j["prompt_id"] for j in sent if j["prompt_id"] not in running]
                if waiting:
                    client.delete_queued(waiting)
                for job in sent:
                    if job["prompt_id"] in running:
                        job["requeue"] = True
                        client.interrupt(job["prompt_id"])
                    else:
                        self._requeue(job)
            except comfy.ComfyError as exc:
                raise StudioError(str(exc)) from exc
        self.wake.set()
        return self.queue_state()

    def queue_resume(self):
        with self.lock:
            self.paused = False
            self._save_queue()
        self.wake.set()
        return self.queue_state()

    def _requeue(self, job):
        """A job interrupted by a pause: back to the head of the queue, as it was when it was launched."""
        with self.lock:
            for key in ("prompt_id", "t_start", "t_sample", "t_step", "t_sample_end", "requeue", "missing", "dispatched_at"):
                job.pop(key, None)
            job.update(status="queued", dispatched=False, progress=None, step=None, error=None, preview=None)
            self.previews.pop(job["id"], None)
            if job["id"] not in self.order:
                self.order.insert(0, job["id"])
            self._save(job["project"])
            self._save_queue()

    def queue_move(self, group, before=None):
        """Moves a whole group before another one (None: at the end). The order inside a group never changes."""
        with self.lock:
            groups = self._groups()
            ids = dict(groups).get(group)
            if not ids:
                raise StudioError(_t("engine.this_group_is_no_longer_in"))
            rest = [(r, m) for r, m in groups if r != group]
            position = next((n for n, (r, _m) in enumerate(rest) if r == before), len(rest))
            rest.insert(position, (group, ids))
            self.order = [i for _r, members in rest for i in members]
            self._save_queue()
        self.wake.set()
        return self.queue_state()

    def queue_suspend(self, group, suspended):
        with self.lock:
            ids = dict(self._groups()).get(group)
            if not ids:
                raise StudioError(_t("engine.this_group_is_no_longer_in"))
            for jid in ids:
                self.jobs[jid]["suspended"] = bool(suspended)
            for name in {self.jobs[i]["project"] for i in ids}:
                self._save(name)
        self.wake.set()
        return self.queue_state()

    def queue_cancel(self, ids):
        """Cancels jobs of any project, and the jobs that depend on them."""
        with self.lock:
            names = {self.jobs[i]["project"] for i in ids if i in self.jobs}
        for name in names:
            self.cancel(name, [i for i in ids if i in self.jobs and self.jobs[i]["project"] == name])
        return self.queue_state()

    # ------------------------------------------------------------------ public API
    def list_jobs(self, name):
        with self.lock:
            self._load(name)
            now = time.time()
            self._sweep_finished()
            for jid in [j for j, job in self.jobs.items() if job["status"] == "done" and now - job.get("ended", now) > 60]:
                del self.jobs[jid]
            estimates = self._estimates(now)
            jobs = [dict(self._public(j), **estimates.get(j["id"], {})) for j in self.jobs.values() if j["project"] == name]
        jobs.sort(key=lambda j: j["created"])
        return {"jobs": jobs, "socket": bool(self.socket and self.socket.connected), "paused": self.paused}

    # ------------------------------------------------------------------ time estimates
    # Durations of past generations, per unit of work (pixels x frames), kept next to config.json:
    #   prep  seconds before sampling starts (models, encoding)      - not scaled
    #   step  seconds per sampling step and per unit
    #   post  seconds after sampling (decoding, preview, copy) per unit
    #   unit  seconds per unit for an assembly
    def _timings_path(self):
        return Path(self.studio.config_path).resolve().parent / "timings.json"

    def _timings(self):
        if getattr(self, "_timings_cache", None) is None:
            try:
                self._timings_cache = json.loads(self._timings_path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._timings_cache = {"clip": [], "assemble": []}
        return self._timings_cache

    def _record_timing(self, job):
        units, end = job.get("units"), job.get("ended") or time.time()
        if not units or not job.get("t_start"):
            return
        data = self._timings()
        if job.get("kind") in ("assemble", "vsr", "faces"):
            entry = {"unit": (end - job["t_start"]) / units}
            data.setdefault(job["kind"], []).append(entry)
        elif job.get("upscale"):
            data.setdefault("clip_upscale", []).append({"unit": (end - job["t_start"]) / units})
        else:
            if not (job.get("t_sample") and job.get("t_sample_end") and job.get("steps")):
                return
            entry = {"prep": job["t_sample"] - job["t_start"],
                     "step": (job["t_sample_end"] - job["t_sample"]) / job["steps"] / units,
                     "post": (end - job["t_sample_end"]) / units}
            data.setdefault("clip", []).append(entry)
        for key in ("clip", "assemble", "clip_upscale", "vsr", "faces"):
            data[key] = data.get(key, [])[-30:]
        try:
            self._timings_path().write_text(json.dumps(data, indent=0), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _median(values):
        values = sorted(v for v in values if v is not None and v >= 0)
        return values[len(values) // 2] if values else None

    def _total_estimate(self, job):
        """Expected duration of a whole job, from past ones (None if unknown)."""
        data, units = self._timings(), job.get("units")
        if not units:
            return None
        if job.get("kind") in ("assemble", "vsr", "faces") or job.get("upscale"):
            key = job["kind"] if job.get("kind") in ("assemble", "vsr", "faces") else "clip_upscale"
            unit = self._median([e.get("unit") for e in data.get(key, [])])
            return unit * units if unit is not None else None
        prep = self._median([e.get("prep") for e in data.get("clip", [])])
        step = self._median([e.get("step") for e in data.get("clip", [])])
        post = self._median([e.get("post") for e in data.get("clip", [])])
        if None in (prep, step, post):
            return None
        return prep + step * units * int(job.get("steps") or 0) + post * units

    def _count_foreign(self, state):
        """ComfyUI may run work of its own (or of another app): count what is ahead of each job sent by Encore."""
        mine = {j["prompt_id"] for j in self.jobs.values() if j.get("prompt_id")}
        rows = [(-1, r[1]) for r in state.get("queue_running") or []] + [(r[0], r[1]) for r in state.get("queue_pending") or []]
        foreign = [(n, pid) for n, pid in rows if pid not in mine]
        self.comfy_foreign = len(foreign)
        with self.lock:
            for job in self.jobs.values():
                if not job.get("dispatched") or job["status"] not in ACTIVE:
                    continue
                own = next((n for n, pid in rows if pid == job.get("prompt_id")), None)
                job["comfy_ahead"] = 0 if own is None or own == -1 else sum(1 for n, _pid in foreign if n < own)

    def _remaining(self, job, now):
        """Seconds left for a running job (None if unknown)."""
        data, units = self._timings(), job.get("units") or 0
        post = self._median([e.get("post") for e in data.get("clip", [])])
        if job.get("kind") in ("assemble", "vsr", "faces") or job.get("upscale"):
            total = self._total_estimate(job)
            return max(0.0, total - (now - job.get("t_start", now))) if total is not None else None
        if job.get("t_sample_end"):
            return max(0.0, post * units - (now - job["t_sample_end"])) if post is not None else None
        t_step = job.get("t_step")
        if t_step and job.get("t_sample") and t_step[0] > 0:
            value, top, at = t_step
            per_step = (at - job["t_sample"]) / value
            left = per_step * max(0, top - value) - (now - at)
            return max(0.0, left) + (post * units if post is not None else 0.0)
        total = self._total_estimate(job)
        if total is None:
            return None
        return max(0.0, total - (now - job.get("t_start", now)))

    def _estimates(self, now):
        """{job id: {"eta": seconds left} or {"start_in": seconds}} for the Studio's jobs, in queue order."""
        out, ahead = {}, 0.0
        sent = sorted((j for j in self.jobs.values() if j["status"] in ACTIVE and j.get("dispatched")),
                      key=lambda j: (j["status"] != "running", j.get("dispatched_at", 0)))
        waiting = [self.jobs[i] for i in self.order if i in self.jobs and not self.jobs[i].get("suspended")]
        active = sent + ([] if self.paused else waiting)
        known, lower = True, False
        for job in active:
            if job["status"] == "running":
                left = self._remaining(job, now)
                if left is None:
                    known = False
                else:
                    out[job["id"]] = {"eta": round(left)}
                    ahead += left
            else:
                if job.get("comfy_ahead"):
                    lower = True       # ComfyUI has other work before it: the estimates become a minimum
                if known:
                    out[job["id"]] = {"start_in": round(ahead)}
                    if lower:
                        out[job["id"]]["at_least"] = True
                total = self._total_estimate(job)
                if total is None:
                    known = False
                else:
                    ahead += total
        return out

    @staticmethod
    def _public(job):
        out = {k: job.get(k) for k in ("id", "kind", "clip", "token", "parentToken", "parentJob", "status", "progress", "step",
                                       "error", "take", "created", "seed", "preview", "previewMime", "branch",
                                       "clips", "first", "export", "eta", "start_in", "takes", "upscale", "suspended", "take_id", "leaf",
                                       "frames", "loras", "lot", "waitFor", "comfy_ahead", "at_least",
                                       "vsr", "vsr_of", "source_take", "lot_label", "copied")}
        out["dispatched"] = bool(job.get("dispatched"))
        retake = ((job.get("spec") or {}).get("end_lock") or {}).get("take")
        if retake:          # 0.63: ↻ refaire en gardant la suite
            out["retake_of"] = retake
            out["retake_copies"] = len(((job.get("spec") or {}).get("copy") or {}).get("ids") or [])
        if job.get("kind") == "faces":
            out["faces"] = len(job.get("faces") or [])
        out["predecessor"] = (job.get("studio") or {}).get("predecessor")
        if job.get("kind") == "clip" and job.get("take_id"):
            # the take this generation will make, as far as it is known: ↻ « new take » works before it is finished
            st = job.get("studio") or {}
            out["record"] = {"id": job["take_id"], "seed": job.get("seed"), "pending": True,
                             "studio": {k: st.get(k) for k in ("branch", "portion", "predecessor", "extra_loras", "upscale", "line", "retake_of")
                                        if st.get(k) is not None}}
        if job.get("pending"):
            out["waiting_for"] = _t("engine.waiting_for_clips", count=len(job["pending"]), clips=_ranges(sorted(int(k) for k in job["pending"])))
        return out

    def preview(self, name, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["project"] != name:
                return None
            return self.previews.get(job_id)

    def remove(self, name, job_id):
        with self.lock:
            self._sweep_finished()
            job = self.jobs.get(job_id)
            if job and job["project"] == name and job["status"] not in ACTIVE:
                del self.jobs[job_id]
                self._save(name)
                log.info(f"job removed from the list ({job['status']})", **self._log_fields(job))
        return self.list_jobs(name)

    def cancel(self, name, ids):
        """Take queued generations out of ComfyUI's queue, interrupt the running one."""
        with self.lock:
            wanted = [i for i in ids if i in self.jobs and self.jobs[i]["project"] == name]
            for i in list(wanted):                       # what depends on a cancelled job cannot run any more
                wanted += [d for d in self._dependents(i) if d not in wanted]
            targets = [self.jobs[i] for i in wanted]
        for job in targets:
            log.info(f"job cancelled ({job['status']})", **self._log_fields(job))
        sent = [j for j in targets if j.get("dispatched") and j["status"] in ACTIVE]
        client = self.client
        if sent:
            try:
                state = client.queue_state()
                now_running = {row[1] for row in state.get("queue_running") or []}
                queued = [j["prompt_id"] for j in sent if j["prompt_id"] not in now_running]
                if queued:
                    client.delete_queued(queued)
                for j in sent:
                    if j["prompt_id"] in now_running:
                        client.interrupt(j["prompt_id"])
            except comfy.ComfyError as exc:
                raise StudioError(str(exc)) from exc
        for job in targets:
            proc = self.local_procs.get(job["id"])
            if proc is not None:
                try:
                    proc.kill()
                except OSError:
                    pass
        with self.lock:
            names = {}
            for job in targets:
                if job["status"] in ACTIVE + ("harvest",) and not job.get("listed"):     # 0.57: in the finished list
                    job["listed"] = True
                    self.finished.insert(0, self._finished_entry(job, "cancelled", names))
            del self.finished[FINISHED_MAX:]
            for job in targets:
                self.jobs.pop(job["id"], None)
                self.previews.pop(job["id"], None)
                if job["id"] in self.order:
                    self.order.remove(job["id"])
            self._save(name)
            self._save_queue()
        self.wake.set()
        return self.list_jobs(name)

    def generate(self, name, clip_index, after=None, plan_from=None, entry=None, seed=None, branch=None, loras=None,
                 upscale_settings=None, edit_instruction=None, line=False):
        """A new take of clip clip_index (chantier A).
        after: the take of the previous clip it follows (a take, or the take id of a generation still waiting);
        None for clip 1. plan_from: the leaf of the twig whose plan gives the clip (when entry is None) and the
        suite of the new take; by default the twig ending with `after` (« clip suivant »), or the master plan.
        entry: the clip as set in the launch panel. seed: None = random. loras / upscale_settings: None = the
        branch's. edit_instruction: None = that of the plan. line: a cell of the master line (0.48): the clip of the
        master plan, after the take of the line for the clip before (entry, plan_from and after are not used)."""
        with self.launch_lock:
            return self._generate(name, int(clip_index), (after or "").strip() or None, (plan_from or "").strip() or None,
                                  entry, None if seed in (None, "") else int(seed), branch or None, loras,
                                  upscale_settings, edit_instruction, line=bool(line))

    # ------------------------------------------------------------------ 0.63: ↻ refaire en gardant la suite
    def _retake_target(self, name, take_id):
        """What a retake of take_id keeps: {"index", "record", "branch", "after", "children", "tree", "line", "context",
        "tail", "frames"} or raises StudioError with the reason it cannot be made (the button says it)."""
        path = self._project(name)
        known = plans.records_by_id(path)
        if take_id not in known:
            raise StudioError(_t("engine.retake_unknown", take=take_id))
        index, record = known[take_id]
        st = record.get("studio") or {}
        branch_id = takes.take_branch(record, None) or st.get("branch")
        tree = takes.followers(known, take_id)
        children = [t for i, t in tree if i == index + 1]
        if not children:
            raise StudioError(_t("engine.retake_no_follower"))
        context_end = max(int((known[t][1].get("studio") or {}).get("context") or 0) for t in children)
        tail = int(st.get("tail") or 0)
        frames = int(record.get("frames") or 0)
        if not context_end or (frames - context_end) % 17:
            raise StudioError(_t("engine.retake_grid", frames=frames, context=context_end))
        # the selected chain after it: the selection, as long as each one continues the one before
        sel, line, cur = takes.read_selection(path), [], take_id
        for k in range(index + 1, index + 1 + len(tree)):
            nxt = sel.get(k)
            if not nxt or nxt not in known or known[nxt][1].get("parent") != cur:
                break
            line.append((k, nxt))
            cur = nxt
        # the clip as it would be made now: the plan of the twig it follows (the master plan for clip 1 / the line)
        after = plans.predecessor_of(record)
        pending = self._pending_takes(name)
        try:
            src = plans.plan_of(path, branch_id, after or None, known, pending, project_name=name)["plan"]
        except StudioError as exc:
            raise StudioError(_t("engine.retake_plan", error=str(exc))) from exc
        clips = src.get("clips") or []
        if len(clips) < index:
            raise StudioError(_t("engine.the_plan_has_no_clip", index=index))
        clip = clips[index - 1]
        shown = frames - int(st.get("context") or 0)          # 0.64: the plan counts visible frames
        if int(clip.get("frames") or 0) != shown:
            raise StudioError(_t("engine.retake_frames", frames=shown, now=int(clip.get("frames") or 0)))
        was_continued = bool(st.get("context")) or bool(record.get("parent"))
        if index > 1 and bool(clip.get("continue", True)) != was_continued:
            raise StudioError(_t("engine.retake_continue"))
        branch = projects.find_branch(projects.read_meta(path)["branches"], branch_id)
        if (int(branch.get("width") or 960), int(branch.get("height") or 544)) != (int(record.get("width") or 0), int(record.get("height") or 0)):
            raise StudioError(_t("engine.retake_size", w=record.get("width"), h=record.get("height")))
        return {"index": index, "record": record, "branch": branch_id, "after": after, "children": children, "tree": tree,
                "line": line, "context": context_end, "tail": tail, "frames": frames}

    def retake_info(self, name, take_id):
        """For the button and its window: whether take_id can be made again keeping what follows it, and what would be
        copied (the whole tree, or the selected chain)."""
        try:
            with self.launch_lock:
                target = self._retake_target(name, take_id)
        except StudioError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "clip": target["index"], "tree": len(target["tree"]), "line": len(target["line"]),
                "context": target["context"], "frames": target["frames"]}

    def retake(self, name, take_id, copy="tree", seed=None):
        """« ↻ Refaire en gardant la suite »: a new take of the clip of take_id, sister of it, kept at both ends (its
        start continues the same take, its end is the end of take_id); once made, the takes that continued take_id
        (copy: "tree", all of them up to the first new scene, or "line": the selected chain) are copied after it."""
        with self.launch_lock:
            target = self._retake_target(name, take_id)
            ids = [t for _i, t in (target["line"] if copy == "line" else target["tree"])]
            retake = {"take": take_id, "context": target["context"], "tail": target["tail"], "frames": target["frames"],
                      "copy": {"mode": "line" if copy == "line" else "tree", "ids": ids}}
            return self._generate(name, target["index"], target["after"], None, None, None if seed in (None, "") else int(seed),
                                  target["branch"], None, None, None, retake=retake)

    # ------------------------------------------------------------------ ▶▶ compléter: the rest of a twig's plan
    def fill_twig(self, name, branch_id, leaf=None, dry_run=True, assemble=True):
        """Generates the clips of a twig's plan that have no take yet, each one after the one before, with a random
        seed. Without a leaf: the empty cells of the branch's master line (0.48); the selection ending with the last
        take of the master line (and no plan of its own) is the master line too. dry_run: only says what would be
        generated."""
        with self.launch_lock:
            path = self._project(name)
            branch = projects.find_branch(projects.read_meta(path)["branches"], branch_id)
            with self.lock:
                self._load(name)       # generations already queued on the branch do not block: the twig goes through them
            pending = self._pending_takes(name)
            line = plans.line_of(path, branch_id, pending=pending)
            end = plans.line_end(line)
            on_line = not leaf or (leaf == line.get(end) and plans.suite(path, leaf) is None)
            if on_line:
                twig = plans.plan_of(path, branch_id, None, pending=pending, project_name=name)
                twig = dict(twig, locked=end, chain=[line[i] for i in range(1, end + 1)])
                leaf = line.get(end)
            else:
                twig = plans.plan_of(path, branch_id, leaf, pending=pending, project_name=name)
            plan_raw = twig["plan"]
            errors, _w = plan_core.validate(json.loads(json.dumps(plan_raw)))
            if errors:
                raise StudioError(_t("engine.the_plan_has_error_s", v0=len(errors), v1=errors[0]))
            plan = plan_core.normalize(json.loads(json.dumps(plan_raw)))
            settings = projects.read_project(self.studio.root, name)["settings"]
            steps = int(settings.get("steps") or 8)
            w, h = branch.get("width") or 960, branch.get("height") or 544
            items, total, known = [], 0.0, True
            skip = set(line) if on_line else set()        # the line's takes after clips left free (a duplicated branch)
            gaps = set(twig.get("gaps") or []) if not on_line else set()     # 0.53.9: clips without a take before a new scene
            for clip in plan["clips"]:
                if on_line and (clip["index"] <= end or clip["index"] in skip):
                    continue
                if not on_line and clip["index"] <= twig["locked"] and clip["index"] not in gaps:
                    continue
                estimate = self._total_estimate({"units": int(w) * int(h) * int(clip["frames"]) / 1e6, "steps": steps,
                                                 "upscale": bool(projects.upscale_of(branch).get("enabled"))})
                if estimate is None:
                    known = False
                else:
                    total += estimate
                items.append({"clip": clip["index"], "name": clip.get("name") or "", "frames": clip["frames"],
                              "new_scene": not (clip["continue"] and clip["index"] > 1)})
            todo = {"branch": branch_id, "branch_name": branch["name"], "leaf": leaf, "items": items, "line": on_line,
                    "eta": round(total) if items and known else None}
            if dry_run or not items:
                return todo
            lot = uuid.uuid4().hex[:10]
            label = _t("engine.fill_label", branch=branch["name"], s="s" if len(items) > 1 else "",
                       clips=_ranges([i["clip"] for i in items])) + (_t("engine.assembly") if assemble else "")
            launched, made, previous = [], {}, leaf or (twig["chain"][-1] if twig["chain"] else None)
            chain_at = {i + 1: t for i, t in enumerate(twig.get("chain") or []) if t}
            for item in items:
                if on_line and item["clip"] - 1 in line and item["clip"] - 1 not in made:
                    previous = line[item["clip"] - 1]     # after a take of the line past a clip left free
                entry = None
                if not on_line:
                    k = item["clip"]
                    previous = made.get(k - 1) or chain_at.get(k - 1) or (leaf if k > twig["locked"] else None)
                    if k <= twig["locked"]:           # a clip of the gap: as the twig's plan has it (the master plan's)
                        entry = json.loads(json.dumps(plan_raw["clips"][k - 1]))
                job = self._generate(name, item["clip"], previous, None if on_line or entry is not None else previous, entry, None,
                                     branch_id, None, None, None, lot=lot, lot_label=label, line=on_line)
                launched.append(job["id"])
                made[item["clip"]] = job["take_id"]
                previous = job["take_id"]
            assembly = None
            if assemble:
                last = previous
                if not on_line and twig["locked"] > items[-1]["clip"]:
                    last = leaf                      # the gap filled: the twig still ends with its leaf
                if on_line:         # the line goes on with its takes after the last clip generated
                    k = items[-1]["clip"] + 1
                    while k in line:
                        last, k = line[k], k + 1
                assembly = self._assemble_twig(name, last, lot=lot, lot_label=label,
                                               fill=None if on_line else made)
            return dict(todo, launched=launched, assembly=assembly["id"] if assembly else None)

    def project_busy(self, name):
        """Number of generations or assemblies of a project still waiting or running."""
        with self.lock:
            self._load(name)
            return sum(1 for j in self.jobs.values() if j.get("project") == name and (j["status"] in ACTIVE or j["status"] == "harvest"))

    def forget_project(self, name):
        """A deleted project: its finished jobs leave the list (none is waiting: see project_busy)."""
        with self.lock:
            self.finished[:] = [e for e in self.finished if e["project"] != name]
            for jid in [i for i, j in self.jobs.items() if j.get("project") == name]:
                self.jobs.pop(jid, None)
                if jid in self.order:
                    self.order.remove(jid)
            self.loaded.discard(name)
            self._save_queue()

    def files_waiting(self, name):
        """The project files the generations still waiting or running will send (they must not be deleted)."""
        out = set()
        with self.lock:
            for job in self.jobs.values():
                if job.get("project") != name or job["status"] not in ACTIVE:
                    continue
                spec = job.get("spec") or {}
                for files in (spec.get("files") or {}).values():
                    out.update(v for k, v in (files or {}).items() if v and not k.endswith("_sha"))
                for key in ("song",):
                    if spec.get(key):
                        out.add(spec[key])
        return out

    def job_plan(self, name, job_id):
        """The plan a queued or running generation was launched with (the ≡ of its card)."""
        with self.lock:
            job = self.jobs.get(str(job_id))
        if not job or job.get("project") != name or job.get("kind") != "clip":
            raise StudioError(_t("engine.generation_not_found"))
        return takeplan.job_plan(self.studio.root, name, job)

    def _pending_takes(self, name):
        """{take id: (clip, pseudo-record)} of the generations still waiting: a twig can go through them."""
        with self.lock:
            self._load(name)
            return {j["take_id"]: (j["clip"], {"id": j["take_id"], "frames": j["frames"], "studio": j.get("studio") or {},
                                               "seed": j.get("seed"), "job": j["id"]})
                    for j in self.jobs.values() if j["project"] == name and j.get("kind") == "clip"
                    and j.get("take_id") and j["status"] in ACTIVE + ("harvest",)}

    # ------------------------------------------------------------------ assemblies (from a take, a twig or the queue)
    def assemble(self, name, clip=None, take_id=None, job_id=None):
        """Assembles the twig ending with take_id (or with the take a waiting generation will make)."""
        with self.launch_lock:
            if job_id:
                with self.lock:
                    self._load(name)
                    job = self.jobs.get(str(job_id))
                if not job or job["project"] != name or job["kind"] != "clip" or job["status"] not in ACTIVE:
                    raise StudioError(_t("engine.this_generation_is_no_longer_waiting"))
                return self._assemble_twig(name, job["take_id"], lot=job.get("lot"), lot_label=job.get("lot_label"))
            return self._assemble_twig(name, str(take_id or ""))

    def _assemble_twig(self, name, leaf_id, lot=None, lot_label=None, fill=None):
        """The assembly of the clips 1..k of a twig. Takes still to come (generations waiting) are given when they
        are harvested. The plan sent is the plan of the twig as its takes were made. 0.53.9: clips without a take
        before the leaf (a gap before a new scene): the portion after the last of them is assembled (clips s..k).
        fill: {clip: take id} for the clips of a gap being generated (▶▶)."""
        path = self._project(name)
        project = projects.read_project(self.studio.root, name)
        pending = self._pending_takes(name)
        known = plans.records_by_id(path)
        if leaf_id not in known and leaf_id not in pending:
            raise StudioError(_t("engine.take_no_longer_exists", leaf_id=leaf_id))
        leaf_record = known[leaf_id][1] if leaf_id in known else pending[leaf_id][1]
        branch_id = takes.take_branch(leaf_record, None)
        branch = projects.find_branch(project["branches"], branch_id)
        twig = plans.plan_of(path, branch_id, leaf_id, known, pending, project_name=name)
        count = twig["locked"]
        raw = dict(twig["plan"], clips=twig["plan"]["clips"][:count])
        plan = plan_core.normalize(json.loads(json.dumps(raw)))
        steps = {int(i): t for i, t in twig["takes"].items() if int(i) <= count}
        for i, t in (fill or {}).items():
            if int(i) <= count:
                steps.setdefault(int(i), t)
        missing = [i for i in range(1, count + 1) if i not in steps]
        first = max(missing) + 1 if missing else 1     # 0.53.9: the portion after the gap
        if first > count:
            raise StudioError(_t("plans.clip_before_missing", index=count))
        steps = {i: t for i, t in steps.items() if i >= first}
        chosen = {i: t for i, t in steps.items() if t in known}
        waiting = {i: pending[t][1]["job"] for i, t in steps.items() if t not in known and t in pending}
        if len(chosen) + len(waiting) < len(steps):
            raise StudioError(_t("engine.take_no_longer_exists", leaf_id=next(t for t in steps.values() if t not in known and t not in pending)))
        return self._make_assembly(name, path, raw, plan, project["settings"], branch, chosen, count, leaf=leaf_id,
                                   pending=waiting, wait_for=list(waiting.values()), lot=lot, lot_label=lot_label, first=first)

    def _make_assembly(self, name, path, raw, plan, settings, branch, chosen, count, leaf=None, pending=None,
                       wait_for=None, lot=None, lot_label=None, first=1):
        """The assembly job of clips first..count (0.53.9: a portion after a gap; 1 otherwise). chosen: {clip: take id} for takes that exist; pending: {clip: job id}
        for takes still to generate (resolved when they are harvested). raw: the plan of the twig."""
        branch_id = branch["id"]
        free = plan["mode"] == "free"
        with self.lock:
            self._load(name)
            waiting = {j.get("export") for j in self.jobs.values() if j["project"] == name and j.get("kind") == "assemble"
                       and j["status"] in ACTIVE + ("harvest",)}
        export = export_name(path, name, branch["name"], taken=waiting)
        # 0.50: Encore assembles itself with ffmpeg, from the takes' previews (assembler.py): ComfyUI is not needed
        start = plan.get("start_video") if (plan.get("start_video") or {}).get("in_assembly") and first == 1 else None
        edit = plan.get("edit_video") if (plan.get("edit_video") or {}).get("sound") == "original" else None
        start_video = None
        if start:                                     # the segment opens the video: the project's start video
            rel = projects.video_file(path, plan)
            video_file = projects.safe_join(path, rel or "")
            if not rel or not video_file.is_file():
                raise StudioError(_t("engine.start_video_not_chosen"))
            start_video = {"name": start["ref"], "video": rel, "sha": takes.file_sha(video_file)}
        edit_video = None
        if edit:                                      # the final video keeps the edited video's sound
            rel = projects.video_file(path, plan)
            video_file = projects.safe_join(path, rel or "")
            if not rel or not video_file.is_file():
                raise StudioError(_t("engine.edit_video_not_chosen"))
            edit_video = {"name": edit["ref"], "video": rel, "sha": takes.file_sha(video_file)}
        if not free and not projects.safe_join(path, branch.get("song") or "").is_file():
            raise StudioError(_t("engine.song_of_branch_not_found", v0=branch['name']))
        size = [branch.get("width"), branch.get("height")]
        job = {"id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False,
               "spec": {"raw": raw, "mode": plan["mode"], "settings": settings, "song": None if free else branch.get("song"),
                        "start_video": start_video, "edit_video": edit_video},
               "project": name, "branch": branch_id, "kind": "assemble", "clips": count, "first": first,
               "frames": int(plan_core.timeline(plan)[count - 1]["end"]) - (plan_core.final_start(plan) if first == 1
                                                                             else int(plan_core.timeline(plan)[first - 1]["visible"])),
               "leaf": leaf,
               "takes": {str(k): v for k, v in chosen.items()}, "pending": {str(k): v for k, v in (pending or {}).items()},
               "parentJob": None, "waitFor": list(wait_for or []), "lot": lot, "lot_label": lot_label,
               "export": export, "status": "queued", "progress": None, "step": None,
               "error": None, "take": None, "created": time.time(), "clip": count + 1, "token": None, "parentToken": None,
               "seed": None, "branch_name": branch["name"], "size": size,
               "plan_snapshot": raw, "crf": int(settings.get("crf") or 0) or None,
               "ref_image_size": branch.get("ref_image_size"), "song_file": branch.get("song") if plan["mode"] != "free" else None,
               "units": int(size[0]) * int(size[1]) * int(plan_core.timeline(plan)[count - 1]["end"]) / 1e6}
        with self.lock:
            self.jobs[job["id"]] = job
            self._enqueue(job)
            self._save(name)
        self.wake.set()
        return self._public(job)

    # ------------------------------------------------------------------ RelayVSR (0.55, vsr.py)
    def vsr_state(self, name):
        """What the page needs: the scales ComfyUI can make, the takes made larger, those being made."""
        path = self._project(name)
        try:
            available = vsr.availability(self._object_info())
        except comfy.ComfyError:
            available = None
        with self.lock:
            self._load(name)
            running = sorted({(j["source_take"], j["vsr"]) for j in self.jobs.values() if j.get("kind") == "vsr"
                              and j["project"] == name and j["status"] in ACTIVE + ("harvest",)})
        return {"available": available, "takes": vsr.listing(path), "running": [list(r) for r in running],
                "default": vsr.DEFAULT_SCALE, "scales": list(vsr.SCALES)}

    def _vsr_check(self, scale):
        try:
            available = vsr.availability(self._object_info(force=True))
        except comfy.ComfyError as exc:
            raise StudioError(str(exc)) from exc
        if not available[scale]["ok"]:
            raise StudioError(_t("vsr.missing", scale=scale, what=", ".join(available[scale]["missing"])))

    def _vsr_job(self, name, path, take_id, scale, settings, lot=None, lot_label=None, known=None):
        """The generation that makes a take ×scale (one already waiting for it is given back)."""
        with self.lock:
            for j in self.jobs.values():
                if j.get("kind") == "vsr" and j["project"] == name and j.get("source_take") == take_id \
                        and j.get("vsr") == scale and j["status"] in ACTIVE + ("harvest",):
                    return j
        known = plans.records_by_id(path) if known is None else known
        if take_id not in known:
            raise StudioError(_t("engine.take_no_longer_exists", leaf_id=take_id))
        index, record = known[take_id]
        if not takes.take_files(path, index, take_id)[2].is_file():
            raise StudioError(_t("vsr.no_video", index=index))
        w, h, frames = int(record.get("width") or 0), int(record.get("height") or 0), int(record.get("frames") or 0)
        job = {"id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False, "project": name,
               "branch": takes.take_branch(record, None) or "b1", "kind": "vsr", "vsr": scale, "source_take": take_id,
               "clip": index, "token": None, "parentToken": None, "parentJob": None, "waitFor": [], "lot": lot,
               "lot_label": lot_label, "status": "queued", "progress": None, "step": None, "error": None, "take": None,
               "take_id": None, "created": time.time(), "seed": None, "frames": frames or None,
               "crf": int(settings.get("crf") or 19), "size": [w * scale, h * scale] if w and h else None,
               "units": (w * h * frames / 1e6) or None}
        with self.lock:
            self.jobs[job["id"]] = job
            self._enqueue(job)
            self._save(name)
        self.wake.set()
        return job

    def vsr_take(self, name, take_id, scale):
        """A take made ×scale on its own (a « clip isolé »: upscaled/<take>_x<f>.mp4)."""
        scale = vsr.clean_scale(scale)
        path = self._project(name)
        if vsr.file_of(path, take_id, scale).is_file():
            raise StudioError(_t("vsr.take_done", scale=scale))
        self._vsr_check(scale)
        settings = projects.read_project(self.studio.root, name)["settings"]
        with self.launch_lock:
            job = self._vsr_job(name, path, str(take_id), scale, settings)
        return self._public(job)

    def vsr_export(self, name, file, scale):
        """An assembled video made ×scale: its takes made larger (those not made yet), then the same assembly with
        them; the new video goes under the original in the list."""
        scale = vsr.clean_scale(scale)
        path = self._project(name)
        stem, source = vsr.assembly_of(path, file)
        self._vsr_check(scale)
        settings = projects.read_project(self.studio.root, name)["settings"]
        known = plans.records_by_id(path)
        first, count = int(source.get("first") or 1), int(source["clips"])
        lot = uuid.uuid4().hex[:10]
        label = _t("vsr.lot_label", scale=scale, name=stem)
        with self.launch_lock:
            wait = []
            for index in range(first, count + 1):
                take_id = source["takes"][str(index)]
                if vsr.file_of(path, take_id, scale).is_file():
                    continue
                wait.append(self._vsr_job(name, path, take_id, scale, settings, lot=lot, lot_label=label, known=known)["id"])
            with self.lock:
                self._load(name)
                taken = {j.get("export") for j in self.jobs.values() if j["project"] == name and j.get("kind") == "assemble"
                         and j["status"] in ACTIVE + ("harvest",)}
            export = f"{stem}_x{scale}"
            n = 2
            while export in taken or (path / "exports" / f"{export}.mp4").exists():
                export, n = f"{stem}_x{scale}_{n}", n + 1
            size = [int(v) * scale for v in source["size"]]
            frames = int(source.get("frames") or 0)
            job = dict(source, **{
                "id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False, "project": name,
                "kind": "assemble", "vsr": scale, "vsr_of": stem, "export": export, "size": size,
                "takes": {str(k): v for k, v in source["takes"].items()}, "pending": {}, "parentJob": None,
                "waitFor": wait, "lot": lot, "lot_label": label, "status": "queued", "progress": None, "step": None,
                "error": None, "take": None, "created": time.time(), "clip": count + 1, "token": None,
                "parentToken": None, "seed": None, "leaf": None,
                "units": (size[0] * size[1] * frames / 1e6) or None})
            with self.lock:
                self.jobs[job["id"]] = job
                self._enqueue(job)
                self._save(name)
        self.wake.set()
        return self._public(job)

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

    # ------------------------------------------------------------------ faces refined (0.61, faces.py)
    def faces_state(self, name):
        """What the page needs: whether ComfyUI can refine faces, the takes refined (their faces), those being refined."""
        path = self._project(name)
        try:
            available = faces.availability(self._object_info())
        except comfy.ComfyError:
            available = None
        with self.lock:
            self._load(name)
            running = sorted({j["source_take"] for j in self.jobs.values() if j.get("kind") == "faces"
                              and j["project"] == name and j["status"] in ACTIVE + ("harvest",)})
        return {"available": available, "takes": faces.listing(path), "running": running,
                "strength": faces.DEFAULT_STRENGTH, "min": faces.MIN_STRENGTH, "max": faces.MAX_STRENGTH, "max_faces": faces.MAX_FACES,
                "near": faces.LOW_STRENGTH, "near_min": faces.MIN_NEAR, "near_max": faces.MAX_NEAR}

    def faces_take(self, name, take_id, wanted):
        """A take's faces refined: the faces clicked (positions on one of its frames, strength each). Only the new
        ones when the list adds faces to its refined version, otherwise all of them from the take."""
        path = self._project(name)
        take_id = str(take_id or "")
        known = plans.records_by_id(path)
        if take_id not in known:
            raise StudioError(_t("engine.take_no_longer_exists", leaf_id=take_id))
        index, record = known[take_id]
        mp4 = takes.take_files(path, index, take_id)[2]
        if not mp4.is_file():
            raise StudioError(_t("vsr.no_video", index=index))
        w, h = int(record.get("width") or 0), int(record.get("height") or 0)
        total = int(record.get("frames") or 0) + int((record.get("studio") or {}).get("tail") or 0)
        wanted = faces.clean_faces(wanted, w, h, total)
        try:
            available = faces.availability(self._object_info(force=True))
        except comfy.ComfyError as exc:
            raise StudioError(str(exc)) from exc
        if not available["ok"]:
            raise StudioError(_t("faces.missing", what=", ".join(available["missing"])))
        faces.take_prompt(path, name, index, take_id, record)        # refused now rather than in the queue
        with self.launch_lock:
            with self.lock:
                self._load(name)
                if any(j.get("kind") == "faces" and j["project"] == name and j.get("source_take") == take_id
                       and j["status"] in ACTIVE + ("harvest",) for j in self.jobs.values()):
                    raise StudioError(_t("faces.running"))
            how, passes = faces.plan_passes(path, take_id, wanted)
            job = {"id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False, "project": name,
                   "branch": takes.take_branch(record, None) or "b1", "kind": "faces", "source_take": take_id,
                   "clip": index, "faces": wanted, "passes": passes, "how": how, "phase": "analyse", "token": None, "parentToken": None,
                   "parentJob": None, "waitFor": [], "lot": None, "lot_label": None, "status": "queued", "progress": None,
                   "step": None, "error": None, "take": None, "take_id": None, "created": time.time(),
                   "seed": int(record.get("seed") or 0) % 2 ** 31, "frames": total or None, "size": [w, h] if w and h else None,
                   "units": (faces.CANVAS ** 2 * total * len(passes) / 1e6) or None}
            with self.lock:
                self.jobs[job["id"]] = job
                self._enqueue(job)
                self._save(name)
        self.wake.set()
        return self._public(job)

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
            workflow = faces.analysis_workflow(video, passes, available["detector"], size,
                                               [f"{prefix}_area{first + n}" for n in range(count)],
                                               [f"{prefix}_detect{first + n}" for n in range(count)],
                                               (record.get("studio") or {}).get("models"))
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
            workflow = faces.workflow(video, passes, prompt, images, (record.get("studio") or {}).get("models"), job.get("seed") or 0,
                                      prefix, [f"{prefix}_mask{first + n}" for n in range(count)], strengths, available["detector"], size,
                                      ref_inputs(info)["ref_image"],
                                      ref_size=(record.get("studio") or {}).get("ref_image_size") or projects.DEFAULT_REF_SIZE,
                                      margin=faces.margin_of(self.studio.config))
            step = _t("faces.step", count=count)
        missing = sorted({n["class_type"] for n in workflow.values() if n["class_type"] not in info})
        if missing:
            raise StudioError(_t("engine.nodes_missing_from_comfyui") + ", ".join(missing))
        with self.lock:
            job.update(save_prefix=prefix, step=step, video_size=size)
        return client.queue_prompt(workflow, self.client_id, {"project": name, "clip": index, "token": None})

    def _harvest_faces(self, client, job):
        """The analysis: each face's crop window measured on every frame, its two curves (strength of H3, weight of the
        paste) kept on the job, which goes back to the head of the queue for the refinement. The refinement: the version
        comes into the project (faces/): the take's pixels everywhere but the faces (their masks weighed by their
        curves), the take's own sound, its list of faces; a version made larger from the old one goes to the trash."""
        try:
            path = self._project(job["project"])
            entry = client.history(job["prompt_id"]).get(job["prompt_id"]) or {}
            outputs = entry.get("outputs") or {}

            def video_of(node):
                out = outputs.get(node) or {}
                found = [f for f in (out.get("gifs") or out.get("videos") or []) if str(f.get("filename", "")).lower().endswith(".mp4")]
                return found[-1] if found else None

            def fetch(found, target):
                client.download(found["filename"], found.get("subfolder", ""), str(target), found.get("type", "output"))
                return target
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
            comfy = t0 - (job.get("dispatched_at") or t0)
            if job.get("phase") != "refine":
                curves, scratch = [], []
                for n, (area, detect) in enumerate(zip(faces.area_nodes(count), faces.detect_nodes(count))):
                    found = video_of(area)
                    if not found:
                        raise StudioError(_t("faces.no_output"))
                    measured = fetch(found, target.with_name(f"{target.stem}.area{n}.mp4"))
                    scratch.append(measured)
                    sizes = faces.sizes_from(ffmpeg, measured, size)
                    strength, weight = faces.curves(sizes, job["passes"][n]["strength"],
                                                    job["passes"][n].get("near", faces.LOW_STRENGTH))
                    curves.append({"strength": strength, "weight": weight, "sizes": sizes})
                    found = video_of(detect)
                    if found:
                        fetch(found, target.with_name(f"{target.stem}.detect{first + n}.part.mp4"))
                for f in scratch:
                    f.unlink(missing_ok=True)
                log.info(f"faces timing: analysis ComfyUI {comfy:.1f}s, curves {time.time() - t0:.1f}s", **self._log_fields(job))
                with self.lock:
                    job.update(phase="refine", curves=curves, status="queued", dispatched=False, prompt_id=None, progress=None,
                               step=_t("faces.analysed"))
                    self.order.insert(0, job["id"])
                    self._save(job["project"])
                    self._save_queue()
                self.wake.set()
                return
            final = video_of(faces.OUT_NODE)
            masks = [video_of(n) for n in faces.mask_nodes(count)]
            if not final or not all(masks):
                raise StudioError(_t("faces.no_output"))
            part = fetch(final, target.with_name(target.stem + ".part.mp4"))
            take_mp4 = takes.take_files(path, index, job["source_take"])[2]
            adding = job.get("how") == "add" and target.is_file()
            # each face's paste mask weighed by its curve (a large face stays the original), then all together
            mask_new = target.with_name(target.stem + ".mask.part.mp4")
            for n, found in enumerate(masks):
                raw = fetch(found, target.with_name(f"{target.stem}.m{n}.mp4"))
                weighed = target.with_name(f"{target.stem}.mw{n}.mp4")
                faces.weighted_mask(ffmpeg, raw, (job.get("curves") or [{}] * count)[n].get("weight") or [], size, weighed)
                raw.unlink()
                if n == 0:
                    weighed.replace(mask_new)
                else:
                    faces.mask_union(ffmpeg, mask_new, weighed, mask_new)
                    weighed.unlink()
            # 0.61.1: only the faces change: the take's pixels (or the refined version's, faces added) everywhere else
            t1 = time.time()
            mixed = target.with_name(target.stem + ".new.mp4")
            faces.compose(ffmpeg, target if adding else take_mp4, part, mask_new, take_mp4, mixed)
            old_mask = faces.mask_of(path, job["source_take"])
            if adding and old_mask.is_file():
                faces.mask_union(ffmpeg, old_mask, mask_new, mask_new)
            if not adding:
                for old in faces.files_of(path, job["source_take"]):
                    old.unlink()
            log.info(f"faces timing: refinement ComfyUI {comfy:.1f}s, masks {t1 - t0:.1f}s, compose {time.time() - t1:.1f}s",
                     **self._log_fields(job))
            mixed.replace(target)
            mask_new.replace(old_mask)
            part.unlink(missing_ok=True)
            for n in range(count):          # the detection videos of the analysis, now that the version is made
                got = target.with_name(f"{target.stem}.detect{first + n}.part.mp4")
                if got.is_file():
                    got.replace(faces.detect_of(path, job["source_take"], first + n))
            old_curves = ((faces.read_sheet(path, job["source_take"]) or {}).get("curves") or []) if adding else []
            curves = old_curves + [{"strength": c["strength"], "weight": c["weight"], "sizes": c.get("sizes")}
                                    for c in job.get("curves") or []]
            faces.sheet_of(path, job["source_take"]).write_text(json.dumps(
                {"faces": job["faces"], "made": time.time(), "size": job.get("size"), "frames": job.get("frames"), "curves": curves},
                indent=1), encoding="utf-8")
            trash.upscaled_stale(path, job["source_take"])
            with self.lock:
                job["status"], job["ended"], job["progress"] = "done", time.time(), None
                self._record_timing(job)
                self.previews.pop(job["id"], None)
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
            part = target.with_name(target.name + ".part")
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
                    for jid in self._dependents(job["id"]):
                        self.jobs[jid].update(status="error", error=_failed_dep(job), dep_of=job["id"])
                        if jid in self.order:
                            self.order.remove(jid)

    def active_in_branch(self, name, branch, default):
        return [j for j in self.active(name) if (j.get("branch") or default) == branch]

    def active(self, name):
        with self.lock:
            self._load(name)
            return [j for j in self.jobs.values() if j["project"] == name and j["status"] in ACTIVE + ("harvest",)]

    # ------------------------------------------------------------------ launching
    def _generate(self, name, index, after, plan_from, entry, forced_seed, branch_id, take_loras, upscale_settings,
                  edit_instruction, lot=None, lot_label=None, line=False, retake=None):
        path = self._project(name)
        project = projects.read_project(self.studio.root, name)
        settings, branches = project["settings"], project["branches"]
        if any(l.get("enabled") and not l.get("name") for l in settings.get("loras") or []):
            raise StudioError(_t("engine.an_active_lora_has_no_file"))
        known = plans.records_by_id(path)
        pending = self._pending_takes(name)
        # 0.53.6: a clip that starts a scene needs nothing of the clip before (no latent, no picture is sent): it can be
        # launched at any time, alone; a clip that continues one still needs the take (or the generation) before it
        scene_start = index > 1 and self._starts_scene(path, branch_id, index, known, pending)
        if line:
            # a cell of the master line: generated once, after the take of the line for the clip before (a new scene:
            # at any time)
            if not branch_id:
                raise StudioError(_t("engine.no_branch_create_one_with_new"))
            cells = plans.line_of(path, branch_id, known, pending)
            if index in cells:
                raise StudioError(_t("engine.line_cell_done", index=index))
            if index > 1 and (index - 1) not in cells and not scene_start:
                raise StudioError(_t("engine.line_cell_order", index=index, before=index - 1))
            after, plan_from, entry = cells.get(index - 1), None, None

        # the take before this one (it continues it, or the new scene is timed after it)
        after_job = None
        if index == 1:
            after = None
        elif not after and scene_start and branch_id:
            pass                    # 0.53.6: a new scene alone, before the clip ahead of it has a take
        else:
            if not after:
                raise StudioError(_t("engine.clip_needs_the_take_before", index=index, v1=index - 1))
            if after in known:
                after_index, after_record = known[after]
            elif after in pending:
                after_index, after_record = pending[after]
                after_job = after_record["job"]
            else:
                raise StudioError(_t("engine.the_take_of_clip_this_clip", v0=index - 1))
            if after_index != index - 1:
                raise StudioError(_t("engine.the_take_of_clip_this_clip", v0=index - 1))
            # the branch of the take before
            branch_id = takes.take_branch(after_record, branch_id)
        if not branch_id:
            raise StudioError(_t("engine.no_branch_create_one_with_new"))
        branch = projects.find_branch(branches, branch_id)

        # the plan: the twig before (portions), this clip, then the suite of the twig it is taken from (the master
        # plan for the master line)
        source = plans.plan_of(path, branch_id, None if line else (plan_from or after), known, pending, project_name=name)
        if plan_from and index > 1 and (len(source["chain"]) < index - 1 or source["chain"][index - 2] != after):
            raise StudioError(_t("engine.plan_from_not_through", v0=index - 1))
        src = source["plan"]
        if entry is None:
            if len(src["clips"]) < index:
                raise StudioError(_t("engine.the_plan_has_no_clip", index=index))
            entry = src["clips"][index - 1]
        if not isinstance(entry, dict):
            raise StudioError(_t("engine.the_plan_has_no_clip", index=index))
        entry = json.loads(json.dumps(entry))
        entry.pop("seed", None)
        # the clips before: those of the twig it follows; a new scene launched alone: the master plan's (its moment)
        before = plans.plan_of(path, branch_id, after, known, pending, project_name=name)["plan"] if after else {"clips": src["clips"]}
        composed = plans.head(src)
        if edit_instruction is not None and isinstance(composed.get("edit_video"), dict):
            composed["edit_video"]["instruction"] = str(edit_instruction)
            if isinstance(entry.get("defs"), dict):
                entry["defs"].pop("edit_instruction", None)
        composed["clips"] = before["clips"][:index - 1] + [entry] + json.loads(json.dumps(src["clips"][index:]))
        composed["project"] = name
        composed.pop("seed", None)
        errors, _warnings = plan_core.validate(json.loads(json.dumps(composed)))
        if errors:
            raise StudioError(_t("engine.the_plan_has_error_s", v0=len(errors), v1=errors[0]))
        raw = composed
        plan = plan_core.normalize(json.loads(json.dumps(raw)))
        clip = plan["clips"][index - 1]
        free = plan["mode"] == "free"

        settings = dict(settings, width=int(branch.get("width") or 960), height=int(branch.get("height") or 544))
        problem = plan_core.check_size(settings["width"], settings["height"])
        if problem:
            raise StudioError(_t("engine.branch", v0=branch['name'], problem=problem))
        # LoRA added for this take: the exact list given, otherwise the branch's (on top of the project stack)
        extra_loras = projects.merge_loras(projects.clean_loras(take_loras)) if take_loras is not None else projects.default_extra_loras(branch)
        if extra_loras:
            base = [{"name": l["name"], "strength": float(l["strength"])} for l in projects.active_loras(settings)]
            settings = dict(settings, loras=[dict(l, enabled=True) for l in projects.merge_loras(base, extra_loras)])
        # latent upscale: this take's settings when given, otherwise the branch's
        up_settings, up_source = projects.upscale_of(branch), "branch"
        if upscale_settings is not None:
            up_settings, up_source = projects.clean_upscale(upscale_settings), "take"
        upscale = upscale_plan(up_settings, settings["width"], settings["height"], settings["steps"]) if up_settings["enabled"] else None
        if upscale and extra_loras and upscale.get("pass2_loras") is not None:   # own LoRA for pass 2: the take's are added
            base2 = [{"name": l["name"], "strength": float(l["strength"])} for l in projects.active_loras({"loras": upscale["pass2_loras"]})]
            upscale["pass2_loras"] = [dict(l, enabled=True) for l in projects.merge_loras(base2, extra_loras)]
        # 0.54: the end of the noise schedule softened (sigmas.py): without the latent upscale, « simple » scheduler
        tail_setting = projects.sigma_tail_of(branch)
        tail_off = sigmas.why_off(tail_setting, settings, upscale)
        manual_sigmas = sigmas.schedule(tail_setting, settings) if tail_off is None else None
        # 0.56: « tampon de fin » (Geiru drop): the clip is generated GEIRU_FRAMES longer (not a clip that edits a
        # video: it follows the source; not past the longest length)
        tail, tail_note = 0, None
        if retake:          # 0.63: the length of the take it replaces (its end is kept, buffer included)
            tail = int(retake["tail"])
        elif projects.geiru_of(branch):
            if plan_core.edit_slice(plan, index):
                tail_note = _t("engine.geiru_not_on_edit")
            elif int(clip["frames"]) + projects.GEIRU_FRAMES > plan_core.HARD_MAX_FRAMES:
                tail_note = _t("engine.geiru_too_long", frames=int(clip["frames"]))
            elif free and upscale:          # 0.58: the silent buffer is not put back by the latent upscale's 2nd pass
                tail_note = _t("engine.geiru_not_with_upscale_free")
            else:
                tail = projects.GEIRU_FRAMES
        context_latent = 0
        if upscale and clip["continue"]:     # clip 1 too when it continues the start video
            context = int(plan_core.timeline(plan)[index - 1]["context"])
            context_latent = latent_frames(context) if context else 0
        refs, problems = clip_needs(plan, index, {"video": projects.video_file(path, plan), "song": branch.get("song") or ""})
        if problems:
            raise StudioError(_t("engine.clip_references_button_of_branch", index=index, v1=', '.join(problems), v2=branch['name']))

        if forced_seed is not None:
            if not 0 <= forced_seed <= 2 ** 48:
                raise StudioError(_t("engine.invalid_seed_an_integer_from_0"))
            seed = forced_seed
        else:
            seed = random.getrandbits(48)
        token = uuid.uuid4().hex[:8]
        take_id = f"s{seed}_{token}"

        # frozen now (what was clicked is what will be generated); sent to ComfyUI when its turn comes
        try:
            info = self._object_info()
        except comfy.ComfyError as exc:
            raise StudioError(str(exc)) from exc
        missing = missing_nodes(info, settings, music=not free, upscale=upscale,
                                video=any(r.get("video") for r in refs), voices=free and any(r.get("voice") for r in refs),
                                continues=bool(clip["continue"] and index > 1), silent_tail=bool(free and tail and not retake),
                                end_lock=bool(retake))
        if missing:
            raise StudioError(_t("engine.nodes_missing_from_comfyui") + ", ".join(missing)
                              + (_t("engine.kjnodes_preview_install_comfyui_kjnodes_or")
                                 if "ModelPreviewOverrideKJ" in missing else "")
                              + (_t("engine.multiref_needed") if any(n.startswith("MiniMaxH3") and n not in
                                 ("MiniMaxH3SigmaShift", "MiniMaxH3ReferenceToVideo") for n in missing) else ""))
        if clip["continue"] and index > 1 and after in known and not takes.latent_ok(path, index - 1, after):
            raise StudioError(_t("engine.take_cannot_be_continued", take=after))
        if extra_loras:
            known_loras = set(((((info.get("LoraLoaderModelOnly") or {}).get("input") or {}).get("required") or {}).get("lora_name") or [[]])[0] or [])
            unknown = [l["name"] for l in extra_loras if known_loras and l["name"] not in known_loras]
            if unknown:
                raise StudioError(_t("engine.lora_not_found_in_comfyui") + ", ".join(unknown))
        settings = dict(settings, _kj_frames_value=kj_frames_value(info, settings))
        files = {}
        for ref in refs:
            files[ref["name"]] = {"image": None, "voice": None, "image_sha": None, "voice_sha": None}
            for kind in ("image", "voice", "video"):
                if ref.get(kind):
                    local_file = projects.safe_join(path, ref[kind])
                    if not local_file.is_file():
                        raise StudioError(_t("engine.file_of_not_found", v0=ref['name'], v1=ref[kind]))
                    files[ref["name"]][kind] = ref[kind]
                    files[ref["name"]][kind + "_sha"] = takes.file_sha(local_file)
        song_sha = None
        if not free:
            song_file = projects.safe_join(path, branch["song"])
            if not song_file.is_file():
                raise StudioError(_t("engine.song_not_found", v0=branch['song']))
            song_sha = takes.file_sha(song_file)
        cont = clip["continue"] and index > 1
        spec = {"raw": raw, "mode": plan["mode"], "refs": [r["name"] for r in refs], "files": files,
                "song": None if free else branch["song"], "song_sha": song_sha,
                "parent_take": after if cont and after in known else None,
                "settings": settings, "upscale": upscale, "context_latent": context_latent, "sigmas": manual_sigmas,
                "tail": tail, "tail_note": tail_note,
                **({"end_lock": {k: retake[k] for k in ("take", "context", "tail", "frames")}, "copy": retake["copy"]} if retake else {})}

        studio_info = {
            "branch": branch_id,
            "refs": {n: {"image": f["image_sha"], "voice": f["voice_sha"], **({"video": f["video_sha"]} if f.get("video") else {})}
                     for n, f in files.items()},
            "files": {n: {"image": f["image"], "voice": f["voice"], **({"video": f["video"]} if f.get("video") else {})}
                      for n, f in files.items()},
            "width": int(settings["width"]), "height": int(settings["height"]),
            "ref_image_size": branch.get("ref_image_size") or projects.DEFAULT_REF_SIZE,
            **({"song": song_sha, "song_file": branch["song"]} if not free else {}),
            "models": dict({k: settings.get(k) for k in ("unet_name", "weight_dtype", "clip_name", "video_vae", "audio_vae",
                                                         "sampler_name", "scheduler", "steps", "shift_video", "shift_audio",
                                                         "attention")},
                           loras=[{"name": l["name"], "strength": l["strength"]} for l in projects.active_loras(settings)],
                           **({"sigma_tail": {"steps": tail_setting["steps"], "strength": tail_setting["strength"],
                                              "sigmas": [round(v, 6) for v in manual_sigmas]}} if manual_sigmas else {})),
            "extra_loras": extra_loras,
            # the portion of plan this take is made with, and the take before it: a take never changes
            "portion": {"clip": dict(entry, defs=plan_core.snapshot_defs(raw, plan, index))},
            "predecessor": after,
            "raw_start": plan_core.timeline(plan)[index - 1]["raw_start"],
            # 0.56: the frames of the file before the planned part shows (the end of the clip continued) and after it
            # (the tail of Geiru drop): the picture of the take is from context to frames
            "context": int(plan_core.timeline(plan)[index - 1]["context"]) if clip["continue"] else 0,
            **({"tail": tail} if tail else {}),
            **({"line": True} if line else {}),
            **({"retake_of": retake["take"]} if retake else {}),
        }
        if upscale:
            studio_info["upscale"] = {k: upscale[k] for k in ("summary", "upscaler", "model", "w0", "h0", "start_mp", "steps",
                                                             "pass1", "pass2", "pass2_loras", "pass2_sampler")}
            studio_info["upscale"].update(settings={k: v for k, v in up_settings.items() if k != "enabled"}, source=up_source)
        job = {"units": int(settings["width"]) * int(settings["height"]) * (int(clip["frames"]) + tail) / 1e6,
               "steps": sum(upscale["steps"]) if upscale else int(settings["steps"]), "upscale": bool(upscale),
               "id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False, "spec": spec,
               "project": name, "branch": branch_id, "kind": "clip", "clip": index, "token": token, "take_id": take_id,
               "frames": int(clip["frames"]),
               "parentToken": after.split("_")[-1] if cont and after else None,
               # 0.54.2: only a clip that continues the take waits for its generation (a new scene needs nothing of it:
               # it is not cancelled with it)
               "parentJob": after_job if cont else None, "seed": seed, "status": "queued", "loras": extra_loras,
               "progress": None, "step": None, "error": None, "take": None, "created": time.time(), "studio": studio_info,
               "lot": lot, "lot_label": lot_label}
        # the master plan of the branch no longer changes (a clip of the master line freezes that clip and its subjects)
        plans.freeze(path, branch_id, index if line else None,
                     (studio_info["portion"]["clip"].get("defs") or {}).get("subjects") or {} if line else (), known, pending)
        # what comes after the new take: the suite of the twig it was taken from (its clips after this one); after a
        # take of the master line comes the master plan itself
        if not line:
            plans.set_suite(path, take_id, index, plans.suite_from(raw, index))
        with self.lock:
            self.jobs[job["id"]] = job
            self._enqueue(job)
            self._save(name)
        self.wake.set()
        return self._public(job)

    # ------------------------------------------------------------------ sending a job to ComfyUI
    def _dispatch_clip(self, client, job):
        """Prepares and sends what a frozen generation needs (pictures, voices, song, the video or the take it
        continues), builds its workflow and queues it (0.50: ComfyUI's own nodes, MultiRef and VHS)."""
        name, spec = job["project"], job["spec"]
        path, raw, index = self._project(name), spec["raw"], job["clip"]
        studio = job.get("studio") or {}
        width, height = int(studio.get("width") or spec["settings"]["width"]), int(studio.get("height") or spec["settings"]["height"])
        ffmpeg = previews.find_ffmpeg(self.studio.config)
        sent = dict(json.loads(json.dumps(raw)), project=name, version=plan_core.PLAN_VERSION,
                    ref_image_size=studio.get("ref_image_size") or projects.DEFAULT_REF_SIZE)
        try:
            plan = plan_core.normalize(sent)
        except plan_core.PlanError as exc:
            raise StudioError(_t("engine.the_plan_has_error_s", v0=len(exc.errors), v1=exc.errors[0])) from exc
        entry, row = plan["clips"][index - 1], plan_core.timeline(plan)[index - 1]
        free = plan["mode"] == "free"
        # the project files, unchanged since the launch
        local = {}
        for ref_name in spec["refs"]:
            f = spec["files"].get(ref_name) or {}
            for kind in ("image", "voice", "video"):
                if f.get(kind):
                    local_file = projects.safe_join(path, f[kind])
                    if not local_file.is_file() or takes.file_sha(local_file) != f.get(kind + "_sha"):
                        raise StudioError(_t("engine.the_file_of_has_changed_or", ref_name=ref_name, v1=f[kind]))
                    local[(ref_name, kind)] = (local_file, f[kind + "_sha"])
        has_image = {n for (n, kind) in local if kind == "image"}
        has_voice = {n for (n, kind) in local if kind == "voice"} if free else set()
        edit_spec = plan.get("edit_video") if plan_core.edit_slice(plan, index) else None
        edit_sound = False
        if edit_spec:
            if (edit_spec["ref"], "video") not in local:
                raise StudioError(_t("engine.edit_video_not_chosen"))
            prepare.need_ffmpeg(ffmpeg, _t("prepare.what_video"))
            edit_sound = prepare.probe(ffmpeg, local[(edit_spec["ref"], "video")][0])[1]
        # the prompt composed by Encore, its pictures and voices in the order of <Picture i> / <Audio j>
        try:
            prompt, image_names, voice_names, notes = plan_core.resolve_prompt(
                entry["prompt"], entry["refs"], has_image, has_voice, use_voices=free, audio_offset=1 if edit_sound else 0)
        except plan_core.PlanError as exc:
            raise StudioError("; ".join(exc.errors)) from exc
        if len(image_names) > plan_core.MAX_REFS or len(voice_names) > plan_core.MAX_VOICES \
                or len(image_names) + len(voice_names) > plan_core.MAX_REF_FILES:
            raise StudioError(_t("engine.too_many_refs", index=index, images=len(image_names), voices=len(voice_names)))
        here = f"{WORK_DIR}/{name}"
        root_prefix = f"{WORK_DIR}_{name}_"
        images = [self._send_input(client, *local[(n, "image")], here, job=job) for n in image_names]
        cut, more = prepare.voices(ffmpeg, path, [(n, *local[(n, "voice")]) for n in voice_names])
        notes += more
        voices = [self._send_input(client, f, takes.file_sha(f), "", prefix=root_prefix, job=job) for f in cut]
        song = None
        if not free:
            song_file = projects.safe_join(path, spec["song"] or "")
            if not song_file.is_file() or takes.file_sha(song_file) != spec.get("song_sha"):
                raise StudioError(_t("engine.the_song_has_changed_or_disappeared", v0=spec["song"]))
            shifted = prepare.shifted_song(ffmpeg, path, song_file, spec["song_sha"], plan_core.song_offset(plan),
                                           pad_frames=int(spec.get("tail") or 0))
            song = self._send_input(client, shifted, takes.file_sha(shifted), "", prefix=root_prefix, job=job)
        # what it continues: the end of the start video (clip 1), or the take before it
        source, parent = None, None
        start_spec = plan.get("start_video")
        if index == 1 and entry["continue"] and start_spec:
            if (start_spec["ref"], "video") not in local:
                raise StudioError(_t("engine.start_video_not_chosen"))
            frames = min(int(start_spec["frames"]), prepare.START_CONTEXT_SOURCE)
            self._inside_video(local[(start_spec["ref"], "video")][0], int(start_spec["end_frame"]), index)
            piece = prepare.video_piece(ffmpeg, path, *local[(start_spec["ref"], "video")], int(start_spec["end_frame"]) - frames,
                                        frames, width, height, sound=True)
            source = {"video": self._send_input(client, piece, takes.file_sha(piece), "", prefix=root_prefix, job=job)}
        elif entry["continue"] and index > 1:
            parent = spec.get("parent_take") or self._parent_of(path, job)
            source = {"latent": self._send_latent(client, path, name, index - 1, parent, job)}
        # 0.58: free mode, end buffer: its sound kept silent (a silence encoded, a mask), so the lines end in time
        silent = None
        if free and int(spec.get("tail") or 0) and not spec.get("end_lock"):
            context = int(row["context"]) if source else 0
            wav, mask = prepare.silent_tail(ffmpeg, path, int(entry["frames"]), context, int(spec["tail"]),
                                            feather=int(plan.get("audio_feather_ticks", 8)))
            silent = {"silence": self._send_input(client, wav, takes.file_sha(wav), "", prefix=root_prefix, job=job),
                      "mask": self._send_input(client, mask, takes.file_sha(mask), "", prefix=root_prefix, job=job)}
        end_lock = None
        if spec.get("end_lock"):
            # 0.63: the end of the take it replaces (its frames after `insert`, buffer included) and the masks of both ends
            el = spec["end_lock"]
            _l, _m, old_mp4 = takes.take_files(path, index, el["take"])
            if not old_mp4.is_file():
                raise StudioError(_t("engine.retake_video_missing", take=el["take"]))
            total = int(el["frames"]) + int(el["tail"])
            insert = int(el["frames"]) - int(el["context"])
            piece = prepare.video_piece(ffmpeg, path, old_mp4, takes.file_sha(old_mp4), insert, total - insert, width, height, sound=True)
            vmask, amask = prepare.lock_masks(ffmpeg, path, total, int(row["context"]) if source else 0, insert, free,
                                              int(plan.get("audio_feather_ticks", 8)))
            end_lock = {"video": self._send_input(client, piece, takes.file_sha(piece), "", prefix=root_prefix, job=job),
                        "video_mask": self._send_input(client, vmask, takes.file_sha(vmask), "", prefix=root_prefix, job=job),
                        "audio_mask": self._send_input(client, amask, takes.file_sha(amask), "", prefix=root_prefix, job=job),
                        "frames": total - insert, "insert": insert, "steps": latent_frames(total), "insert_step": insert // 17 * 5}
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
            "upscale": spec.get("upscale"), "context_latent": spec.get("context_latent") or 0,
            "sigmas": spec.get("sigmas"), "silent_tail": silent, "end_lock": end_lock,
        })
        missing = sorted({n["class_type"] for n in workflow.values() if n["class_type"] not in info})
        if missing:
            raise StudioError(_t("engine.nodes_missing_from_comfyui") + ", ".join(missing))
        notes = ([spec["tail_note"]] if spec.get("tail_note") else []) + notes
        with self.lock:
            job.update(save_prefix=save_prefix, notes=notes, fingerprint=plan_core.take_fingerprint(plan, index),
                       clip_name=entry.get("name") or "", parent=parent if source and source.get("latent") else None)
        return client.queue_prompt(workflow, self.client_id, {"project": name, "clip": index, "token": job["token"]})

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
            job = next((self.jobs[i] for i in self.order if i in self.jobs and self.jobs[i]["kind"] == "assemble"
                        and self._ready(self.jobs[i])), None)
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
            job.update(local=True, status="running", t_start=time.time(), step=_t("assembler.step", pct=0),
                       progress={"value": 0, "max": 100})
            if job["id"] in self.order:
                self.order.remove(job["id"])
            self._save(job["project"])
            self._save_queue()
        threading.Thread(target=self._run_local_assembly, args=(job, path, ffmpeg), daemon=True,
                         name=f"encore-assemble-{job['id']}").start()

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
        info = {"name": job["export"], "created": time.time(), "branch": job.get("branch"), "branch_name": job.get("branch_name"),
                "clips": job.get("clips"), "first": job.get("first") or 1,
                "takes": {str(k): v for k, v in (job.get("takes") or {}).items()},
                "size": job.get("size"), "report": report, "prompt_id": job.get("prompt_id"),
                "assembled_by": "ffmpeg",
                # 0.55: what it was made of (to make it again ×f), and an upscaled one's origin
                "assembly": vsr.keep_of(job), **({"vsr": job["vsr"], "vsr_of": job.get("vsr_of")} if job.get("vsr") else {})}
        meta = path / "exports" / f"{job['export']}.json"
        tmp = meta.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(info, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, meta)
        try:
            write_infos(path, job, report)
        except Exception as exc:          # never lose a video because of its information file
            print(_t("engine.encore_infos_of_not_written", v0=job['export'], exc=exc), flush=True)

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
                job = next((self.jobs[i] for i in self.order if i in self.jobs and self._ready(self.jobs[i])
                            and self.jobs[i]["kind"] != "assemble"), None)
                if job is None:
                    return
            client = self.client
            self._ensure_socket()
            try:
                answer = (self._dispatch_vsr(client, job) if job["kind"] == "vsr" else self._dispatch_faces(client, job)
                          if job["kind"] == "faces" else self._dispatch_clip(client, job))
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
            for name in {job["project"]}:
                self._save(name)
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

    # ------------------------------------------------------------------ following the generations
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
                    self.diagnostic.note(_t("engine.kjnodes_preview_step_bytes_x_fps", v0=data.get('step'), v1=data.get('total'), mime=mime, v3=len(image), v4=data.get('w'), v5=data.get('h'), v6=data.get('fps'), v7=data.get('audio')) + (f" -> {saved}" if saved else ""))
                job = self._running_job()
                if job and job["status"] in ACTIVE:
                    self._keep_preview(job, image, mime)
            return
        if kind not in ("status", "progress", "executing", "execution_start", "execution_cached", "executed",
                        "execution_success", "execution_error", "execution_interrupted", "progress_state", "crystools.monitor"):
            images = self._images_in(data, [])
            if images:
                job = self._running_job(data.get("prompt_id") if isinstance(data, dict) else None)
                if self._logging():
                    for img, mime in images:
                        saved = self.diagnostic.save_image(img, mime, f"json_{kind}")
                        self.diagnostic.note(_t("engine.image_in_the_json_message_bytes", kind=kind, mime=mime, v2=len(img), v3=image_size(img)) + (f" -> {saved}" if saved else ""))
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
                    if node == "25":
                        job.setdefault("t_sample", now)
                    elif node in ("26", "27", "28") and job.get("t_sample"):
                        job.setdefault("t_sample_end", now)
            elif kind == "progress":
                job["status"] = "running"
                job.setdefault("t_start", now)
                job["progress"] = {"value": data.get("value"), "max": data.get("max")}
                if str(data.get("node")) == "25" and data.get("value"):
                    job.setdefault("t_sample", now)
                    job["t_step"] = [int(data["value"]), int(data.get("max") or 0), now]
                if str(data.get("node")) in STEP_KEYS:
                    job["step"] = _t(STEP_KEYS[str(data.get("node"))])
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

    # ---------------------------------------------------------------- the error log (0.53.1)
    @staticmethod
    def _log_fields(job):
        studio = job.get("studio") or {}
        return {"project": job.get("project"), "branch": job.get("branch_name") or job.get("branch"), "kind": job.get("kind"),
                "clip": job.get("clip"), "take": job.get("take_id"), "job": job.get("id"), "prompt": job.get("prompt_id"),
                "seed": job.get("seed"), "size": f"{studio.get('width')}x{studio.get('height')}" if studio.get("width") else None}

    def _log_sweep(self):
        """Every job that failed is written once in the log, with what ComfyUI said."""
        with self.lock:
            failed = [j for j in self.jobs.values() if j["status"] == "error" and not j.get("logged")]
            for job in failed:
                job["logged"] = True
        for job in failed:
            if job.get("dep_of"):
                log.warning("not run: the job it waited for failed", depends_on=job["dep_of"], **self._log_fields(job))
            else:
                log.error(f"{'assembly' if job.get('kind') == 'assemble' else 'generation'} failed: {job.get('error')}",
                          detail=job.get("error_detail"), **self._log_fields(job))

    # ---------------------------------------------------------------- notifications on the phone (0.51, 0.52)
    NOTIFY_GRACE = 8.0      # seconds an end waits for the next generation to start, to be told with it

    def _notify_sweep(self):
        """One notification per generation started when nothing ran, per generation or assembly over and per error
        (not for the jobs cancelled because the one they waited for failed: its notification counts them); an end
        followed by the start of the next generation is one notification. Each gives the state of the queue; a
        start has the button « 📊 State ». Only the jobs seen waiting or running since Encore started are told."""
        seen = self.__dict__.setdefault("_notify_seen", set())
        held = self.__dict__.setdefault("_notify_held", [])      # ends waiting a little for the next start
        ends, start = [], None
        now = time.time()
        with self.lock:
            for job in self.jobs.values():
                if job["status"] in ACTIVE + ("harvest",):
                    seen.add(job["id"])
                    if (job["status"] in ("running", "harvest") and job.get("kind") == "clip" and not job.get("notified_start")
                            and job.get("dispatched")):
                        job["notified_start"] = True
                        start = start or dict(job)
                elif job["status"] in ("done", "error") and job["id"] in seen and not job.get("notified"):
                    job["notified"] = True
                    seen.discard(job["id"])
                    if not job.get("dep_of"):
                        ends.append(dict(job, dependents_failed=sum(1 for j in self.jobs.values() if j.get("dep_of") == job["id"]),
                                         held_at=now))
            waiting = sum(1 for j in self.jobs.values() if j["status"] == "queued")
            running = sum(1 for j in self.jobs.values() if j["status"] in ("running", "harvest"))
            more = waiting + running > 0
        held.extend(ends)
        out = []
        if start:
            out.append((list(held), start))
            held.clear()
        else:
            # an end is told alone when nothing waits any more, or when no start came in time
            due = [e for e in held if not more or now - e["held_at"] >= self.NOTIFY_GRACE]
            if due:
                out.append((due, None))
                held[:] = [e for e in held if e not in due]
        for done, started in out:
            try:
                self._notify(done, started, waiting, running)
            except Exception:  # noqa: BLE001 - a notification never stops the generations
                traceback.print_exc()

    def _branch_name(self, job):
        try:
            names = {b["id"]: b["name"] for b in projects.read_meta(self._project(job["project"]))["branches"]}
            return names.get(job.get("branch"), job.get("branch_name") or job.get("branch") or "")
        except Exception:  # noqa: BLE001
            return job.get("branch_name") or job.get("branch") or ""

    def _notify(self, ends, start, waiting, running):
        """One notification: the ends (usually one) and the start that follows them, if any."""
        config = self.studio.config
        if not notify.settings(config)[0]:
            return
        titles, lines, priority, tags = [], [], 3, []
        for job in ends:
            where = " · ".join(x for x in (job["project"], self._branch_name(job)) if x)
            took = notify.duration((job.get("ended") or time.time()) - (job.get("t_start") or job.get("dispatched_at") or job.get("created") or time.time()))
            if job["status"] == "error":
                what = _t("notify.what_clip", clip=job["clip"]) if job.get("kind") == "clip" else _t("notify.what_assembly")
                titles.append(_t("notify.error_title", what=what))
                error = str(job.get("error") or _t("engine.error"))
                lines += [where, error if len(error) <= 300 else error[:299] + "…"]
                if job.get("dependents_failed"):
                    lines.append(_t("notify.dependents_failed", n=job["dependents_failed"]))
                priority, tags = 5, tags + ["warning"]
            elif job.get("kind") == "assemble":
                titles.append(_t("notify.assembly_title"))
                lines += [where, _t("notify.assembly_body", name=job.get("export") or "", clips=_ranges(list(range(int(job.get("first") or 1), int(job.get("clips") or 0) + 1))) or "?", took=took)]
                tags.append("clapper")
            else:
                titles.append(_t("notify.take_title", clip=job.get("clip")))
                lines += [where, _t("notify.take_body", take=job.get("take") or job.get("take_id") or "", took=took)]
                tags.append("white_check_mark")
        actions = ()
        if start:
            titles.append(_t("notify.start_title", clip=start.get("clip")))
            if ends:
                lines.append("")
            lines.append(" · ".join(x for x in (start["project"], self._branch_name(start)) if x))
            tags.append("arrow_forward")
            actions = (notify.state_button(config),)
        lines.append(notify.queue_line(waiting, running))
        notify.publish(config, " · ".join(titles), "\n".join(lines), priority=priority, tags=tuple(dict.fromkeys(tags)), actions=actions)

    def notify_state(self, _command=None):
        """0.52: the answer to « 📊 State »: the generation running (project, branch, clip, step, %, time left) and the
        queue (how many wait, the next three)."""
        q = self.queue_state()
        lines = []
        for job in q["sent"]:
            where = " · ".join(x for x in (job["project"], job.get("branch_name") or "", _t("notify.what_clip", clip=job.get("clip"))
                                           if job.get("kind") == "clip" else _t("notify.what_assembly")) if x)
            bits = [where]
            if job.get("step"):
                bits.append(str(job["step"]))
            prog = job.get("progress") or {}
            if prog.get("max"):
                bits.append(f"{round(100 * (prog.get('value') or 0) / prog['max'])} %")
            if job.get("eta") is not None:
                bits.append(_t("notify.left", time=notify.duration(job["eta"])))
            lines.append("▶ " + " · ".join(bits))
        waiting = [j for g in q["groups"] for j in g["jobs"]]
        if waiting:
            lines.append(_t("notify.waiting_count", n=len(waiting)))
            for job in waiting[:3]:
                what = _t("notify.what_clip", clip=job.get("clip")) if job.get("kind") == "clip" else _t("notify.what_assembly")
                lines.append(f"• {job['project']} · {job.get('branch_name') or ''} · {what}".replace(" ·  · ", " · "))
        if not lines:
            lines.append(_t("notify.nothing"))
        if q.get("paused"):
            lines.append(_t("notify.paused"))
        notify.publish(self.studio.config, _t("notify.state_title"), "\n".join(lines), priority=3, tags=("bar_chart",),
                       actions=(notify.state_button(self.studio.config),))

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
                status = (entry.get("status") or {})
                if status.get("status_str") == "error" or not status.get("completed", True):
                    messages = status.get("messages") or []
                    err = next((m[1] for m in messages if m and m[0] == "execution_error"), None)
                    interrupted = any(m and m[0] == "execution_interrupted" for m in messages)
                    if err:
                        trace = err.get("traceback") or []
                        job["error_detail"] = (f"ComfyUI node {err.get('node_id')} ({err.get('node_type')}): {err.get('exception_type', '')} "
                                               f"{err.get('exception_message', '')}\n" + ("".join(trace) if isinstance(trace, list) else str(trace)))
                    job["status"] = "error"
                    job["error"] = _t("engine.interrupted") if interrupted and not err else (
                        f"{err.get('node_type', '')} : {err.get('exception_message', _t('engine.error'))}".strip() if err else _t("engine.error"))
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
            record = {"clip": job["clip"], "name": job.get("clip_name") or "", "seed": job.get("seed"), "saved_at": time.time(),
                      "fingerprint": job.get("fingerprint"), "frames": job.get("frames"), "width": studio.get("width"),
                      "height": studio.get("height"), "refs": studio.get("refs") or {}, "parent": job.get("parent"),
                      "notes": job.get("notes") or [],
                      "studio": dict(studio, prompt_id=job.get("prompt_id"))}
            # 0.53.5: the record and the selection are written under the project's lock (the page may change the
            # selection at the same moment); the downloads above are not (they only make the take's own files)
            with projects.project_lock(name):
                tmp = meta.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, meta)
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


def _branch(job):
    return job.get("branch") or "b1"     # generations started before branches existed
