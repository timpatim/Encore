"""Encore - agrandissement des vidéos avec RelayVSR (0.55), dans ComfyUI (nœuds natifs depuis ComfyUI #17511).

RelayVSR agrandit une vidéo en une passe : un modèle Wan2.2 5B en un pas écrit des latents de référence toutes les
15 images, un petit décodeur « Flash » remplit les autres à partir d'eux et du clip d'origine. Le facteur (×2 ou ×4)
vient de la paire de fichiers (modèle et VAE), pas d'un réglage ; le son et la cadence passent tels quels.

Encore agrandit des prises entières (leur vidéo, celle des vignettes et de l'assemblage), une par génération
ComfyUI ; le résultat est gardé dans le projet (upscaled/<prise>_x<f>.mp4) et sert :
- à la prise elle-même (« clip isolé » : badge, lecture, téléchargement sur sa carte) ;
- de cache pour agrandir une vidéo assemblée : ses prises agrandies, puis le même assemblage (mêmes coupes, même son)
  à la taille ×f.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .i18n import t as _t
from .projects import StudioError

SCALES = (2, 4)
DEFAULT_SCALE = 2
MODELS = {
    2: ("relayvsr_x2_lightx2v_int8_convrot.safetensors", "relayvsr_flash_vae_x2_fp32.safetensors"),
    4: ("relayvsr_x4_int8_convrot.safetensors", "relayvsr_flash_vae_x4_fp32.safetensors"),
}
NODES = ("UNETLoader", "VAELoader", "RelayVSRConditioning", "KSampler", "VSRDecode", "VHS_LoadVideo", "VHS_VideoCombine")
DIR = "upscaled"
OUT_NODE = "8"


def _choices(info, node, field):
    spec = (((info or {}).get(node) or {}).get("input") or {}).get("required", {}).get(field)
    if isinstance(spec, list) and spec and isinstance(spec[0], list):
        return spec[0]
    if isinstance(spec, list) and len(spec) > 1 and isinstance(spec[1], dict):     # the newer COMBO form
        return spec[1].get("options") or []
    return []


def availability(info):
    """{scale: {"ok": bool, "missing": [what is missing]}} from ComfyUI's /object_info."""
    nodes = [n for n in NODES if n not in (info or {})]
    unets, vaes = _choices(info, "UNETLoader", "unet_name"), _choices(info, "VAELoader", "vae_name")
    out = {}
    for scale, (unet, vae) in MODELS.items():
        missing = list(nodes) + [f for f, have in ((unet, unet in unets), (vae, vae in vaes)) if not have]
        out[scale] = {"ok": not missing, "missing": missing}
    return out


def clean_scale(value):
    try:
        scale = int(value)
    except (TypeError, ValueError):
        scale = DEFAULT_SCALE
    if scale not in SCALES:
        raise StudioError(_t("vsr.bad_scale", scale=value))
    return scale


def file_of(project: Path, take_id, scale) -> Path:
    """The take's video made ×scale (it may not exist)."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]*", str(take_id or "")):
        raise StudioError(_t("trash.take_missing", take_id=take_id))
    return project / DIR / f"{take_id}_x{int(scale)}.mp4"


def listing(project: Path):
    """{take id: [scales]} of the takes made larger."""
    out = {}
    folder = project / DIR
    for file in sorted(folder.glob("*_x*.mp4")) if folder.is_dir() else []:
        stem, _, scale = file.stem.rpartition("_x")
        if scale.isdigit() and int(scale) in SCALES:
            out.setdefault(stem, []).append(int(scale))
    return out


def workflow(video, scale, crf, prefix, seed=0):
    """The ComfyUI workflow: a take's video (in ComfyUI's input folder) ×scale, with its sound, at 24 fps."""
    unet, vae = MODELS[scale]
    return {
        "1": {"class_type": "VHS_LoadVideo", "inputs": {"video": video, "force_rate": 24, "custom_width": 0, "custom_height": 0,
                                                        "frame_load_cap": 0, "skip_first_frames": 0, "select_every_nth": 1}},
        "2": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "3": {"class_type": "RelayVSRConditioning", "inputs": {"model": ["2", 0], "images": ["1", 0]}},
        "4": {"class_type": "KSampler", "inputs": {"model": ["2", 0], "positive": ["3", 0], "negative": ["3", 0],
                                                   "latent_image": ["3", 1], "seed": int(seed), "steps": 1, "cfg": 1.0,
                                                   "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "6": {"class_type": "VSRDecode", "inputs": {"vae": ["5", 0], "samples": ["4", 0], "images": ["1", 0], "detail": 1}},
        OUT_NODE: {"class_type": "VHS_VideoCombine", "inputs": {
            "images": ["6", 0], "audio": ["1", 2], "frame_rate": 24, "loop_count": 0, "filename_prefix": prefix,
            "format": "video/h264-mp4", "pix_fmt": "yuv420p", "crf": int(crf), "save_metadata": False,
            "trim_to_audio": False, "pingpong": False, "save_output": True}},
    }


def assembly_of(project: Path, file):
    """What an assembled video was made of, to make it again ×f: its job as Encore keeps it (0.55) or, for an
    older video, as its information file tells it. file: "exports/<name>.mp4"."""
    rel = str(file or "").replace("\\", "/")
    stem = rel[len("exports/"):-len(".mp4")] if rel.startswith("exports/") and rel.endswith(".mp4") else ""
    if not stem or "/" in stem or stem.startswith(".") or not (project / "exports" / f"{stem}.mp4").is_file():
        raise StudioError(_t("trash.video_missing"))
    try:
        sheet = json.loads((project / "exports" / f"{stem}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sheet = {}
    if sheet.get("vsr"):
        raise StudioError(_t("vsr.already_upscaled"))
    job = sheet.get("assembly")
    if not job:
        try:
            infos = json.loads((project / "exports" / f"{stem}.infos.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StudioError(_t("vsr.old_video")) from exc
        plan = infos.get("plan") or {}
        video, branch = infos.get("video") or {}, infos.get("branch") or {}
        sv, ev = infos.get("start_video") or {}, infos.get("edit_video") or {}
        job = {"spec": {"raw": plan, "mode": plan.get("mode") or "free", "settings": {"crf": video.get("crf")},
                        "song": branch.get("song"),
                        "start_video": {"name": sv.get("ref"), "video": sv.get("file")} if sv.get("file") else None,
                        "edit_video": {"name": ev.get("ref"), "video": ev.get("file")} if ev.get("file") else None},
               "clips": video.get("clips"), "first": video.get("first_clip") or 1,
               "takes": {str(c["index"]): (c.get("take") or {}).get("id") for c in infos.get("clips") or []},
               "size": video.get("size"), "crf": video.get("crf"), "plan_snapshot": plan,
               "branch": branch.get("id"), "branch_name": branch.get("name"), "song_file": branch.get("song"),
               "ref_image_size": branch.get("ref_image_size")}
    job = json.loads(json.dumps(job))
    if not job.get("size") or not all(job.get("size")) or not job.get("clips"):
        raise StudioError(_t("vsr.old_video"))
    first = int(job.get("first") or 1)
    missing = [i for i in range(first, int(job["clips"]) + 1) if not (job.get("takes") or {}).get(str(i))]
    if missing:
        raise StudioError(_t("vsr.old_video"))
    return stem, job


def keep_of(job):
    """What an assembly job keeps in its video's sheet, to be made again ×f later."""
    return {k: job.get(k) for k in ("spec", "clips", "first", "takes", "size", "crf", "plan_snapshot", "branch",
                                    "branch_name", "song_file", "ref_image_size", "frames")}
