"""Internal queue, persistence, time-estimation, logging, and notification mixin for Engine."""
from __future__ import annotations

import json
import math
import os
import time
import traceback
from pathlib import Path

from . import comfy, faces, log, notify, projects, takes, vsr
from .i18n import t as _t
from .projects import StudioError

WORK_DIR = "encore"
STEP_KEYS = {
    "20": "engine.preparing",
    "19": "engine.preparing",
    "25": "engine.generating",
    "75": "engine.generating",
    "26": "engine.saving",
    "27": "engine.decoding",
    "28": "engine.preview",
}
ACTIVE = ("queued", "running")
FINISHED_MAX = 200      # 0.57: the finished generations the queue keeps (in memory: empty again after a restart)


def _branch(job):
    return job.get("branch") or "b1"     # generations started before branches existed


def _failed_dep(job):
    """Error message of a job that waited for `job`, which failed."""
    if job.get("kind") == "clip" and job.get("clip"):
        return _t("engine.clip_it_depends_on_has_failed", v0=job["clip"])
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


class _QueueMixin:
    """Job persistence, queue ordering, estimates, finished history, logs, and ntfy notifications."""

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
            log.info(
                f"jobs taken over from the last run: {len(mine)}",
                project=name,
                jobs=", ".join(
                    f"{j['id']}:{j.get('kind')}{j.get('clip') or ''}:{j['status']}{':sent' if j.get('dispatched') else ''}"
                    for j in mine
                ),
            )
        if any(j["status"] in ACTIVE for j in self.jobs.values()):
            self._ensure_socket()
            self.wake.set()

    def _save(self, name):
        keep = [
            {k: v for k, v in j.items() if k != "progress"}
            for j in self.jobs.values()
            if j["project"] == name and j["status"] in ACTIVE + ("harvest",)
        ]
        path = self._jobs_file(name)
        try:
            if keep:
                takes.write_json_atomic(path, {"jobs": keep}, indent=1)
            elif path.exists():
                path.unlink()
        except OSError as exc:
            log.warning("could not save project jobs", project=name, exc=exc)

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
            takes.write_json_atomic(self._queue_file(), data, indent=1, ensure_ascii=True)
        except OSError as exc:
            log.warning("could not save queue", exc=exc)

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

    def _branch_lookup(self, cache, project_name):
        if project_name not in cache:
            try:
                cache[project_name] = {
                    b["id"]: (b["name"], b.get("color"))
                    for b in projects.read_meta(self._project(project_name))["branches"]
                }
            except Exception:  # noqa: BLE001
                cache[project_name] = {}
        return cache[project_name]

    def queue_state(self):
        """Everything the generation manager shows (all projects)."""
        with self.lock:
            now = time.time()
            estimates = self._estimates(now)
            branch_names = {}

            def describe(job):
                branches = self._branch_lookup(branch_names, job["project"])
                name, color = branches.get(job.get("branch"), (job.get("branch_name") or job.get("branch"), None))
                return dict(
                    self._public(job),
                    **estimates.get(job["id"], {}),
                    project=job["project"],
                    branch_name=name,
                    branch_color=color,
                    dependents=len(self._dependents(job["id"])),
                )

            sent = [
                describe(j)
                for j in sorted(self.jobs.values(), key=lambda j: j.get("dispatched_at", 0))
                if j.get("dispatched") and j["status"] in ACTIVE + ("harvest",)
            ]
            groups = [
                {
                    "id": root,
                    "suspended": all(self.jobs[i].get("suspended") for i in ids),
                    "label": next((self.jobs[i].get("lot_label") for i in ids if self.jobs[i].get("lot_label")), None),
                    "jobs": [describe(self.jobs[i]) for i in ids],
                }
                for root, ids in self._groups()
            ]
            errors = [
                {"id": j["id"], "project": j["project"], "clip": j.get("clip"), "kind": j["kind"], "error": j.get("error")}
                for j in self.jobs.values()
                if j["status"] == "error"
            ]
            self._sweep_finished()
            finished = [dict(e) for e in self.finished]
        return {
            "paused": self.paused,
            "comfy_foreign": getattr(self, "comfy_foreign", 0),
            "sent": sent,
            "groups": groups,
            "waiting": sum(len(g["jobs"]) for g in groups),
            "errors": errors,
            "finished": finished,
            "socket": bool(self.socket and self.socket.connected),
        }

    # ------------------------------------------------------------------ 0.57: the finished generations
    def _finished_entry(self, job, status=None, names=None):
        """What the queue shows of a job that ended: enough to show it (and its video) when the job itself is gone."""
        st = job.get("studio") or {}
        status = status or job["status"]
        ended = job.get("ended") or time.time()
        began = job.get("t_start") or job.get("dispatched_at") or job.get("created") or ended
        names = names if names is not None else {}
        bname, color = self._branch_lookup(names, job["project"]).get(
            job.get("branch"), (job.get("branch_name") or job.get("branch"), None)
        )
        out = {
            "id": job["id"], "project": job["project"], "kind": job["kind"], "status": status, "clip": job.get("clip"),
            "clips": job.get("clips"), "first": job.get("first"), "branch": job.get("branch"), "branch_name": bname,
            "branch_color": color, "take": job.get("take") or job.get("take_id"), "export": job.get("export"),
            "vsr": job.get("vsr"), "vsr_of": job.get("vsr_of"), "source_take": job.get("source_take"),
            "faces": len(job.get("faces") or []) or None,
            "lot_label": job.get("lot_label"), "seed": job.get("seed"), "error": job.get("error") if status == "error" else None,
            "created": job.get("created"), "ended": ended, "took": max(0.0, ended - began) if status == "done" else None,
            "frames": job.get("frames"), "upscale": job.get("upscale"), "loras": job.get("loras"),
            "parentToken": job.get("parentToken"), "file": None, "record": None,
        }
        if status == "done":
            if job["kind"] == "clip" and out["take"] and job.get("clip"):
                out["file"] = f"takes/clip_{int(job['clip']):03d}/{out['take']}.mp4"
                out["record"] = {
                    "id": out["take"], "clip": int(job["clip"]), "frames": job.get("frames"), "seed": job.get("seed"),
                    "studio": {k: st.get(k) for k in ("context", "tail", "portion", "branch", "raw_start", "edit_slice") if st.get(k) is not None},
                }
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

    # ------------------------------------------------------------------ time estimates (0.74.1: MP, sampler & steps aware)
    # Durations of past generations, per unit of work (pixels x frames), kept next to config.json:
    #   prep  seconds before sampling starts (models, encoding)      - not scaled
    #   step  seconds per sampling step and per unit                 - context-matched by sampler, attention & MP
    #   post  seconds after sampling (decoding, preview, copy) per unit
    #   unit  seconds per unit for an assembly / 2-pass upscale / VSR / faces
    CLIP_TIMINGS_MAX = 120
    OTHER_TIMINGS_MAX = 60

    def _timings_path(self):
        return Path(self.studio.config_path).resolve().parent / "timings.json"

    def _timings(self):
        if getattr(self, "_timings_cache", None) is None:
            try:
                self._timings_cache = json.loads(self._timings_path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._timings_cache = {"clip": [], "assemble": []}
        return self._timings_cache

    @staticmethod
    def _job_context(job):
        """(mp, sampler, attention, steps, is_du) extracted from a clip job (works with legacy jobs too)."""
        st = job.get("studio") or {}
        models = st.get("models") or {}
        mp = job.get("mp")
        if mp is None and st.get("width") and st.get("height"):
            mp = round(int(st["width"]) * int(st["height"]) / (1024 * 1024), 4)
        sampler = str(job.get("sampler") or models.get("sampler_name") or "")
        attention = str(job.get("attention") if job.get("attention") is not None else (models.get("attention") or ""))
        steps = int(job.get("steps") or models.get("steps") or 0)
        is_du = bool(job.get("draft_upscale") or st.get("draft_upscale"))
        return mp, sampler, attention, steps, is_du

    def _record_timing(self, job):
        units, end = job.get("units"), job.get("ended") or time.time()
        if not units or not job.get("t_start"):
            return
        data = self._timings()
        if job.get("kind") in ("assemble", "vsr", "faces"):
            data.setdefault(job["kind"], []).append({"unit": max(0.0, (end - job["t_start"]) / units)})
        elif job.get("upscale"):
            mp, sampler, attention, steps, _is_du = self._job_context(job)
            entry = {"unit": max(0.0, (end - job["t_start"]) / units)}
            if mp:
                entry["mp"] = mp
            if steps > 0:
                entry["steps"] = steps
            if sampler:
                entry["sampler"] = sampler
            if attention:
                entry["attention"] = attention
            data.setdefault("clip_upscale", []).append(entry)
        else:
            if not (job.get("t_sample") and job.get("t_sample_end") and job.get("steps")):
                return
            mp, sampler, attention, steps, is_du = self._job_context(job)
            if steps <= 0:
                return
            entry = {
                "prep": max(0.0, job["t_sample"] - job["t_start"]),
                "step": max(0.0, (job["t_sample_end"] - job["t_sample"]) / steps / units),
                "post": max(0.0, (end - job["t_sample_end"]) / units),
                "units": round(float(units), 3),
                "steps": steps,
            }
            if mp:
                entry["mp"] = mp
            frames = job.get("total_frames") or job.get("frames")
            if frames:
                entry["frames"] = int(frames)
            if sampler:
                entry["sampler"] = sampler
            if attention:
                entry["attention"] = attention
            if is_du:
                entry["draft_upscale"] = True
            data.setdefault("clip", []).append(entry)
        data["clip"] = data.get("clip", [])[-self.CLIP_TIMINGS_MAX:]
        for key in ("assemble", "clip_upscale", "vsr", "faces"):
            data[key] = data.get(key, [])[-self.OTHER_TIMINGS_MAX:]
        try:
            takes.write_json_atomic(self._timings_path(), data, indent=0, ensure_ascii=True)
        except OSError as exc:
            log.warning("could not save timings", exc=exc)

    @staticmethod
    def _median(values):
        values = sorted(v for v in values if v is not None and v >= 0)
        return values[len(values) // 2] if values else None

    @classmethod
    def _estimate_step_rate(cls, entries, mp, sampler, attention):
        """Median seconds/step/unit for comparable sampler + attention + MP; extrapolates super-linearly across
        distinct MP buckets when predicting an unseen resolution (clamped exponent [0, 1.2])."""
        valid = [e for e in entries if e.get("step") is not None and e["step"] >= 0]
        if not valid:
            return None
        pool = valid
        if sampler:
            same_s = [e for e in pool if e.get("sampler") == sampler]
            if len(same_s) >= 2 or (len(same_s) == 1 and mp and same_s[0].get("mp") and abs(same_s[0]["mp"] - mp) / mp <= 0.15):
                pool = same_s
        if attention:
            same_a = [e for e in pool if e.get("attention") == attention]
            if len(same_a) >= 2:
                pool = same_a
        if mp and mp > 0:
            near = [e for e in pool if e.get("mp") and abs(float(e["mp"]) - mp) / mp <= 0.15]
            if near:
                return cls._median([e["step"] for e in near])
            # Unseen resolution: fit a bounded power law on distinct MP buckets (DiT attention scales > linearly with MP)
            by_bucket = {}
            for e in pool:
                emp = e.get("mp")
                if emp and emp > 0 and e["step"] > 0:
                    bkey = round(float(emp) * 20) / 20.0   # 0.05 MP buckets
                    by_bucket.setdefault(bkey, []).append((float(emp), float(e["step"])))
            pts = []
            for rows in by_bucket.values():
                med_mp = cls._median([r[0] for r in rows])
                med_st = cls._median([r[1] for r in rows])
                if med_mp and med_st and med_st > 0:
                    pts.append((med_mp, med_st))
            if len(pts) >= 2:
                pts.sort(key=lambda x: x[0])
                if pts[-1][0] / pts[0][0] >= 1.15:
                    xs = [math.log(p[0]) for p in pts]
                    ys = [math.log(p[1]) for p in pts]
                    mx = sum(xs) / len(xs)
                    my = sum(ys) / len(ys)
                    den = sum((x - mx) ** 2 for x in xs)
                    if den > 1e-9:
                        alpha = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
                        alpha = max(0.0, min(1.2, alpha))
                        nearest_mp, nearest_st = min(pts, key=lambda p: abs(math.log(p[0] / mp)))
                        return nearest_st * ((mp / nearest_mp) ** alpha)
        return cls._median([e["step"] for e in pool])

    def _clip_metrics(self, job):
        """(prep, step, post) matched to this job's MP, sampler, attention and draft-upscale mode."""
        entries = self._timings().get("clip", [])
        if not entries:
            return None, None, None
        mp, sampler, attention, _steps, is_du = self._job_context(job)
        step = self._estimate_step_rate(entries, mp, sampler, attention)
        # Prep: prefer same draft_upscale mode when >= 2 samples exist
        same_mode = [e for e in entries if bool(e.get("draft_upscale")) == is_du and e.get("prep") is not None]
        prep = self._median([e["prep"] for e in (same_mode if len(same_mode) >= 2 else entries)])
        # Post (VAE decode + MP4 encode): prefer comparable MP (+/-20%)
        near_post = [e for e in entries if mp and e.get("mp") and abs(float(e["mp"]) - mp) / mp <= 0.20 and e.get("post") is not None]
        post = self._median([e["post"] for e in (near_post if near_post else entries)])
        return prep, step, post

    def _estimate_upscale_unit(self, entries, job):
        """Seconds per unit for 2-pass upscale, matching sampler/MP and scaling linearly with total steps when known."""
        valid = [e for e in entries if e.get("unit") is not None and e["unit"] >= 0]
        if not valid:
            return None
        mp, sampler, _attention, steps, _is_du = self._job_context(job)
        pool = valid
        if sampler:
            same_s = [e for e in pool if e.get("sampler") == sampler]
            if same_s:
                pool = same_s
        if mp and mp > 0:
            near = [e for e in pool if e.get("mp") and abs(float(e["mp"]) - mp) / mp <= 0.15]
            if near:
                pool = near
        if steps > 0:
            scaled = [
                float(e["unit"]) * (steps / int(e["steps"])) if e.get("steps") and int(e["steps"]) > 0 else float(e["unit"])
                for e in pool
            ]
            return self._median(scaled)
        return self._median([e["unit"] for e in pool])

    def _total_estimate(self, job):
        """Expected duration of a whole job, from past ones (None if unknown)."""
        data, units = self._timings(), job.get("units")
        if not units:
            return None
        if job.get("kind") in ("assemble", "vsr", "faces"):
            unit = self._median([e.get("unit") for e in data.get(job["kind"], [])])
            return unit * units if unit is not None else None
        if job.get("upscale"):
            unit = self._estimate_upscale_unit(data.get("clip_upscale", []), job)
            return unit * units if unit is not None else None
        prep, step, post = self._clip_metrics(job)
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
        units = job.get("units") or 0
        if job.get("kind") in ("assemble", "vsr", "faces") or job.get("upscale"):
            total = self._total_estimate(job)
            return max(0.0, total - (now - job.get("t_start", now))) if total is not None else None
        _prep, _step, post = self._clip_metrics(job)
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
        sent = sorted(
            (j for j in self.jobs.values() if j["status"] in ACTIVE and j.get("dispatched")),
            key=lambda j: (j["status"] != "running", j.get("dispatched_at", 0)),
        )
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
        out = {
            k: job.get(k)
            for k in (
                "id", "kind", "clip", "token", "parentToken", "parentJob", "status", "progress", "step",
                "error", "take", "created", "seed", "preview", "previewMime", "branch",
                "clips", "first", "export", "eta", "start_in", "takes", "upscale", "suspended", "take_id", "leaf",
                "frames", "loras", "lot", "waitFor", "comfy_ahead", "at_least",
                "vsr", "vsr_of", "source_take", "lot_label", "copied",
            )
        }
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
            out["record"] = {
                "id": job["take_id"],
                "seed": job.get("seed"),
                "pending": True,
                "studio": {
                    k: st.get(k)
                    for k in ("branch", "portion", "predecessor", "loras", "extra_loras", "models", "upscale", "draft_upscale", "line", "retake_of")
                    if st.get(k) is not None
                },
            }
        if job.get("pending"):
            out["waiting_for"] = _t(
                "engine.waiting_for_clips",
                count=len(job["pending"]),
                clips=_ranges(sorted(int(k) for k in job["pending"])),
            )
        return out

    # ---------------------------------------------------------------- the error log (0.53.1)
    @staticmethod
    def _log_fields(job):
        studio = job.get("studio") or {}
        return {
            "project": job.get("project"),
            "branch": job.get("branch_name") or job.get("branch"),
            "kind": job.get("kind"),
            "clip": job.get("clip"),
            "take": job.get("take_id"),
            "job": job.get("id"),
            "prompt": job.get("prompt_id"),
            "seed": job.get("seed"),
            "size": f"{studio.get('width')}x{studio.get('height')}" if studio.get("width") else None,
        }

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
                log.error(
                    f"{'assembly' if job.get('kind') == 'assemble' else 'generation'} failed: {job.get('error')}",
                    detail=job.get("error_detail"),
                    **self._log_fields(job),
                )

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
                    if (
                        job["status"] in ("running", "harvest")
                        and job.get("kind") == "clip"
                        and not job.get("notified_start")
                        and job.get("dispatched")
                    ):
                        job["notified_start"] = True
                        start = start or dict(job)
                elif job["status"] in ("done", "error") and job["id"] in seen and not job.get("notified"):
                    job["notified"] = True
                    seen.discard(job["id"])
                    if not job.get("dep_of"):
                        ends.append(
                            dict(
                                job,
                                dependents_failed=sum(1 for j in self.jobs.values() if j.get("dep_of") == job["id"]),
                                held_at=now,
                            )
                        )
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
            took = notify.duration(
                (job.get("ended") or time.time()) - (job.get("t_start") or job.get("dispatched_at") or job.get("created") or time.time())
            )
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
                lines += [
                    where,
                    _t(
                        "notify.assembly_body",
                        name=job.get("export") or "",
                        clips=_ranges(list(range(int(job.get("first") or 1), int(job.get("clips") or 0) + 1))) or "?",
                        took=took,
                    ),
                ]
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
            where = " · ".join(
                x
                for x in (
                    job["project"],
                    job.get("branch_name") or "",
                    _t("notify.what_clip", clip=job.get("clip")) if job.get("kind") == "clip" else _t("notify.what_assembly"),
                )
                if x
            )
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
        notify.publish(
            self.studio.config,
            _t("notify.state_title"),
            "\n".join(lines),
            priority=3,
            tags=("bar_chart",),
            actions=(notify.state_button(self.studio.config),),
        )
