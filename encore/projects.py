"""Encore - projects on disk (standard library only).

A project is a folder of the projects root:

    <root>/<name>/
        project.json     studio settings: models, sampling, picture size, which file is which reference
        plans.json       the master plan of each branch and the suite of each take (encore/plans.py)
        selection.json   the selected twig
        refs/images/     imported reference images
        refs/voices/     imported voice samples
        refs/songs/      imported songs
        refs/videos/     imported videos (a plan can start from a segment of one)
        takes/           generated takes (step 2)
        store/           files kept once, by content hash (step 3)
        exports/         final videos (step 4)
"""
from __future__ import annotations

from .i18n import t as _t
import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import plan_core, takes

STUDIO_VERSION = "0.74.1"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
RESOURCE_KINDS = {
    "images": (".png", ".jpg", ".jpeg", ".webp", ".bmp"),
    "voices": (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus"),
    "songs": (".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus"),
    "videos": (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"),
}
SUBDIRS = ("refs/images", "refs/voices", "refs/songs", "refs/videos", "takes", "store", "exports")
DEFAULT_SETTINGS = {
    "unet_name": "minimax_h3_ref2va_pruned_int8_convrot.safetensors", "weight_dtype": "default",
    "clip_name": "qwen3vl_32b_minimax_h3_int8_convrot.safetensors", "clip_type": "minimax",
    "video_vae": "minimax_h3_video_vae_int8_convrot.safetensors", "audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
    "attention": "comfy kitchen attention",
    "loras": [{"name": "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors", "strength": 1.0, "enabled": True}],
    "shift_video": 12.0, "shift_audio": 3.0, "sampler_name": "res_multistep", "scheduler": "simple", "steps": 8,
    "crf": 19,
    # live preview: "comfy" (ComfyUI's own) or "kj" (KJNodes Model Preview Override)
    "preview_mode": "comfy", "kj_tiny_vae": "none", "kj_frames": -1, "kj_fps": 7, "kj_audio": True,
    "kj_max_res": 512, "kj_quality": 80,
}


class StudioError(Exception):
    """An error meant for the user (shown as is). ``code``: a fixed word the interface can test (the message
    itself is translated)."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- configuration
def default_config():
    return {
        "projects_root": str(Path.home() / "Documents" / _t("projects.encore_projects")),
        "comfy_url": "http://127.0.0.1:8188",
        "purge_comfy_copy": True,       # remove ComfyUI's copy of the takes once they are in the project
    }


def load_config(path: Path):
    config = default_config()
    try:
        config.update(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return config


def migrate_settings(settings):
    """Settings of version 0.2.2 and older had a single LoRA (lora_name, lora_strength)."""
    out = dict(settings)
    if "loras" not in out:
        name = out.get("lora_name")
        out["loras"] = [{"name": name, "strength": float(out.get("lora_strength", 1.0)), "enabled": True}] if name else []
    out.pop("lora_name", None)
    out.pop("lora_strength", None)
    clean = []
    for item in out.get("loras") or []:
        if isinstance(item, dict):
            clean.append({"name": str(item.get("name") or ""), "strength": float(item.get("strength", 1.0)),
                          "enabled": bool(item.get("enabled", True))})
    out["loras"] = clean
    return out


BRANCH_SET_KEYS = ("song", "width", "height", "ref_image_size")     # what a branch holds (never in defaults or project settings)
# 0.74: diffusion model, full LoRA stack and sampling live on each branch (kept in defaults.json for new projects)
BRANCH_GEN_KEYS = (
    "unet_name", "weight_dtype", "loras",
    "attention", "sampler_name", "scheduler", "steps", "shift_video", "shift_audio",
)
DEFAULT_BRANCH_SIZE = (960, 544)        # 16:9, 0.5 megapixel as ComfyUI counts it (1 MP = 1024 × 1024)
REF_SIZES = ("match", "max")             # how H3 sizes the reference pictures (a branch setting, no longer in the plan)
DEFAULT_REF_SIZE = "max"


# latent upscale (branch setting): first pass at a lower size, latent upscale, second pass at the branch size
DEFAULT_UPSCALE = {
    "enabled": False,
    "start_mp": 0.2,                    # first pass, in megapixels as ComfyUI counts them (1 MP = 1024 x 1024)
    "pass1_mode": "split",              # "split": first steps of the normal schedule ; "manual": sigmas below
    "pass1_steps": 4,
    "pass1_sigmas": "0.9231, 0.8780, 0.8000, 0.6316",
    "pass2_mode": "manual",             # "manual": sigmas below ; "rest": the rest of the normal schedule
    "pass2_sigmas": "0.9035, 0.8000, 0.6316, 0.3158, 0",
    "upscaler": "lbh3d",                # "lbh3d" / "lbh2d" (LBH-123-AI nodes) or "builtin" (ComfyUI's node)
    "model": "",                        # upscale model file
    "sharpness": 1,                     # LBH 2D only
    "pass2_loras": None,                # None = the same LoRA as the first pass, else a list like settings["loras"]
    "pass2_sampler": "",                # "" = the same sampler
}
UPSCALE_KEYS = set(DEFAULT_UPSCALE)

# 0.73: draft-to-target latent upscale (branch created from a lower-res branch's selection; locked once created)
DEFAULT_DRAFT_UPSCALE = {
    "upscaler": "lbh3d",
    "model": "",
    "sharpness": 1,
    "pass2_sigmas": "0.8000, 0.6316, 0.3158, 0",
    "pass2_loras": None,
    "pass2_sampler": "",
    "lock_audio": True,
}
DRAFT_UPSCALE_KEYS = set(DEFAULT_DRAFT_UPSCALE)


def clean_draft_upscale(value):
    if value is not None and not isinstance(value, dict):
        raise StudioError(_t("projects.upscale_invalid_settings"))
    out = json.loads(json.dumps(DEFAULT_DRAFT_UPSCALE))
    out.update({k: v for k, v in (value or {}).items() if k in DRAFT_UPSCALE_KEYS})
    out["lock_audio"] = bool(out.get("lock_audio", True))
    out["sharpness"] = int(out.get("sharpness") or 1)
    return out


def draft_upscale_files(path: Path, branch_id: str, index: int):
    """(latent .safetensors, preview .mp4) saved for a pending draft-upscale clip of `branch_id`."""
    base = path / "store" / "draft_upscale" / str(branch_id) / f"clip_{int(index):03d}"
    return base.with_suffix(".safetensors"), base.with_suffix(".mp4")


def _link_or_copy(src: Path, dst: Path):
    import os
    import shutil
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def upscale_of(branch):
    return clean_upscale(branch.get("upscale"))


def sigma_tail_of(branch):
    """0.54: « adoucir la fin du débruitage » of a branch (sigmas.clean_tail)."""
    from . import sigmas
    return sigmas.clean_tail(branch.get("sigma_tail"))


def geiru_of(branch):
    """0.56: « tampon de fin » (Geiru drop) of a branch: each clip is generated GEIRU_FRAMES longer, the clip after it
    continues from the end of its planned part (the extra frames are dropped from the latent sent to it)."""
    return bool(branch.get("geiru"))


GEIRU_FRAMES = 17


def clean_upscale(value):
    """A complete set of upscale settings: the known keys of value over the defaults."""
    if value is not None and not isinstance(value, dict):
        raise StudioError(_t("projects.upscale_invalid_settings"))
    out = json.loads(json.dumps(DEFAULT_UPSCALE))
    out.update({k: v for k, v in (value or {}).items() if k in UPSCALE_KEYS})
    return out


def start_size(mp, width, height):
    """First-pass size: same proportions as the branch, mp megapixels (1024 x 1024), multiples of 32."""
    ratio = width / height
    pixels = float(mp) * 1024 * 1024
    r32 = lambda v: max(64, int(round(v / 32)) * 32)
    return r32((pixels * ratio) ** 0.5), r32((pixels / ratio) ** 0.5)


def check_ref_size(value):
    if value not in REF_SIZES:
        raise StudioError(_t("projects.reference_size_match_or_max"))
    return value
BRANCH_COLORS = ["#4f8cff", "#e5a50a", "#2fbf71", "#d65db1", "#ff6b4a", "#00b5c8", "#9b7bff", "#b8b830"]


def strip_branch_keys(settings):
    return {k: v for k, v in settings.items() if k not in BRANCH_SET_KEYS}


def strip_project_branch_keys(settings):
    """0.74: project.json['settings'] keeps only project-wide settings (CLIP, VAE, CRF, live previews)."""
    return {k: v for k, v in settings.items() if k not in BRANCH_SET_KEYS and k not in BRANCH_GEN_KEYS}


def active_loras(settings):
    return [l for l in settings.get("loras") or [] if l.get("enabled", True) and l.get("name")]


# --------------------------------------------------------------------------- LoRA stack per branch / take
# 0.74: each branch holds its full LoRA stack (with enabled flags). A generation uses the branch's stack, or the
# exact full stack passed from the launch panel. Upscale: the branch's settings, unless the generation gives its own.


def clean_loras(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise StudioError(_t("projects.lora_invalid_list"))
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise StudioError(_t("projects.lora_invalid_entry"))
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        try:
            strength = round(float(item.get("strength", 1.0)), 4)
        except (TypeError, ValueError):
            raise StudioError(_t("projects.lora_invalid_strength", name=name))
        out.append({"name": name, "strength": strength})
    return out


def clean_branch_loras(value, keep_empty=True):
    """Full LoRA stack for a branch or a take launch: [{"name", "strength", "enabled"}, ...]."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise StudioError(_t("projects.lora_invalid_list"))
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise StudioError(_t("projects.lora_invalid_entry"))
        name = str(item.get("name") or "").strip()
        if not name and not keep_empty:
            continue
        try:
            strength = round(float(item.get("strength", 1.0)), 4)
        except (TypeError, ValueError):
            raise StudioError(_t("projects.lora_invalid_strength", name=name or "?"))
        out.append({"name": name, "strength": strength, "enabled": bool(item.get("enabled", True))})
    return out


def merge_loras(*lists):
    """Later lists win for a file present in an earlier one (its strength replaces the earlier one, in place)."""
    out = []
    for items in lists:
        for item in items or []:
            same = next((x for x in out if x["name"] == item["name"]), None)
            if same:
                same["strength"] = item["strength"]
            else:
                out.append({"name": item["name"], "strength": item["strength"]})
    return out


def _merge_legacy_loras(project_loras, branch_loras):
    """0.74 migration: combine pre-0.74 project stack (with enabled flags) + legacy branch extra LoRAs."""
    out = clean_branch_loras(project_loras, keep_empty=True)
    for item in clean_loras(branch_loras):
        same = next((x for x in out if x["name"] == item["name"]), None)
        if same:
            same["strength"] = item["strength"]
            same["enabled"] = True
        else:
            out.append({"name": item["name"], "strength": item["strength"], "enabled": True})
    return out


def default_extra_loras(branch):
    """Active LoRAs of a branch (kept for compatibility)."""
    return [{"name": l["name"], "strength": l["strength"]} for l in clean_branch_loras(branch.get("loras"), keep_empty=False) if l.get("enabled")]


# --------------------------------------------------------------------------- default settings
# The Studio's own settings: a template copied into every new project (models, LoRA, sampling, previews)
# with the picture size of its first branch. They are used for nothing else.
def load_defaults(path: Path):
    out = dict(DEFAULT_SETTINGS)
    out["first_branch_size"] = list(DEFAULT_BRANCH_SIZE)
    out["first_branch_ref_size"] = DEFAULT_REF_SIZE
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        size = saved.pop("first_branch_size", None)
        ref_size = saved.pop("first_branch_ref_size", None)
        if ref_size in REF_SIZES:
            out["first_branch_ref_size"] = ref_size
        out.update(strip_branch_keys(migrate_settings(saved)))
        if isinstance(size, list) and len(size) == 2:
            out["first_branch_size"] = [int(size[0]), int(size[1])]
    except (OSError, ValueError, TypeError):
        pass
    return out


def save_defaults(path: Path, data):
    if not isinstance(data, dict):
        raise StudioError(_t("projects.invalid_settings"))
    current = load_defaults(path)
    size = data.get("first_branch_size", current["first_branch_size"])
    try:
        size = [int(size[0]), int(size[1])]
    except (TypeError, ValueError, IndexError) as exc:
        raise StudioError(_t("projects.invalid_first_branch_size")) from exc
    problem = plan_core.check_size(*size)
    if problem:
        raise StudioError(problem)
    ref_size = check_ref_size(data.get("first_branch_ref_size", current["first_branch_ref_size"]))
    incoming = {k: v for k, v in data.items() if k not in ("first_branch_size", "first_branch_ref_size")}
    if "loras" in incoming or "lora_name" in incoming:
        incoming = migrate_settings(incoming)
    settings = strip_branch_keys(incoming)
    out = dict(current)
    out.update(settings)
    out["first_branch_size"] = size
    out["first_branch_ref_size"] = ref_size
    _write_json(path, out)
    return out


def save_config(path: Path, config):
    _write_json(path, config)


# --------------------------------------------------------------------------- helpers
# --------------------------------------------------------------------------- one writer at a time per project (0.53.5)
# Every request that changes a project, and the engine when it writes into one (records of takes, selection), holds
# the project's lock: two changes never cross (each one reads the files then writes them back whole). Two projects
# never wait for each other. GET requests take no lock (the files are replaced in one go: a reader sees the old or
# the new one).
_LOCKS: dict = {}
_LOCKS_GUARD = threading.Lock()


def project_lock(name) -> threading.RLock:
    key = str(name or "").casefold()
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = _LOCKS[key] = threading.RLock()
        return lock


# The saves the page delays (settings, defaults, branch upscale and LoRA) carry the page's id and a number that grows
# with each save: one that arrives after a later one of the same page (threads do not keep the order) is ignored.
_SEQ: dict = {}
_SEQ_GUARD = threading.Lock()


def stale_save(project, resource, page, seq) -> bool:
    """True when the page already saved `resource` of `project` with a later number (this save is then ignored)."""
    try:
        seq = int(seq or 0)
    except (TypeError, ValueError):
        seq = 0
    if not page or seq <= 0:
        return False
    key = (str(project or "").casefold(), resource, str(page)[:64])
    with _SEQ_GUARD:
        if seq <= _SEQ.get(key, 0):
            return True
        _SEQ[key] = seq
        return False


def _write_json(path: Path, data):
    takes.write_json_atomic(path, data, indent=2, trailing_newline=True)


def _read_json(path: Path):
    return json.loads(takes.read_text_cached(path, "utf-8-sig"))


def check_name(name: str) -> str:
    name = str(name or "").strip()
    if not NAME_RE.match(name):
        raise StudioError(_t("projects.invalid_project_name_letters_digits_and"))
    return name


def project_dir(root, name) -> Path:
    path = Path(root) / check_name(name)
    if not (path / "project.json").is_file():
        raise StudioError(_t("projects.project_does_not_exist_in", name=name, root=root))
    return path


def safe_join(base: Path, relative: str) -> Path:
    """A path inside base, refusing anything that would leave it."""
    base = base.resolve()
    target = (base / str(relative).replace("\\", "/").lstrip("/")).resolve()
    if base != target and base not in target.parents:
        raise StudioError(_t("projects.path_refused"))
    return target


def safe_filename(name: str) -> str:
    name = os.path.basename(str(name).replace("\\", "/")).strip()
    name = re.sub(r"[^\w.\- ()]+", "_", name, flags=re.UNICODE).strip(" .")
    if not name:
        raise StudioError(_t("projects.empty_file_name"))
    return name[:120]


# --------------------------------------------------------------------------- projects
def skeleton_plan(name: str, mode: str):
    plan = {"version": plan_core.PLAN_VERSION, "project": name, "mode": mode, "files": {}, "subjects": {},
            "context_frames": 39, "clips": []}
    if mode == "music_video":
        plan["song"] = {"file": "", "duration_seconds": 60}
    clip = {"name": "clip_001", "frames": 209, "continue": False, "summary": "...",
            "description": "The target video is ...\n[Shot 1] ", "soundscape": "", "music": ""}
    if mode == "free":
        clip["dialogue"] = []
    plan["clips"].append(clip)
    return plan


def create_project(root, name: str, mode: str, defaults=None):
    name = check_name(name)
    if mode not in ("free", "music_video"):
        raise StudioError(_t("projects.unknown_mode"))
    path = Path(root) / name
    if path.exists():
        raise StudioError(_t("projects.a_folder_already_exists_in", name=name, root=root))
    for sub in SUBDIRS:
        (path / sub).mkdir(parents=True, exist_ok=True)
    now = time.time()
    defaults = migrate_settings(dict(DEFAULT_SETTINGS, **(defaults or {})))
    first = defaults.pop("first_branch_size", list(DEFAULT_BRANCH_SIZE))
    first_ref = defaults.pop("first_branch_ref_size", DEFAULT_REF_SIZE)
    branch_defaults = {k: json.loads(json.dumps(defaults[k])) for k in BRANCH_GEN_KEYS if k in defaults}
    _write_json(path / "project.json", {"studio_version": STUDIO_VERSION, "format": PROJECT_FORMAT, "created": now,
                                        "settings": strip_project_branch_keys(defaults),
                                        "first_branch_size": first, "first_branch_ref_size": first_ref,
                                        "legacy_ref_image_size": "match", "branches": [],
                                        "essence": {"mode": mode, "video": "none", "context_frames": plan_core.DEFAULT_CONTEXT},
                                        "song": ""})
    create_branch(root, name, master=skeleton_plan(name, mode), branch_defaults=branch_defaults)
    return read_project(root, name)


def list_projects(root):
    from . import plans
    root = Path(root)
    out = []
    if not root.is_dir():
        return out
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not (child / "project.json").is_file():
            continue
        item = {"name": child.name, "mode": None, "clips": 0, "updated": 0}
        try:
            meta = _read_json(child / "project.json")
            if too_old(meta):
                item["error"] = _t("projects.too_old_short", version=meta.get("studio_version") or "?")
                item["too_old"] = True
                out.append(item)
                continue
            first = (meta.get("branches") or [{}])[0].get("id")
            plan = plans.load(child)["masters"].get(first) or {}
            item["mode"] = plan_core.plan_mode(plan) if plan else None
            item["clips"] = len(plan.get("clips") or [])
            files = [child / "project.json", child / plans.FILE]
            item["updated"] = max(f.stat().st_mtime for f in files if f.is_file())
        except (OSError, ValueError, AttributeError):
            item["error"] = "projet illisible"
        out.append(item)
    return out


def project_summary(root, name):
    """What deleting a project removes: {"takes", "exports", "size"} (bytes on the disk)."""
    path = project_dir(root, name)
    size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    count = sum(len(v) for v in takes.list_takes(path).values())
    exports = len([f for f in (path / "exports").glob("*.mp4")]) if (path / "exports").is_dir() else 0
    return {"name": path.name, "takes": count, "exports": exports, "size": size}


def delete_project(root, name, comfy_dir=None):
    """Deletes a project for good: its folder, and what Encore put in ComfyUI's input and output folders for it
    (when Encore knows where ComfyUI is installed). The caller checks that nothing of it is waiting or running."""
    import shutil
    from . import comfy_setup
    path = project_dir(root, name)
    summary = project_summary(root, name)
    shutil.rmtree(path)
    removed = []
    base = comfy_setup.comfy_root(comfy_dir)
    if base:
        # what Encore sent and ComfyUI made (0.50: encore/…; before: the plugin's working copy, h3studio…)
        for folder in [base / "input" / "encore" / path.name, base / "output" / "encore" / path.name,
                       base / "input" / "h3studio" / path.name]:
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
                removed.append(str(folder))
        for pattern, where in ((f"encore_{path.name}_*", base / "input"), (f"h3studio_{path.name}_*", base / "input"),
                               (f"h3studio_{path.name}__*", base / "output" / "h3_clip_plan")):
            if where.is_dir():
                for item in where.glob(pattern):
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
                    removed.append(str(item))
    return dict(summary, deleted=True, comfy_removed=removed)


PROJECT_FORMAT = 8      # 0.64: visible clip lengths (plan v8); a project made before cannot be opened


def too_old(meta) -> bool:
    return int((meta or {}).get("format") or 0) < PROJECT_FORMAT


def read_meta(path: Path):
    """project.json. 0.64: a project made before 0.64 (its plans and takes count the overlap of every clip) is not
    read: it is made again by importing its plan (converted)."""
    meta = _read_json(path / "project.json")
    if too_old(meta):
        raise StudioError(_t("projects.too_old", name=path.name, version=meta.get("studio_version") or "?"), code="too_old")
    meta.setdefault("branches", [])
    legacy = migrate_settings(dict(DEFAULT_SETTINGS, **(meta.get("settings") or {})))
    for branch in meta["branches"]:
        if branch.get("ref_image_size") not in REF_SIZES:
            branch["ref_image_size"] = DEFAULT_REF_SIZE
        branch["song"] = meta.get("song") or ""        # 0.43: the song is the project's, the same in every branch
        # 0.74: migrate diffusion model, full LoRA stack and sampling from project settings onto each branch
        if "unet_name" not in branch:
            for k in BRANCH_GEN_KEYS:
                if k == "loras":
                    branch["loras"] = _merge_legacy_loras(legacy.get("loras") or [], branch.get("loras") or [])
                else:
                    branch[k] = json.loads(json.dumps(legacy.get(k, DEFAULT_SETTINGS[k])))
        else:
            for k in BRANCH_GEN_KEYS:
                if k == "loras":
                    branch["loras"] = clean_branch_loras(branch.get("loras"), keep_empty=True)
                elif k not in branch:
                    branch[k] = json.loads(json.dumps(legacy.get(k, DEFAULT_SETTINGS[k])))
    return meta


# --------------------------------------------------------------------------- the essence of the project (0.43)
# What the video is: music video or free, made from no video, continuing one or editing one, and the context between
# clips. The same for every branch (the plans carry it in their header); it can change while the project has no take.
VIDEO_KINDS = ("none", "continue", "edit")


def _snap_length(clip, continues):
    """0.64: a clip whose link changes gets the nearest visible length of its new kind (17k + 5 / 17k)."""
    if isinstance(clip.get("frames"), int) and not isinstance(clip.get("frames"), bool):
        clip["frames"] = plan_core.snap_visible(clip["frames"], continues)


def plan_essence(plan):
    plan = plan or {}
    video = "continue" if plan.get("start_video") else "edit" if plan.get("edit_video") else "none"
    return {"mode": plan.get("mode") if plan.get("mode") in ("free", "music_video") else "free", "video": video,
            "context_frames": int(plan.get("context_frames", plan_core.DEFAULT_CONTEXT))}


def project_essence(path: Path, meta=None):
    from . import plans
    meta = meta or read_meta(path)
    if meta.get("essence"):
        return dict(meta["essence"])
    masters = plans.load(path)["masters"]
    first = masters.get(meta["branches"][0]["id"]) if meta["branches"] else None
    return plan_essence(first)


def apply_essence(plan, essence):
    """The plan with the project's mode, video and context (same changes as the plan editor makes)."""
    plan = json.loads(json.dumps(plan or {}))
    clips = [c for c in plan.get("clips") or [] if isinstance(c, dict)]
    mode = essence["mode"]
    if plan.get("mode") != mode:
        plan["mode"] = mode
        if mode == "free":
            plan.pop("song", None)
            for c in clips:
                if not isinstance(c.get("dialogue"), list):
                    c["dialogue"] = []
        else:
            plan.pop("audio_feather_ticks", None)
            plan.setdefault("song", {"file": "", "duration_seconds": 60})
    plan["context_frames"] = int(essence["context_frames"])
    current = plan_essence(plan)["video"]
    want = essence["video"] if not (essence["video"] == "edit" and mode != "free") else "none"
    if current != want:
        old = plan.get("start_video") or plan.get("edit_video")
        ref = (old or {}).get("ref")
        refs = dict(plan.get("files") or {})
        if not ref:
            ref, k = "video", 2
            while ref in refs:
                ref, k = f"video_{k}", k + 1
        plan.pop("start_video", None)
        plan.pop("edit_video", None)
        if want == "none":
            refs.pop(ref, None)
            if clips:
                clips[0]["continue"] = False
                _snap_length(clips[0], False)
        elif want == "continue":
            refs[ref] = {"kind": "video", "note": _t("plan.start_video_ref_desc")}
            plan["start_video"] = {"ref": ref, "start": (old or {}).get("start", 0), "end": (old or {}).get("end", 4)}
            if clips:
                clips[0]["continue"] = True
                _snap_length(clips[0], True)
        else:
            refs[ref] = {"kind": "video", "note": _t("plan.edit_video_ref_desc")}
            plan["edit_video"] = {"ref": ref, "start": (old or {}).get("start", 0), "end": (old or {}).get("end", 10)}
            if clips:
                clips[0]["continue"] = False
                _snap_length(clips[0], False)
        plan["files"] = refs
    return plan


def _propagate_essence(path: Path, meta, essence, skip=None):
    from . import plans
    data = plans.load(path)
    for branch_id, master in list(data["masters"].items()):
        if branch_id != skip:
            data["masters"][branch_id] = apply_essence(master, essence)
    plans.save(path, data)
    meta["essence"] = essence
    _write_json(path / "project.json", meta)


def fit_essence(path: Path, plan, branch_id=None, meta=None):
    """A plan saved or imported: while the project has no take, its mode, video and context become the project's
    (every master plan follows); after, the project's are imposed on it."""
    meta = meta or read_meta(path)
    if branches_with_takes(path, meta):
        return apply_essence(plan, project_essence(path, meta))
    essence = plan_essence(plan)
    if essence != project_essence(path, meta):
        _propagate_essence(path, meta, essence, skip=branch_id)
    return plan


def set_essence(root, name, changes):
    """« Réglages du projet »: mode, video (none, continue, edit), context, song, video file. Refused once the
    project has takes."""
    path = project_dir(root, name)
    meta = read_meta(path)
    essence = project_essence(path, meta)
    new = dict(essence)
    if "mode" in changes:
        if changes["mode"] not in ("free", "music_video"):
            raise StudioError(_t("projects.unknown_mode"))
        new["mode"] = changes["mode"]
    if "video" in changes:
        if changes["video"] not in VIDEO_KINDS:
            raise StudioError(_t("projects.unknown_video_kind"))
        new["video"] = changes["video"]
    if new["video"] == "edit" and new["mode"] != "free":
        new["video"] = "none"
    if "context_frames" in changes:
        new["context_frames"] = int(changes["context_frames"])
    song = changes.get("song", meta.get("song") or "")
    if song and not (safe_join(path, song)).is_file():
        raise StudioError(_t("engine.song_not_found", v0=song))
    if branches_with_takes(path, meta) and (new != essence or (song or "") != (meta.get("song") or "")):
        raise StudioError(_t("projects.project_frozen"))
    meta["song"] = song or ""
    if new != essence:
        _propagate_essence(path, meta, new)
        fit_video_segments(path)
    else:
        meta["essence"] = new
        _write_json(path / "project.json", meta)
    if "video_file" in changes:
        set_start_video_file(root, name, changes["video_file"])
    return read_project(root, name)


def read_project(root, name):
    """The project, with the plan of the selected twig (or the master plan of the selected branch)."""
    from . import plans
    path = project_dir(root, name)
    meta = read_meta(path)
    saved = meta.get("settings") or {}
    settings = strip_project_branch_keys(dict(DEFAULT_SETTINGS))
    settings.update(strip_project_branch_keys(migrate_settings(saved)) if saved else {})
    twig = selected_plan(path, meta)
    errors, warnings = plan_core.validate(json.loads(json.dumps(twig["plan"]))) if twig["plan"] else (["no plan"], [])
    return {"name": path.name, "path": str(path), "plan": twig["plan"], "plan_locked": twig["locked"],
            "plan_branch": twig["branch"], "plan_leaf": twig["leaf"], "plan_takes": twig["takes"],
            "settings": settings, "branches": meta["branches"],
            "branches_with_takes": sorted(branches_with_takes(path, meta)),
            "branch_states": branch_states(path, meta),
            "essence": project_essence(path, meta), "song": meta.get("song") or "",
            "project_has_takes": bool(branches_with_takes(path, meta)),
            "segments": {bid: (m or {}).get("start_video") or (m or {}).get("edit_video")
                         for bid, m in plans.load(path)["masters"].items()},
            "masters": {bid: len((m or {}).get("clips") or []) for bid, m in plans.load(path)["masters"].items()},
            # 0.53: the lengths of each branch's master clips (the slice each cell of an edited video shows)
            "lines": {bid: master_line(m) for bid, m in plans.load(path)["masters"].items()},
            "legacy_ref_image_size": meta.get("legacy_ref_image_size") or "match",
            "start_video_file": meta.get("start_video_file") or None,
            "resources": list_resources(root, name), "validation": {"errors": errors, "warnings": warnings},
            # 0.50: latents of takes still in the plugin's .pt format (converted once, latents.start_conversion)
            "old_latents": len(takes.old_latents(path))}


def master_line(master):
    """[{frames, continue, edit?, edit_start?}] of a master plan's clips: what the Takes tab needs to place them on the video."""
    out = []
    for c in (master or {}).get("clips") or []:
        if not isinstance(c, dict):
            continue
        item = {"frames": c.get("frames"), "continue": bool(c.get("continue"))}
        if "edit" in c:
            item["edit"] = c["edit"]
        if "edit_start" in c:
            item["edit_start"] = c["edit_start"]
        out.append(item)
    return out


def selected_plan(path: Path, meta=None):
    """{"plan", "locked", "branch", "leaf", "takes"} of the selection: the twig it holds, or the master plan of
    its branch (or of the first branch) when no take is chosen."""
    from . import plans
    meta = meta or read_meta(path)
    selection = takes.read_selection(path)
    branch = selection.get("branch") or (meta["branches"][0]["id"] if meta["branches"] else None)
    _index, leaf = takes.leaf(selection)
    if branch is None:
        return {"plan": None, "locked": 0, "branch": None, "leaf": None, "takes": {}}
    try:
        twig = plans.plan_of(path, branch, leaf, project_name=path.name)
    except StudioError:
        leaf = None
        twig = plans.plan_of(path, branch, None, project_name=path.name)
    return {"plan": twig["plan"], "locked": twig["locked"], "branch": branch, "leaf": leaf,
            "takes": {str(k): v for k, v in twig["takes"].items()}}


def branches_with_takes(path: Path, meta=None):
    """Branches having takes."""
    return {takes.take_branch(r, None) for records in takes.list_takes(path).values() for r in records} - {None}


def portions_ok(clips, keep):
    """0.49: the clips kept must keep their continuity: a clip that continues the one before (↪) is kept only with
    it. clips: the entries of the twig (their 'continue'); keep: clip indices (1-based). Returns an error text or
    None."""
    keep = set(keep)
    for i in sorted(keep):
        if i > 1 and (clips[i - 1] or {}).get("continue") and (i - 1) not in keep:
            return _t("projects.portion_needs_before", index=i, before=i - 1)
    return None


def branch_states(path: Path, meta=None):
    """{branch id: {"has_takes", "draft_upscale"}}: what the branch settings grey out."""
    meta = meta or read_meta(path)
    with_takes = branches_with_takes(path, meta)
    return {b["id"]: {"has_takes": b["id"] in with_takes, "draft_upscale": bool(b.get("draft_upscale"))} for b in meta["branches"]}


# --------------------------------------------------------------------------- start video
# The video a plan starts from (start_video) is one file for the whole project, chosen in the plan settings;
# every branch uses it, as if each one had it as the file of the plan's start_video reference.
def set_start_video_file(root, name, rel):
    path = project_dir(root, name)
    meta = read_meta(path)
    if (rel or None) != (meta.get("start_video_file") or None) and branches_with_takes(path, meta):
        raise StudioError(_t("projects.branch_frozen", what=_t("takes.the_start_video")))
    if rel:
        file = safe_join(path, rel)
        if not rel.startswith("refs/videos/") or not file.is_file():
            raise StudioError(_t("projects.start_video_file_not_found", file=rel))
        meta["start_video_file"] = rel
    else:
        meta.pop("start_video_file", None)
    _write_json(path / "project.json", meta)
    fit_video_segments(path, meta)
    return {"start_video_file": meta.get("start_video_file")}


plan_video = takes.plan_video


def video_file(path: Path, plan):
    """The project's video file (path in the project) when the plan starts from it or edits it, else None."""
    return (read_meta(path).get("start_video_file") or None) if plan_video(plan) else None


# --------------------------------------------------------------------------- branches
# A branch starts at clip 1 and holds its own set: picture size, LoRA, upscale (the subjects and their files are in
# its plans, the song and the video are the project's).
def find_branch(branches, branch_id):
    for branch in branches:
        if branch["id"] == branch_id:
            return branch
    raise StudioError(_t("projects.unknown_branch", branch_id=branch_id))


def _branch_number(branch_id):
    return int(branch_id[1:]) if isinstance(branch_id, str) and branch_id[1:].isdigit() else 0


def next_branch_number(path: Path, meta):
    """A number never used before in the project (deleted branches included)."""
    used = [int(meta.get("branch_seq") or 0)] + [_branch_number(b["id"]) for b in meta["branches"]]
    return max(used + [0]) + 1


def create_branch(root, name, master=None, source=None, copy=None, label=None, branch_defaults=None):
    """A new branch. Its settings and its master plan are copies of `source` (default: the last branch created);
    master: its master plan instead (a plan file). copy (0.60): {clip index: take id} of a twig of the source branch
    copied into the new branch (duplication with clips: real copies, its master line; see takes.copy_take); its
    master plan is then the plan of that twig (`master`, composed by the caller)."""
    from . import plans
    path = project_dir(root, name)
    meta = read_meta(path)
    branches = meta["branches"]
    number = next_branch_number(path, meta)
    meta["branch_seq"] = number
    last = max(branches, key=lambda b: b.get("created", 0)) if branches else None
    if source:
        last = find_branch(branches, source)
    gen_src = last if last else (branch_defaults or migrate_settings(dict(DEFAULT_SETTINGS, **(meta.get("settings") or {}))))
    branch = {"id": f"b{number}", "name": _t("projects.branch", number=number), "color": BRANCH_COLORS[(number - 1) % len(BRANCH_COLORS)],
              "song": last["song"] if last else "",
              "width": int(last.get("width", DEFAULT_BRANCH_SIZE[0])) if last else int((meta.get("first_branch_size") or DEFAULT_BRANCH_SIZE)[0]),
              "height": int(last.get("height", DEFAULT_BRANCH_SIZE[1])) if last else int((meta.get("first_branch_size") or DEFAULT_BRANCH_SIZE)[1]),
              "ref_image_size": (last.get("ref_image_size") if last else meta.get("first_branch_ref_size")) or DEFAULT_REF_SIZE,
              "unet_name": str(gen_src.get("unet_name") if gen_src.get("unet_name") is not None else DEFAULT_SETTINGS["unet_name"]),
              "weight_dtype": str(gen_src.get("weight_dtype") or DEFAULT_SETTINGS["weight_dtype"]),
              "attention": str(gen_src.get("attention") if gen_src.get("attention") is not None else DEFAULT_SETTINGS["attention"]),
              "sampler_name": str(gen_src.get("sampler_name") or DEFAULT_SETTINGS["sampler_name"]),
              "scheduler": str(gen_src.get("scheduler") or DEFAULT_SETTINGS["scheduler"]),
              "steps": int(gen_src.get("steps") or DEFAULT_SETTINGS["steps"]),
              "shift_video": float(gen_src.get("shift_video") if gen_src.get("shift_video") is not None else DEFAULT_SETTINGS["shift_video"]),
              "shift_audio": float(gen_src.get("shift_audio") if gen_src.get("shift_audio") is not None else DEFAULT_SETTINGS["shift_audio"]),
              "upscale": json.loads(json.dumps(last.get("upscale") or DEFAULT_UPSCALE)) if last else json.loads(json.dumps(DEFAULT_UPSCALE)),
              "loras": clean_branch_loras(gen_src.get("loras"), keep_empty=True),
              "sigma_tail": sigma_tail_of(last) if last else sigma_tail_of({}),
              "geiru": geiru_of(last) if last else False,
              "created": time.time()}
    if label and str(label).strip():
        branch["name"] = str(label).strip()[:60]
    branches.append(branch)
    _write_json(path / "project.json", meta)
    if master is None:
        master = (plans.master(path, last["id"]) if last else None) or skeleton_plan(path.name, "free")
    master = strip_seeds(master)
    master["project"] = path.name
    plans.set_master(path, branch["id"], master)
    copies = {}
    if copy:
        # 0.60: the takes kept become takes of the new branch (its master line), each after the copy before it
        renamed = {}
        for index in sorted(copy):
            new_id = takes.copy_take(path, index, copy[index], branch["id"], renamed)
            renamed[copy[index]] = new_id
            copies[index] = new_id
        plans.copy_suites(path, renamed)
    return {"branch": branch, "branches": branches, "copied_from": last["id"] if last else None, "copies": copies}


def update_branch(root, name, branch_id, changes):
    path = project_dir(root, name)
    meta = read_meta(path)
    branch = find_branch(meta["branches"], branch_id)
    if branch_id in branches_with_takes(path, meta) or branch.get("draft_upscale"):
        frozen = []
        if any(k in changes and int(changes[k]) != int(branch.get(k) or 0) for k in ("width", "height")):
            frozen.append(_t("projects.frozen_size"))
        if frozen:
            raise StudioError(_t("projects.branch_frozen", what=", ".join(frozen)))
    if "name" in changes:
        label = str(changes["name"] or "").strip()
        if not label:
            raise StudioError(_t("projects.empty_branch_name"))
        branch["name"] = label[:60]
    if "ref_image_size" in changes:
        branch["ref_image_size"] = check_ref_size(changes["ref_image_size"])
    if "upscale" in changes:                 # a generation setting: no take becomes invalid
        value = changes["upscale"]
        if not isinstance(value, dict):
            raise StudioError(_t("projects.upscale_invalid_settings"))
        merged = upscale_of(branch)
        merged.update({k: v for k, v in value.items() if k in UPSCALE_KEYS})
        branch["upscale"] = merged
    if "loras" in changes:                  # 0.74: full LoRA stack on the branch (no take becomes invalid)
        branch["loras"] = clean_branch_loras(changes["loras"], keep_empty=True)
    if "unet_name" in changes:
        branch["unet_name"] = str(changes["unet_name"] or "").strip()
    if "weight_dtype" in changes:
        branch["weight_dtype"] = str(changes["weight_dtype"] or "default").strip() or "default"
    if "attention" in changes:
        branch["attention"] = str(changes["attention"] or "")
    if "sampler_name" in changes:
        branch["sampler_name"] = str(changes["sampler_name"] or "").strip()
    if "scheduler" in changes:
        branch["scheduler"] = str(changes["scheduler"] or "").strip()
    if "steps" in changes:
        try:
            steps = int(changes["steps"])
        except (TypeError, ValueError):
            raise StudioError(_t("projects.invalid_settings")) from None
        branch["steps"] = max(1, min(200, steps))
    if "shift_video" in changes:
        try:
            sv = float(changes["shift_video"])
        except (TypeError, ValueError):
            raise StudioError(_t("projects.invalid_settings")) from None
        branch["shift_video"] = sv
    if "shift_audio" in changes:
        try:
            sa = float(changes["shift_audio"])
        except (TypeError, ValueError):
            raise StudioError(_t("projects.invalid_settings")) from None
        branch["shift_audio"] = sa
    if "sigma_tail" in changes:             # 0.54: a generation setting too (each take records what it used)
        from . import sigmas
        merged = sigma_tail_of(branch)
        merged.update(changes["sigma_tail"] if isinstance(changes["sigma_tail"], dict) else {})
        branch["sigma_tail"] = sigmas.clean_tail(merged)
    if "geiru" in changes:                  # 0.56: a generation setting too (each take records its tail)
        branch["geiru"] = bool(changes["geiru"])
    if "width" in changes or "height" in changes:
        width, height = int(changes.get("width", branch.get("width"))), int(changes.get("height", branch.get("height")))
        problem = plan_core.check_size(width, height)
        if problem:
            raise StudioError(problem)
        branch["width"], branch["height"] = width, height
    _write_json(path / "project.json", meta)
    return {"branch": branch, "branches": meta["branches"]}


CONFIG = {}          # 0.53.3: the server's config (ffmpeg's place), set by the server at start


def fit_video_segment(path: Path, plan, meta=None):
    """0.53.3: the segment of the project's video kept inside the video (previews.fit_segment); None when nothing
    changed or the length is unknown (no file, no ffmpeg)."""
    from . import previews
    meta = meta or read_meta(path)
    rel = meta.get("start_video_file")
    if not rel or not plan_video(plan):
        return None
    try:
        file = safe_join(path, rel)
        duration = previews.duration_of(file, CONFIG) if file.is_file() else None
    except (OSError, StudioError):
        return None
    return previews.fit_segment(plan, duration)


def fit_video_segments(path: Path, meta=None):
    """The segments of every master plan without takes kept inside the project's video (a new video chosen, or the
    project now edits or continues a video)."""
    from . import plans
    meta = meta or read_meta(path)
    frozen = branches_with_takes(path, meta)
    for bid, master in plans.load(path)["masters"].items():
        if master and bid not in frozen and fit_video_segment(path, master, meta):
            plans.set_master(path, bid, master)


def save_plan(root, name, plan, branch_id, leaf_id=None):
    """Saves the master plan of a branch (no leaf) or what can change in the plan of a twig (its suite)."""
    from . import plans
    path = project_dir(root, name)
    meta = read_meta(path)
    find_branch(meta["branches"], branch_id)
    if not isinstance(plan, dict) or not isinstance(plan.get("clips"), list):
        raise StudioError(_t("projects.the_plan_must_be_a_json"))
    plan = json.loads(json.dumps(plan))
    plan["project"] = path.name
    plan["version"] = plan_core.PLAN_VERSION
    plan.pop("ref_image_size", None)
    plan = fit_essence(path, plan, branch_id, meta)
    # 0.53.3: a segment that goes past the end of the video is brought back inside it (no takes yet)
    fitted = None if leaf_id or branch_id in branches_with_takes(path, meta) else fit_video_segment(path, plan, meta)
    problems = plans.frozen_problems(path, branch_id, plan, branch_id in branches_with_takes(path))
    if problems:
        raise StudioError(_t("projects.plan_frozen", what=", ".join(problems)))
    if not leaf_id:
        # 0.48: the master plan of a branch with takes keeps its first clips and its subjects
        problems = plans.master_frozen_problems(path, branch_id, plan)
        if problems:
            raise StudioError(_t("projects.master_frozen", what="; ".join(problems)))
    plans.save_twig_plan(path, branch_id, leaf_id, plan)
    errors, warnings = plan_core.validate(json.loads(json.dumps(plan)))
    return {"plan": plan, "validation": {"errors": errors, "warnings": warnings}, "segment_fitted": fitted}


def add_master_clip(root, name, branch_id, index, entry):
    """0.59: « clip suivant » past the end of the master plan: the clip launched becomes the master plan's next clip
    (only when it is exactly the clip after its last one). Returns the master plan saved, or None."""
    from . import plans
    path = project_dir(root, name)
    master = plans.master(path, branch_id)
    if not master or not isinstance(entry, dict) or len(master.get("clips") or []) != int(index) - 1:
        return None
    clip = json.loads(json.dumps(entry))
    clip.pop("seed", None)
    names = {c.get("name") for c in master["clips"]}
    if clip.get("name") in names or not clip.get("name"):
        base = f"clip_{int(index):03d}"
        new, n = base, 2
        while new in names:
            new, n = f"{base}_{n}", n + 1
        clip["name"] = new
    master["clips"].append(clip)
    return save_plan(root, name, master, branch_id)["plan"]


def save_settings(root, name, settings):
    """« Réglages du projet »: shared models (CLIP, VAE), preview quality & live preview (0.74: diffusion model,
    LoRA stack and sampling live on each branch; read_meta migrates existing branches before stripping)."""
    path = project_dir(root, name)
    if not isinstance(settings, dict):
        raise StudioError(_t("projects.invalid_settings"))
    meta = read_meta(path)
    clean = strip_project_branch_keys(dict(DEFAULT_SETTINGS))
    clean.update(strip_project_branch_keys(migrate_settings(settings)))
    meta["settings"] = clean
    _write_json(path / "project.json", meta)
    return {"settings": clean}


def use_twig_plan(root, name, branch_id, leaf, label=None, pending=None):
    """« Nouvelle branche avec ce plan… »: the plan of a twig (its generated clips as they were made, then what
    follows) becomes the master plan of a new branch with the settings of that branch (nothing taken over). A master
    plan is never replaced once its branch has takes (0.48)."""
    from . import plans
    path = project_dir(root, name)
    meta = read_meta(path)
    find_branch(meta["branches"], branch_id)
    if not leaf:
        raise StudioError(_t("projects.duplicate_needs_a_selection"))
    twig = plans.plan_of(path, branch_id, leaf, pending=pending, project_name=path.name)
    out = create_branch(root, name, master=strip_seeds(twig["plan"]), source=branch_id, label=label)
    out["project"] = read_project(root, name)
    return out


def strip_seeds(plan):
    """A seed belongs to a take, never to a plan."""
    plan = json.loads(json.dumps(plan))
    plan.pop("seed", None)
    for clip in plan.get("clips") or []:
        if isinstance(clip, dict):
            clip.pop("seed", None)
    return plan


def read_plan_file(data: bytes, filename: str):
    try:
        plan = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise StudioError(_t("projects.is_not_a_readable_json_file", filename=filename, exc=exc)) from exc
    if not isinstance(plan, dict) or not isinstance(plan.get("clips"), list):
        raise StudioError(_t("projects.does_not_look_like_an_h3", filename=filename))
    return strip_seeds(plan_core.upgrade(plan))      # 0.64: a version 7 plan is converted (visible lengths)


def new_branch(root, name, how="empty", source=None, leaf=None, upto=None, data: bytes = None, filename="plan.json",
               label=None, keep=None, keep_from=None, width=None, height=None, draft_upscale=None):
    """« + nouvelle branche »: how = "empty" (settings and master plan of the last branch), "file" (data: a plan
    file as master plan), "copy" (settings and master plan of `source`, no clip), "clips" (the clips 1..upto of
    the twig of `source` ending with `leaf` are copied into the new branch, 0.60; master plan: the plan of that twig),
    "upscale" (0.73: new branch at a higher resolution carrying the chosen clips as pending drafts to regenerate via
    pass-2 latent upscale only, with locked upscale settings).
    keep (0.49): the clip indices copied instead of 1..upto, portions that each start a scene (the others are left
    free). keep_from (0.62.5, "file"): the branch whose master plan's media the file keeps (keep_media)."""
    from . import plans, workflows
    path = project_dir(root, name)
    if how == "file":
        plan, kept = read_plan_file(data or b"", filename), None
        if keep_from:
            plan, kept = keep_media(plan, plans.master(path, keep_from))
        out = create_branch(root, name, master=fit_essence(path, plan), label=label)
        out["kept"] = kept
        return out
    if how == "copy":
        return create_branch(root, name, source=source, label=label)
    if how in ("clips", "upscale"):
        meta = read_meta(path)
        src_branch = find_branch(meta["branches"], source)
        if not leaf:
            raise StudioError(_t("projects.duplicate_needs_a_selection"))
        twig = plans.plan_of(path, source, leaf, project_name=path.name)
        n = len(twig["chain"])
        if keep is not None:
            try:
                keep = sorted({int(i) for i in keep})
            except (TypeError, ValueError):
                raise StudioError(_t("projects.duplicate_keep_invalid", n=n)) from None
            if not keep or keep[0] < 1 or keep[-1] > n:
                raise StudioError(_t("projects.duplicate_keep_invalid", n=n))
        else:
            upto = int(upto or n)
            if not 1 <= upto <= n:
                raise StudioError(_t("projects.duplicate_upto_invalid", n=n))
            keep = [i for i in range(1, upto + 1) if twig["chain"][i - 1]]     # 0.53.9: gaps left free
        master = twig["plan"]
        master["clips"] = [dict(c) for c in master["clips"]]
        problem = portions_ok(master["clips"], keep)
        if problem:
            raise StudioError(problem)
        without = [i for i in keep if not twig["chain"][i - 1]]
        if without:            # 0.53.6: a clip before a new scene made first, without a take yet
            raise StudioError(_t("plans.clip_before_missing", index=without[0]))
        if how == "clips":
            return create_branch(root, name, master=master, source=source, copy={i: twig["chain"][i - 1] for i in keep}, label=label)
        # 0.73: how == "upscale" — validate target size, locked upscale settings, and draft latents
        src_w, src_h = int(src_branch.get("width") or DEFAULT_BRANCH_SIZE[0]), int(src_branch.get("height") or DEFAULT_BRANCH_SIZE[1])
        try:
            tgt_w, tgt_h = int(width), int(height)
        except (TypeError, ValueError):
            raise StudioError(_t("projects.draft_upscale_invalid_size")) from None
        size_err = plan_core.check_size(tgt_w, tgt_h)
        if size_err:
            raise StudioError(size_err)
        cfg = clean_draft_upscale(draft_upscale)
        plan_info = workflows.draft_upscale_plan(cfg, src_w, src_h, tgt_w, tgt_h)
        known = plans.records_by_id(path)
        entries = []
        for i in keep:
            tid = twig["chain"][i - 1]
            if not takes.latent_ok(path, i, tid):
                raise StudioError(_t("projects.draft_upscale_no_latent", index=i, take=tid))
            rec = (known.get(tid) or (i, {}))[1]
            entries.append((i, tid, rec))
        out = create_branch(root, name, master=master, source=source, label=label)
        bid = out["branch"]["id"]
        draft_takes = {}
        for i, tid, rec in entries:
            src_lat, _meta, src_mp4 = takes.take_files(path, i, tid)
            dst_lat, dst_mp4 = draft_upscale_files(path, bid, i)
            _link_or_copy(src_lat, dst_lat)
            has_prev = False
            if src_mp4.is_file():
                _link_or_copy(src_mp4, dst_mp4)
                has_prev = True
            st = rec.get("studio") or {}
            draft_takes[str(i)] = {
                "take": tid,
                "seed": rec.get("seed"),
                "width": int(rec.get("width") or src_w),
                "height": int(rec.get("height") or src_h),
                "frames": int(rec.get("frames") or 0),
                "context": int(st.get("context") or 0),
                "tail": int(st.get("tail") or 0),
                "has_preview": has_prev,
            }
        meta2 = read_meta(path)
        br = find_branch(meta2["branches"], bid)
        br["width"], br["height"] = tgt_w, tgt_h
        # New branch defaults regular 2-pass upscale off (future clips generate directly at target size unless enabled)
        br["upscale"] = clean_upscale(dict(br.get("upscale") or {}, enabled=False))
        br["draft_upscale"] = {
            "source_branch": source,
            "source_branch_name": src_branch.get("name") or source,
            "source_size": [src_w, src_h],
            "upscaler": cfg["upscaler"],
            "model": cfg["model"],
            "sharpness": cfg["sharpness"],
            "pass2_sigmas": cfg["pass2_sigmas"],
            "pass2_loras": cfg["pass2_loras"],
            "pass2_sampler": cfg["pass2_sampler"],
            "lock_audio": cfg["lock_audio"],
            "summary": plan_info["summary"],
            "takes": draft_takes,
        }
        _write_json(path / "project.json", meta2)
        out["branch"] = br
        out["branches"] = meta2["branches"]
        return out
    return create_branch(root, name, label=label)


def keep_media(plan, old):
    """0.62.5: an imported plan keeps the media of the plan it replaces (``old``: a master plan, or None): a subject of
    the same name takes the old one's pictures and voice (when it had some) with their files; any other file of the same
    label and kind takes the old one's (its real file). The rest (descriptions, clips…) is the new plan's.
    Returns (plan, {"subjects": n, "files": n})."""
    kept = {"subjects": 0, "files": 0}
    if not isinstance(old, dict) or not isinstance(plan, dict):
        return plan, kept
    plan = json.loads(json.dumps(plan))
    old_files = old.get("files") if isinstance(old.get("files"), dict) else {}
    old_subjects = old.get("subjects") if isinstance(old.get("subjects"), dict) else {}
    files = plan.get("files") if isinstance(plan.get("files"), dict) else {}
    used = set()
    for subject_name, subject in (plan.get("subjects") or {}).items():
        before = old_subjects.get(subject_name)
        if not isinstance(subject, dict) or not isinstance(before, dict):
            continue
        took = False
        if before.get("pictures"):
            subject["pictures"] = json.loads(json.dumps(before["pictures"]))
            used.update(p.get("file") for p in subject["pictures"] if isinstance(p, dict))
            took = True
        if before.get("voice"):
            subject["voice"] = before["voice"]
            used.add(before["voice"])
            took = True
        kept["subjects"] += took
    for label in used:
        if label in old_files:
            files[label] = json.loads(json.dumps(old_files[label]))
    for label, entry in list(files.items()):
        before = old_files.get(label)
        if label not in used and isinstance(entry, dict) and isinstance(before, dict) and before.get("file") \
                and before.get("kind") == entry.get("kind"):
            files[label] = json.loads(json.dumps(before))
            kept["files"] += 1
    if files:
        plan["files"] = files
    return plan, kept


def import_plan(root, name, data: bytes, filename: str = "plan.json", branch_id=None, keep=True):
    """A plan file becomes the master plan of a branch without takes (a branch with takes refuses it: a new branch is
    made from the file instead, see new_branch). keep (0.62.5): the old master plan's media stay (keep_media)."""
    path = project_dir(root, name)
    plan = read_plan_file(data, filename)
    meta = read_meta(path)
    if not branch_id:          # the selected branch, else the first one
        branch_id = takes.read_selection(path).get("branch") or (meta["branches"][0]["id"] if meta["branches"] else None)
    branch = next((b for b in meta["branches"] if b["id"] == branch_id), None)
    if not branch:
        raise StudioError(_t("server.plan_branch_missing"))
    if branch_id in branches_with_takes(path):
        raise StudioError(_t("projects.import_branch_has_takes", branch=branch["name"]))
    kept = None
    if keep:
        from . import plans
        plan, kept = keep_media(plan, plans.master(path, branch_id))
    result = save_plan(root, name, plan, branch_id)
    takes.write_selection(path, {"branch": branch_id})
    result.update(imported_from=filename, branch=branch_id, kept=kept)
    return result


# --------------------------------------------------------------------------- deleting a branch
def _branch_exports(path: Path, branch_id):
    out = []
    for meta in (path / "exports").glob("*.json"):
        if meta.name.endswith(".infos.json"):
            continue
        try:
            if json.loads(meta.read_text(encoding="utf-8")).get("branch") == branch_id:
                out.append(meta)
        except (OSError, ValueError):
            continue
    return out


def delete_branch(root, name, branch_id, confirm=False):
    """Deletes a branch into the trash (trash.delete_branch); the project as it is now comes with the answer."""
    from . import trash
    out = trash.delete_branch(root, name, branch_id, confirm)
    if out.get("deleted"):
        out["project"] = read_project(root, name)
    return out


# --------------------------------------------------------------------------- resources
JPEG_ALIASES = (".jfif", ".jfi", ".jpe", ".pjpeg", ".pjp")


def image_format(data: bytes) -> str:
    """Real format read from the first bytes ('' if not a supported image)."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:2] == b"BM":
        return "bmp"
    return ""


def normalize_image(filename: str, data: bytes) -> str:
    """Check the content and save JPEG variants (.jfif, .jpe…) as .jpg (bytes unchanged)."""
    stem, ext = os.path.splitext(filename)
    ext = ext.lower()
    real = image_format(data)
    if not real:
        raise StudioError(_t("projects.is_not_a_png_jpeg_webp", filename=filename))
    expected = {"jpeg": (".jpg", ".jpeg") + JPEG_ALIASES, "png": (".png",), "webp": (".webp",), "bmp": (".bmp",)}[real]
    if ext not in expected:
        raise StudioError(_t("projects.is_actually_a_picture_rename_it", filename=filename, v1=real.upper(), v2=expected[0]))
    if ext in JPEG_ALIASES:
        return stem + ".jpg"
    return filename


def add_resource_stream(root, name, kind: str, filename: str, stream, length: int, chunk: int = 1024 * 1024):
    """Copy an image, a voice, a song or a video into the project. Same content = same file (no duplicate).
    The file is written to the disk as it arrives, never held whole in memory; a transfer cut short leaves
    nothing behind."""
    path = project_dir(root, name)
    if kind not in RESOURCE_KINDS:
        raise StudioError(_t("projects.unknown_resource_type"))
    filename = safe_filename(filename)
    folder = path / "refs" / kind
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f".upload_{uuid.uuid4().hex}.part"
    sha = hashlib.sha256()
    head = b""
    try:
        with open(part, "wb") as handle:
            remaining = int(length)
            while remaining > 0:
                data = stream.read(min(chunk, remaining))
                if not data:
                    raise StudioError(_t("projects.upload_interrupted"))
                if len(head) < 16:
                    head += data[:16]
                handle.write(data)
                sha.update(data)
                remaining -= len(data)
        if kind == "images":
            filename = normalize_image(filename, head)
        if not filename.lower().endswith(RESOURCE_KINDS[kind]):
            raise StudioError(_t("projects.format_not_accepted_for", filename=filename, kind=kind, v2=', '.join(RESOURCE_KINDS[kind])))
        digest = sha.hexdigest()
        for other in folder.iterdir():           # the same content already imported: keep that file
            if other.is_file() and other.suffix != ".part" and other.stat().st_size == length and takes.file_sha(other) == digest:
                return {"path": other.relative_to(path).as_posix(), "reused": True}
        target = folder / filename
        stem, ext = os.path.splitext(filename)
        number = 2
        while target.exists():
            target = folder / f"{stem}_{number}{ext}"
            number += 1
        os.replace(part, target)
        return {"path": target.relative_to(path).as_posix(), "reused": False}
    finally:
        if part.exists():
            part.unlink()


def list_resources(root, name):
    path = project_dir(root, name)
    out = {}
    for kind, extensions in RESOURCE_KINDS.items():
        folder = path / "refs" / kind
        items = []
        if folder.is_dir():
            for file in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
                if file.is_file() and file.name.lower().endswith(extensions):
                    items.append({"path": file.relative_to(path).as_posix(), "name": file.name, "size": file.stat().st_size,
                                  "sha": takes.file_sha(file)})
        out[kind] = items
    return out


def insert_branch_clips(root, name, branch_id, at: int, new_clips):
    """0.69 (in-place insertion before/between generated clips): inserts `new_clips` at 0-based index `at` in
    `branch_id`'s master plan and shifts all existing takes of `branch_id` at clip index >= at + 1 forward by
    len(new_clips) on disk (moving take files, updating clip number, raw_start, anchored edit_start, suites, and
    selection.json). Refuses if a take at clip `at + 1` is a generated continuation (parent != None)."""
    import shutil
    from . import plans
    path = project_dir(root, name)
    meta = read_meta(path)
    find_branch(meta["branches"], branch_id)
    default_branch = meta["branches"][0]["id"] if meta["branches"] else None
    master = plans.master(path, branch_id)
    if not isinstance(master, dict) or not isinstance(master.get("clips"), list):
        raise StudioError(_t("projects.the_plan_must_be_a_json"))
    if not isinstance(new_clips, list) or not new_clips or not all(isinstance(c, dict) for c in new_clips):
        raise StudioError(_t("projects.insert_no_clips"))
    at = int(at)
    old_clips = list(master["clips"])
    if at < 0 or at > len(old_clips):
        raise StudioError(_t("projects.insert_bad_position"))
    delta = len(new_clips)
    if len(old_clips) + delta > plan_core.MAX_CLIPS:
        raise StudioError(_t("projects.insert_too_many_clips", max=plan_core.MAX_CLIPS))

    shift_from = at + 1  # 1-based first clip index to shift forward
    all_takes = takes.list_takes(path)
    to_move = []
    for idx, recs in all_takes.items():
        if idx < shift_from:
            continue
        for rec in recs:
            if takes.take_branch(rec, default_branch) == branch_id:
                if idx == shift_from and rec.get("parent"):
                    raise StudioError(_t("projects.insert_inside_chain", clip=shift_from))
                to_move.append((idx, rec["id"]))

    # Anchor the clip right after the insertion point so its source video slice never shifts
    anchored_start = None
    if at < len(old_clips) and master.get("edit_video"):
        try:
            old_norm = plan_core.normalize(json.loads(json.dumps(master)))
            old_slices = plan_core.edit_slices(old_norm)
            if old_slices[at] is not None:
                anchored_start = round(old_slices[at]["vis_start"] / plan_core.FPS, 6)
                if "edit_start" not in old_clips[at]:
                    old_clips[at] = dict(old_clips[at], edit_start=anchored_start)
        except (plan_core.PlanError, KeyError, ValueError, TypeError):
            pass

    # Ensure unique clip names across existing + inserted clips
    used_names = {c.get("name") for c in old_clips if isinstance(c, dict) and c.get("name")}
    clean_new = []
    for k, raw_c in enumerate(new_clips):
        c = json.loads(json.dumps(raw_c))
        c.pop("defs", None)
        nm = c.get("name")
        if not nm or nm in used_names:
            idx_hint = at + k + 1
            while f"edit_{idx_hint:02d}" in used_names:
                idx_hint += 1
            nm = f"edit_{idx_hint:02d}"
            c["name"] = nm
        used_names.add(nm)
        clean_new.append(c)

    updated = json.loads(json.dumps(master))
    updated["clips"] = old_clips[:at] + clean_new + old_clips[at:]
    errors, _warnings = plan_core.validate(json.loads(json.dumps(updated)))
    if errors:
        raise StudioError("; ".join(errors[:3]))
    norm = plan_core.normalize(json.loads(json.dumps(updated)))
    rows = plan_core.timeline(norm)
    inserted_frames = sum(rows[at + k]["end"] - rows[at + k]["visible"] for k in range(delta))

    # Move takes in DESCENDING clip order so target directories never collide
    moved_tids = set()
    for old_idx, tid in sorted(to_move, key=lambda item: (-item[0], item[1])):
        new_idx = old_idx + delta
        src_dir = path / "takes" / f"clip_{old_idx:03d}"
        dst_dir = path / "takes" / f"clip_{new_idx:03d}"
        dst_dir.mkdir(parents=True, exist_ok=True)
        for item in list(src_dir.iterdir()):
            if item.name == f"{tid}.json" or item.name.startswith(f"{tid}."):
                shutil.move(str(item), str(dst_dir / item.name))
        meta_path = dst_dir / f"{tid}.json"
        if meta_path.is_file():
            rec = json.loads(meta_path.read_text(encoding="utf-8"))
            rec["clip"] = new_idx
            st = rec.setdefault("studio", {})
            if new_idx <= len(rows):
                st["raw_start"] = int(rows[new_idx - 1]["raw_start"])
            elif st.get("raw_start") is not None:
                st["raw_start"] = int(st["raw_start"]) + int(inserted_frames)
            if old_idx == shift_from:
                st.pop("predecessor", None)
                if anchored_start is not None:
                    pclip = ((st.get("portion") or {}).get("clip"))
                    if isinstance(pclip, dict) and "edit_start" not in pclip:
                        pclip["edit_start"] = anchored_start
            takes.write_json_atomic(meta_path, rec, indent=1)
        moved_tids.add(tid)

    # Shift suites and save updated master plan in plans.json
    pdata = plans.load(path)
    pdata["masters"][branch_id] = dict(updated, clips=plans.bare_clips(updated["clips"]))
    suites = pdata.setdefault("suites", {})
    for tid in moved_tids:
        if tid in suites and isinstance(suites[tid], dict):
            suites[tid]["after"] = int(suites[tid].get("after", 0)) + delta
    plans.save(path, pdata)

    # Shift selection.json if it belongs to this branch
    sel = takes.read_selection(path)
    sel_branch = sel.get("branch") or default_branch
    if sel and sel_branch == branch_id:
        new_sel = {"branch": sel["branch"]} if sel.get("branch") else {}
        for k, v in sel.items():
            if k == "branch" or not v:
                continue
            ik = int(k)
            new_sel[ik + delta if ik >= shift_from else ik] = v
        takes.write_selection(path, new_sel)

    return {"branch": branch_id, "at": at, "inserted": delta, "shifted": len(moved_tids),
            "plan": updated, "project": read_project(root, name)}


def remove_branch_clips(root, name, branch_id, at: int, count: int):
    """0.69.1 (in-place deletion before/between generated clips): removes `count` unlaunched clips starting at
    0-based index `at` in `branch_id`'s master plan and shifts all following takes of `branch_id` (clip >= at + count + 1)
    DOWN by `count` on disk (moving take files, updating clip number, raw_start, anchored edit_start, suites, and
    selection.json). Refuses if any clip being removed already has a take in `branch_id`."""
    import shutil
    from . import plans
    path = project_dir(root, name)
    meta = read_meta(path)
    find_branch(meta["branches"], branch_id)
    default_branch = meta["branches"][0]["id"] if meta["branches"] else None
    master = plans.master(path, branch_id)
    if not isinstance(master, dict) or not isinstance(master.get("clips"), list):
        raise StudioError(_t("projects.the_plan_must_be_a_json"))
    at, count = int(at), int(count)
    old_clips = list(master["clips"])
    if count < 1 or at < 0 or at + count > len(old_clips):
        raise StudioError(_t("projects.insert_bad_position"))
    if len(old_clips) - count < 1:
        raise StudioError(_t("projects.remove_last_clip"))

    rm_first, rm_last = at + 1, at + count  # 1-based inclusive range being removed
    shift_from = rm_last + 1                # 1-based first clip index to shift down
    all_takes = takes.list_takes(path)
    to_move = []
    for idx, recs in all_takes.items():
        for rec in recs:
            if takes.take_branch(rec, default_branch) != branch_id:
                continue
            if rm_first <= idx <= rm_last:
                raise StudioError(_t("projects.remove_has_takes", clip=idx))
            if idx >= shift_from:
                if idx == shift_from and rec.get("parent"):
                    raise StudioError(_t("projects.insert_inside_chain", clip=shift_from))
                to_move.append((idx, rec["id"]))

    # Anchor the clip right after the removed span so its source video slice never shifts
    anchored_start = None
    if at + count < len(old_clips) and master.get("edit_video"):
        try:
            old_norm = plan_core.normalize(json.loads(json.dumps(master)))
            old_slices = plan_core.edit_slices(old_norm)
            if old_slices[at + count] is not None:
                anchored_start = round(old_slices[at + count]["vis_start"] / plan_core.FPS, 6)
                if "edit_start" not in old_clips[at + count]:
                    old_clips[at + count] = dict(old_clips[at + count], edit_start=anchored_start)
        except (plan_core.PlanError, KeyError, ValueError, TypeError):
            pass

    updated = json.loads(json.dumps(master))
    updated["clips"] = old_clips[:at] + old_clips[at + count:]
    # If the new clip 1 had continue=True (without start_video), normalize it to False
    if updated["clips"] and updated["clips"][0].get("continue") and not updated.get("start_video"):
        updated["clips"][0]["continue"] = False
        updated["clips"][0]["frames"] = plan_core.snap_visible(int(updated["clips"][0]["frames"]), False)
    errors, _warnings = plan_core.validate(json.loads(json.dumps(updated)))
    if errors:
        raise StudioError("; ".join(errors[:3]))
    norm = plan_core.normalize(json.loads(json.dumps(updated)))
    rows = plan_core.timeline(norm)

    # Move takes in ASCENDING clip order so target directories never collide
    moved_tids = set()
    for old_idx, tid in sorted(to_move, key=lambda item: (item[0], item[1])):
        new_idx = old_idx - count
        src_dir = path / "takes" / f"clip_{old_idx:03d}"
        dst_dir = path / "takes" / f"clip_{new_idx:03d}"
        dst_dir.mkdir(parents=True, exist_ok=True)
        for item in list(src_dir.iterdir()):
            if item.name == f"{tid}.json" or item.name.startswith(f"{tid}."):
                shutil.move(str(item), str(dst_dir / item.name))
        meta_path = dst_dir / f"{tid}.json"
        if meta_path.is_file():
            rec = json.loads(meta_path.read_text(encoding="utf-8"))
            rec["clip"] = new_idx
            st = rec.setdefault("studio", {})
            if new_idx <= len(rows):
                st["raw_start"] = int(rows[new_idx - 1]["raw_start"])
            if old_idx == shift_from:
                st.pop("predecessor", None)
                if anchored_start is not None:
                    pclip = ((st.get("portion") or {}).get("clip"))
                    if isinstance(pclip, dict) and "edit_start" not in pclip:
                        pclip["edit_start"] = anchored_start
            takes.write_json_atomic(meta_path, rec, indent=1)
        moved_tids.add(tid)

    # Shift suites and save updated master plan in plans.json
    pdata = plans.load(path)
    pdata["masters"][branch_id] = dict(updated, clips=plans.bare_clips(updated["clips"]))
    suites = pdata.setdefault("suites", {})
    for tid in moved_tids:
        if tid in suites and isinstance(suites[tid], dict):
            suites[tid]["after"] = max(1, int(suites[tid].get("after", 1)) - count)
    plans.save(path, pdata)

    # Shift selection.json if it belongs to this branch
    sel = takes.read_selection(path)
    sel_branch = sel.get("branch") or default_branch
    if sel and sel_branch == branch_id:
        new_sel = {"branch": sel["branch"]} if sel.get("branch") else {}
        for k, v in sel.items():
            if k == "branch" or not v:
                continue
            ik = int(k)
            if rm_first <= ik <= rm_last:
                continue
            new_sel[ik - count if ik >= shift_from else ik] = v
        takes.write_selection(path, new_sel)

    return {"branch": branch_id, "at": at, "removed": count, "shifted": len(moved_tids),
            "plan": updated, "project": read_project(root, name)}
