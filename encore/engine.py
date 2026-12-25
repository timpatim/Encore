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

import json
import random
import threading
import time
import uuid
from pathlib import Path

from . import assembler, comfy, faces, log, notify, plan_core, plans, projects, sigmas, takeplan, takes, vsr
from ._engine_dispatch import _DispatchMixin
from ._engine_harvest import _HarvestMixin
from ._engine_queue import ACTIVE, FINISHED_MAX, STEP_KEYS, WORK_DIR, _QueueMixin, _branch, _failed_dep, _ranges
from .diagnostic import Diagnostic
from .exports import export_name
from .i18n import t as _t
from .projects import StudioError
from .workflows import clip_needs, draft_upscale_plan, kj_frames_value, latent_frames, missing_nodes, parse_sigmas, upscale_plan


class Engine(_QueueMixin, _DispatchMixin, _HarvestMixin):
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
        (log.info if connected else log.warning)(
            f"ComfyUI event connection {'opened' if connected else 'lost'}",
            url=self.socket_url,
            client=self.client_id,
            jobs_sent=",".join(active),
        )

    def _object_info(self, force=False):
        if force or not self.info or time.time() - self.info_time > 60:
            self.info = self.client.object_info()
            self.info_time = time.time()
        return self.info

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
            return self._generate(
                name, int(clip_index), (after or "").strip() or None, (plan_from or "").strip() or None,
                entry, None if seed in (None, "") else int(seed), branch or None, loras,
                upscale_settings, edit_instruction, line=bool(line),
            )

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
        return {
            "index": index, "record": record, "branch": branch_id, "after": after, "children": children, "tree": tree,
            "line": line, "context": context_end, "tail": tail, "frames": frames,
        }

    def retake_info(self, name, take_id):
        """For the button and its window: whether take_id can be made again keeping what follows it, and what would be
        copied (the whole tree, or the selected chain)."""
        try:
            with self.launch_lock:
                target = self._retake_target(name, take_id)
        except StudioError as exc:
            return {"ok": False, "reason": str(exc)}
        return {
            "ok": True, "clip": target["index"], "tree": len(target["tree"]), "line": len(target["line"]),
            "context": target["context"], "frames": target["frames"],
        }

    def retake(self, name, take_id, copy="tree", seed=None):
        """« ↻ Refaire en gardant la suite »: a new take of the clip of take_id, sister of it, kept at both ends (its
        start continues the same take, its end is the end of take_id); once made, the takes that continued take_id
        (copy: "tree", all of them up to the first new scene, or "line": the selected chain) are copied after it."""
        with self.launch_lock:
            target = self._retake_target(name, take_id)
            ids = [t for _i, t in (target["line"] if copy == "line" else target["tree"])]
            retake = {
                "take": take_id, "context": target["context"], "tail": target["tail"], "frames": target["frames"],
                "copy": {"mode": "line" if copy == "line" else "tree", "ids": ids},
            }
            return self._generate(
                name, target["index"], target["after"], None, None, None if seed in (None, "") else int(seed),
                target["branch"], None, None, None, retake=retake,
            )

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
            steps = int(branch.get("steps") or settings.get("steps") or 8)
            w, h = int(branch.get("width") or 960), int(branch.get("height") or 544)
            mp = round(w * h / (1024 * 1024), 4)
            br_sampler = str(branch.get("sampler_name") or "")
            br_attention = str(branch.get("attention") or "")
            items, total, known = [], 0.0, True
            skip = set(line) if on_line else set()        # the line's takes after clips left free (a duplicated branch)
            gaps = set(twig.get("gaps") or []) if not on_line else set()     # 0.53.9: clips without a take before a new scene
            du_cfg = branch.get("draft_upscale") if isinstance(branch.get("draft_upscale"), dict) else None
            du_takes = (du_cfg.get("takes") or {}) if (on_line and du_cfg) else {}
            du_steps = None
            if du_cfg:
                try:
                    du_steps = len(parse_sigmas(du_cfg.get("pass2_sigmas"), "pass 2")) - 1
                except StudioError:
                    du_steps = 4
            du_sampler = str((du_cfg or {}).get("pass2_sampler") or br_sampler)
            br_up = projects.upscale_of(branch)
            up_enabled = bool(br_up.get("enabled"))
            up_steps = None
            if up_enabled:
                try:
                    up_steps = sum(upscale_plan(br_up, w, h, steps)["steps"])
                except StudioError:
                    up_steps = steps
            for clip in plan["clips"]:
                if on_line and (clip["index"] <= end or clip["index"] in skip):
                    continue
                if not on_line and clip["index"] <= twig["locked"] and clip["index"] not in gaps:
                    continue
                is_du = str(clip["index"]) in du_takes
                is_up = up_enabled and not is_du
                du_tail = int((du_takes.get(str(clip["index"])) or {}).get("tail") or 0) if is_du else 0
                c_frames = int(clip["frames"]) + du_tail
                estimate = self._total_estimate({
                    "units": w * h * c_frames / 1e6,
                    "mp": mp,
                    "frames": c_frames,
                    "steps": du_steps if is_du else (up_steps if is_up else steps),
                    "sampler": du_sampler if is_du else br_sampler,
                    "attention": br_attention,
                    "upscale": is_up,
                    "draft_upscale": is_du,
                })
                if estimate is None:
                    known = False
                else:
                    total += estimate
                items.append({"clip": clip["index"], "name": clip.get("name") or "", "frames": clip["frames"],
                              "new_scene": not (clip["continue"] and clip["index"] > 1),
                              **({"draft_upscale": True} if is_du else {})})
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
                assembly = self._assemble_twig(name, last, lot=lot, lot_label=label, fill=None if on_line else made)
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
                if spec.get("song"):
                    out.add(spec["song"])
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
            return {
                j["take_id"]: (
                    j["clip"],
                    {"id": j["take_id"], "frames": j["frames"], "studio": j.get("studio") or {}, "seed": j.get("seed"), "job": j["id"]},
                )
                for j in self.jobs.values()
                if j["project"] == name and j.get("kind") == "clip" and j.get("take_id") and j["status"] in ACTIVE + ("harvest",)
            }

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
        return self._make_assembly(
            name, path, raw, plan, project["settings"], branch, chosen, count, leaf=leaf_id,
            pending=waiting, wait_for=list(waiting.values()), lot=lot, lot_label=lot_label, first=first,
        )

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
        start = plan.get("start_video") if (plan.get("start_video") or {}).get("in_assembly") and first == 1 else None
        edit = plan.get("edit_video") if (plan.get("edit_video") or {}).get("sound") == "original" else None
        start_video = self._assembly_video(path, plan, start, "engine.start_video_not_chosen") if start else None
        edit_video = self._assembly_video(path, plan, edit, "engine.edit_video_not_chosen") if edit else None
        if not free and not projects.safe_join(path, branch.get("song") or "").is_file():
            raise StudioError(_t("engine.song_of_branch_not_found", v0=branch["name"]))
        size = [branch.get("width"), branch.get("height")]
        job = {
            "id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False,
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
            "units": int(size[0]) * int(size[1]) * int(plan_core.timeline(plan)[count - 1]["end"]) / 1e6,
        }
        with self.lock:
            self.jobs[job["id"]] = job
            self._enqueue(job)
            self._save(name)
        self.wake.set()
        return self._public(job)

    @staticmethod
    def _assembly_video(path, plan, spec_part, err_key):
        rel = projects.video_file(path, plan)
        video_file = projects.safe_join(path, rel or "")
        if not rel or not video_file.is_file():
            raise StudioError(_t(err_key))
        return {"name": spec_part["ref"], "video": rel, "sha": takes.file_sha(video_file)}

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
        job = {
            "id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False, "project": name,
            "branch": takes.take_branch(record, None) or "b1", "kind": "vsr", "vsr": scale, "source_take": take_id,
            "clip": index, "token": None, "parentToken": None, "parentJob": None, "waitFor": [], "lot": lot,
            "lot_label": lot_label, "status": "queued", "progress": None, "step": None, "error": None, "take": None,
            "take_id": None, "created": time.time(), "seed": None, "frames": frames or None,
            "crf": int(settings.get("crf") or 19), "size": [w * scale, h * scale] if w and h else None,
            "units": (w * h * frames / 1e6) or None,
        }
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
                "units": (size[0] * size[1] * frames / 1e6) or None,
            })
            with self.lock:
                self.jobs[job["id"]] = job
                self._enqueue(job)
                self._save(name)
        self.wake.set()
        return self._public(job)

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
        return {
            "available": available, "takes": faces.listing(path), "running": running,
            "strength": faces.DEFAULT_STRENGTH, "min": faces.MIN_STRENGTH, "max": faces.MAX_STRENGTH, "max_faces": faces.MAX_FACES,
            "near": faces.LOW_STRENGTH, "near_min": faces.MIN_NEAR, "near_max": faces.MAX_NEAR,
            "plus_enabled": faces.plus_of(self.studio.config),
            "tonematch_enabled": faces.tonematch_of(self.studio.config),
        }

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
            job = {
                "id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False, "project": name,
                "branch": takes.take_branch(record, None) or "b1", "kind": "faces", "source_take": take_id,
                "clip": index, "faces": wanted, "passes": passes, "how": how, "phase": "analyse", "token": None, "parentToken": None,
                "parentJob": None, "waitFor": [], "lot": None, "lot_label": None, "status": "queued", "progress": None,
                "step": None, "error": None, "take": None, "take_id": None, "created": time.time(),
                "seed": int(record.get("seed") or 0) % 2 ** 31, "frames": total or None, "size": [w, h] if w and h else None,
                "units": (faces.CANVAS ** 2 * total * len(passes) / 1e6) or None,
            }
            with self.lock:
                self.jobs[job["id"]] = job
                self._enqueue(job)
                self._save(name)
        self.wake.set()
        return self._public(job)

    def active_in_branch(self, name, branch, default):
        return any(j["project"] == name and _branch(j) == branch and j["status"] in ACTIVE + ("harvest",) for j in self.jobs.values())

    def active(self, name):
        return [j for j in self.jobs.values() if j["project"] == name and j["status"] in ACTIVE + ("harvest",)]

    # ------------------------------------------------------------------ launching
    def _resolve_previous_take(self, path, name, index, after, branch_id, line, known, pending):
        scene_start = index > 1 and self._starts_scene(path, branch_id, index, known, pending)
        if line:
            if not branch_id:
                raise StudioError(_t("engine.no_branch_create_one_with_new"))
            cells = plans.line_of(path, branch_id, known, pending)
            if index in cells:
                raise StudioError(_t("engine.line_cell_done", index=index))
            if index > 1 and (index - 1) not in cells and not scene_start:
                raise StudioError(_t("engine.line_cell_order", index=index, before=index - 1))
            after = cells.get(index - 1)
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
            branch_id = takes.take_branch(after_record, branch_id)
        if not branch_id:
            raise StudioError(_t("engine.no_branch_create_one_with_new"))
        return after, after_job, branch_id

    def _compose_launch_plan(self, path, name, index, after, plan_from, entry, branch_id, edit_instruction, line, known, pending):
        prefer = plans.selection_prefer(path, branch_id)
        if after and index > 1:
            prefer = {**prefer, index - 1: after}
        source = plans.plan_of(path, branch_id, None if line else (plan_from or after), known, pending, project_name=name, prefer=prefer)
        if plan_from and after and index > 1 and (len(source["chain"]) < index - 1 or source["chain"][index - 2] != after):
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
        plan = plan_core.normalize(json.loads(json.dumps(composed)))
        return composed, plan, entry

    @staticmethod
    def _build_launch_settings(settings, branch, take_loras, upscale_settings):
        branch_gen = {k: branch[k] for k in projects.BRANCH_GEN_KEYS if k != "loras" and k in branch}
        settings = dict(settings, **branch_gen, width=int(branch.get("width") or 960), height=int(branch.get("height") or 544))
        problem = plan_core.check_size(settings["width"], settings["height"])
        if problem:
            raise StudioError(_t("engine.branch", v0=branch["name"], problem=problem))
        # 0.74: unified full LoRA stack (per-take override replaces the branch stack)
        raw_loras = (
            projects.clean_branch_loras(take_loras, keep_empty=True)
            if take_loras is not None
            else projects.clean_branch_loras(branch.get("loras"), keep_empty=True)
        )
        if any(l.get("enabled") and not l.get("name") for l in raw_loras):
            raise StudioError(_t("engine.an_active_lora_has_no_file"))
        active = [{"name": l["name"], "strength": float(l["strength"]), "enabled": True} for l in raw_loras if l.get("enabled") and l.get("name")]
        settings = dict(settings, loras=active)
        up_settings, up_source = projects.upscale_of(branch), "branch"
        if upscale_settings is not None:
            up_settings, up_source = projects.clean_upscale(upscale_settings), "take"
        upscale = upscale_plan(up_settings, settings["width"], settings["height"], settings["steps"]) if up_settings["enabled"] else None
        tail_setting = projects.sigma_tail_of(branch)
        tail_off = sigmas.why_off(tail_setting, settings, upscale)
        manual_sigmas = sigmas.schedule(tail_setting, settings) if tail_off is None else None
        return settings, raw_loras, up_settings, up_source, upscale, tail_setting, manual_sigmas

    @staticmethod
    def _compute_tail(plan, branch, index, clip, free, upscale, retake, draft_upscale=None):
        if retake:
            return int(retake["tail"]), None
        if draft_upscale:
            return int(draft_upscale.get("tail") or 0), None
        if not projects.geiru_of(branch):
            return 0, None
        if plan_core.edit_slice(plan, index):
            return 0, _t("engine.geiru_not_on_edit")
        if int(clip["frames"]) + projects.GEIRU_FRAMES > plan_core.HARD_MAX_FRAMES:
            return 0, _t("engine.geiru_too_long", frames=int(clip["frames"]))
        if free and upscale:
            return 0, _t("engine.geiru_not_with_upscale_free")
        return projects.GEIRU_FRAMES, None

    def _collect_clip_files(self, path, branch, refs, free):
        files = {}
        for ref in refs:
            files[ref["name"]] = {"image": None, "voice": None, "image_sha": None, "voice_sha": None}
            for kind in ("image", "voice", "video"):
                if ref.get(kind):
                    local_file = projects.safe_join(path, ref[kind])
                    if not local_file.is_file():
                        raise StudioError(_t("engine.file_of_not_found", v0=ref["name"], v1=ref[kind]))
                    files[ref["name"]][kind] = ref[kind]
                    files[ref["name"]][kind + "_sha"] = takes.file_sha(local_file)
        song_sha = None
        if not free:
            song_file = projects.safe_join(path, branch["song"])
            if not song_file.is_file():
                raise StudioError(_t("engine.song_not_found", v0=branch["song"]))
            song_sha = takes.file_sha(song_file)
        return files, song_sha

    def _check_comfy_requirements(self, path, index, after, known, clip, free, settings, upscale, refs, tail, retake, check_loras, draft_upscale=None):
        try:
            info = self._object_info()
        except comfy.ComfyError as exc:
            raise StudioError(str(exc)) from exc
        missing = missing_nodes(
            info, settings, music=not free, upscale=upscale,
            video=any(r.get("video") for r in refs), voices=free and any(r.get("voice") for r in refs),
            continues=bool(clip["continue"] and index > 1), silent_tail=bool(free and tail and not retake and not draft_upscale),
            end_lock=bool(retake), draft_upscale=draft_upscale,
        )
        if missing:
            raise StudioError(
                _t("engine.nodes_missing_from_comfyui")
                + ", ".join(missing)
                + (_t("engine.kjnodes_preview_install_comfyui_kjnodes_or") if "ModelPreviewOverrideKJ" in missing else "")
                + (_t("engine.multiref_needed") if any(n.startswith("MiniMaxH3") and n not in ("MiniMaxH3SigmaShift", "MiniMaxH3ReferenceToVideo") for n in missing) else "")
            )
        if clip["continue"] and index > 1 and after in known and not takes.latent_ok(path, index - 1, after):
            raise StudioError(_t("engine.take_cannot_be_continued", take=after))
        if check_loras:
            known_loras = set(((((info.get("LoraLoaderModelOnly") or {}).get("input") or {}).get("required") or {}).get("lora_name") or [[]])[0] or [])
            unknown = [l["name"] for l in check_loras if known_loras and l.get("name") and l["name"] not in known_loras]
            if unknown:
                raise StudioError(_t("engine.lora_not_found_in_comfyui") + ", ".join(unknown))
        return info

    def _generate(self, name, index, after, plan_from, entry, forced_seed, branch_id, take_loras, upscale_settings,
                  edit_instruction, lot=None, lot_label=None, line=False, retake=None):
        path = self._project(name)
        project = projects.read_project(self.studio.root, name)
        settings, branches = project["settings"], project["branches"]
        known = plans.records_by_id(path)
        pending = self._pending_takes(name)
        after, after_job, branch_id = self._resolve_previous_take(path, name, index, after, branch_id, line, known, pending)
        if line:
            plan_from, entry = None, None
        branch = projects.find_branch(branches, branch_id)
        raw, plan, entry = self._compose_launch_plan(
            path, name, index, after, plan_from, entry, branch_id, edit_instruction, line, known, pending
        )
        clip = plan["clips"][index - 1]
        free = plan["mode"] == "free"
        settings, raw_loras, up_settings, up_source, upscale, tail_setting, manual_sigmas = self._build_launch_settings(
            settings, branch, take_loras, upscale_settings
        )
        active_loras_list = [{"name": l["name"], "strength": l["strength"]} for l in projects.active_loras(settings)]
        # 0.73: locked draft-upscale pass-2 (pending master-line draft clip, or fork of a draft-upscaled take)
        draft_upscale = None
        du_branch = branch.get("draft_upscale") if isinstance(branch.get("draft_upscale"), dict) else None
        du_entry = (du_branch.get("takes") or {}).get(str(index)) if du_branch else None
        from_draft_fork = (
            not line and plan_from and plan_from in known
            and bool((known[plan_from][1].get("studio") or {}).get("draft_upscale"))
        )
        if du_entry and not retake and (line or from_draft_fork):
            upscale = None
            manual_sigmas = None
            draft_upscale = draft_upscale_plan(
                du_branch, du_entry.get("width") or (du_branch.get("source_size") or [0, 0])[0],
                du_entry.get("height") or (du_branch.get("source_size") or [0, 0])[1],
                settings["width"], settings["height"],
            )
            if take_loras is not None and draft_upscale.get("pass2_loras") is not None:
                draft_upscale["pass2_loras"] = [dict(l, enabled=True) for l in active_loras_list]
            dst_lat, _ = projects.draft_upscale_files(path, branch_id, index)
            if not dst_lat.is_file() and not takes.latent_ok(path, index, du_entry["take"]):
                raise StudioError(_t("projects.draft_upscale_no_latent", index=index, take=du_entry["take"]))
            draft_upscale.update(draft_take=du_entry["take"], branch=branch_id, clip_index=index, tail=int(du_entry.get("tail") or 0))
        tail, tail_note = self._compute_tail(plan, branch, index, clip, free, upscale, retake, draft_upscale=draft_upscale)
        context_latent = 0
        if (upscale or draft_upscale) and clip["continue"]:     # clip 1 too when it continues the start video
            context = int(plan_core.timeline(plan)[index - 1]["context"])
            context_latent = latent_frames(context) if context else 0
        refs, problems = clip_needs(plan, index, {"video": projects.video_file(path, plan), "song": branch.get("song") or ""})
        if problems:
            raise StudioError(_t("engine.clip_references_button_of_branch", index=index, v1=", ".join(problems), v2=branch["name"]))
        if forced_seed is not None:
            if not 0 <= forced_seed <= 2 ** 48:
                raise StudioError(_t("engine.invalid_seed_an_integer_from_0"))
            seed = forced_seed
        else:
            seed = random.getrandbits(48)
        token = uuid.uuid4().hex[:8]
        take_id = f"s{seed}_{token}"
        info = self._check_comfy_requirements(path, index, after, known, clip, free, settings, upscale, refs, tail, retake, active_loras_list, draft_upscale=draft_upscale)
        settings = dict(settings, _kj_frames_value=kj_frames_value(info, settings))
        files, song_sha = self._collect_clip_files(path, branch, refs, free)
        cont = clip["continue"] and index > 1
        spec = {
            "raw": raw, "mode": plan["mode"], "refs": [r["name"] for r in refs], "files": files,
            "song": None if free else branch["song"], "song_sha": song_sha,
            "parent_take": after if cont and after in known else None,
            "settings": settings, "upscale": upscale, "draft_upscale": draft_upscale, "context_latent": context_latent, "sigmas": manual_sigmas,
            "tail": tail, "tail_note": tail_note,
            **({"end_lock": {k: retake[k] for k in ("take", "context", "tail", "frames")}, "copy": retake["copy"]} if retake else {}),
        }
        studio_info = {
            "branch": branch_id,
            "refs": {n: {"image": f["image_sha"], "voice": f["voice_sha"], **({"video": f["video_sha"]} if f.get("video") else {})}
                     for n, f in files.items()},
            "files": {n: {"image": f["image"], "voice": f["voice"], **({"video": f["video"]} if f.get("video") else {})}
                      for n, f in files.items()},
            "width": int(settings["width"]), "height": int(settings["height"]),
            "ref_image_size": branch.get("ref_image_size") or projects.DEFAULT_REF_SIZE,
            **({"song": song_sha, "song_file": branch["song"]} if not free else {}),
            "models": dict(
                {k: settings.get(k) for k in ("unet_name", "weight_dtype", "clip_name", "video_vae", "audio_vae",
                                              "sampler_name", "scheduler", "steps", "shift_video", "shift_audio", "attention")},
                loras=active_loras_list,
                **({"sigma_tail": {"steps": tail_setting["steps"], "strength": tail_setting["strength"],
                                   "sigmas": [round(v, 6) for v in manual_sigmas]}} if manual_sigmas else {}),
            ),
            "loras": raw_loras,
            "extra_loras": [],
            "portion": {"clip": dict(entry, defs=plan_core.snapshot_defs(raw, plan, index))},
            "predecessor": after,
            "raw_start": plan_core.timeline(plan)[index - 1]["raw_start"],
            "context": int(plan_core.timeline(plan)[index - 1]["context"]) if clip["continue"] else 0,
            **({"edit_slice": list(esl)} if (esl := plan_core.edit_slice(plan, index)) else {}),
            **({"tail": tail} if tail else {}),
            **({"line": True} if line else {}),
            **({"retake_of": retake["take"]} if retake else {}),
        }
        if upscale:
            studio_info["upscale"] = {
                k: upscale[k]
                for k in ("summary", "upscaler", "model", "w0", "h0", "start_mp", "steps", "pass1", "pass2", "pass2_loras", "pass2_sampler")
            }
            studio_info["upscale"].update(settings={k: v for k, v in up_settings.items() if k != "enabled"}, source=up_source)
        if draft_upscale:
            studio_info["draft_upscale"] = {
                k: draft_upscale[k]
                for k in ("summary", "upscaler", "model", "w0", "h0", "factor", "steps", "pass2", "pass2_loras", "pass2_sampler", "lock_audio")
            }
            studio_info["draft_upscale"].update(source_take=draft_upscale["draft_take"], source_branch=du_branch.get("source_branch"))
        total_frames = int(clip["frames"]) + tail
        job_steps = int(draft_upscale["steps"]) if draft_upscale else (sum(upscale["steps"]) if upscale else int(settings["steps"]))
        job_sampler = str((draft_upscale.get("pass2_sampler") or settings.get("sampler_name") or "") if draft_upscale else (settings.get("sampler_name") or ""))
        job = {
            "units": int(settings["width"]) * int(settings["height"]) * total_frames / 1e6,
            "mp": round(int(settings["width"]) * int(settings["height"]) / (1024 * 1024), 4),
            "total_frames": total_frames,
            "steps": job_steps, "upscale": bool(upscale), "draft_upscale": bool(draft_upscale),
            "sampler": job_sampler, "attention": str(settings.get("attention") or ""),
            "id": "j" + uuid.uuid4().hex[:15], "prompt_id": None, "dispatched": False, "spec": spec,
            "project": name, "branch": branch_id, "kind": "clip", "clip": index, "token": token, "take_id": take_id,
            "frames": int(clip["frames"]),
            "parentToken": after.split("_")[-1] if cont and after else None,
            "parentJob": after_job if cont else None, "seed": seed, "status": "queued", "loras": active_loras_list,
            "progress": None, "step": None, "error": None, "take": None, "created": time.time(), "studio": studio_info,
            "lot": lot, "lot_label": lot_label,
        }
        plans.freeze(path, branch_id, index if line else None,
                     (studio_info["portion"]["clip"].get("defs") or {}).get("subjects") or {} if line else (), known, pending)
        if not line:
            plans.set_suite(path, take_id, index, plans.suite_from(raw, index))
        with self.lock:
            self.jobs[job["id"]] = job
            self._enqueue(job)
            self._save(name)
        self.wake.set()
        return self._public(job)
