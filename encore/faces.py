"""Encore - affinage des visages lointains (0.61), avec les nœuds de ComfyUI-H3-FaceRefine.

H3 rend mal un visage qui occupe une petite part de l'image (c'est la taille de la tête dans le cadre qui compte, pas
la résolution). Pour chaque visage choisi d'un clic, une passe :
- H3FaceTrackCrop (FaceRefine) le trouve (le plus proche du clic, sur l'image cliquée), le suit dans toute la prise
  (son empreinte d'identité, prise sur ce visage-là, le garde même après une coupe) et le recadre sur une toile de
  512 × 512 où il est grand ;
- H3 le régénère à faible denoise (img2img) : le recadrage écrit dans la partie vidéo du latent et le son de la prise
  dans sa partie audio, gardé tel quel (H3V2VGranularFractionalDenoise de MultiRef, force audio 0), avec le prompt et
  les images de la prise, en 4 pas ;
- H3FaceStitch (FaceRefine) recolle la zone du visage dans la prise.
Les passes s'enchaînent dans une seule génération (la 2e part de la vidéo recollée par la 1re).

0.61.1 : recollage ciblé. ComfyUI rend aussi le masque exact du collage (le même H3FaceStitch, du blanc collé sur du
noir, sans ajustement de couleur) ; Encore recompose lui-même la vidéo avec ffmpeg, en YUV : les pixels de la prise
partout, la zone des visages prise dans la version de ComfyUI. Hors des visages, l'image n'est donc pas repassée par le
RGB de ComfyUI (pas d'écart de couleur au raccord avec le clip suivant), à un seul réencodage de haute qualité près.

0.62 : force progressive, image par image, selon la taille du visage. Un visage proche est déjà bien rendu : le refaire
le fait dériver (un saut au raccord avec le clip suivant) et le recadrage, plus grand que la toile, y perd du détail.
Une génération d'analyse d'abord (sans H3 : le suivi de chaque visage, la fenêtre de recadrage collée en blanc sur du
noir) donne à Encore la taille de la fenêtre sur chaque image, donc son agrandissement sur la toile (512 / côté) :
- la force de H3 suit l'agrandissement (la force choisie, 0,90 par défaut, quand la fenêtre est agrandie 2 fois ou
  plus ; LOW_STRENGTH quand elle n'est plus agrandie), par le masque fractionnaire de MultiRef (mode « spatial », une
  vidéo de masque, une valeur par image ; denoise 1,0) : rien n'est modifié dans ComfyUI ;
- le recollage s'efface quand la fenêtre doit être réduite (agrandissement sous 1) : un grand visage reste l'original.
Les deux courbes sont lissées dans le temps. Les références ont la taille du réglage de la prise.

Le résultat est une version de la prise (faces/<prise>.mp4, avec le son exact de la prise), sa liste de visages
(faces/<prise>.json), le masque des visages collés (faces/<prise>_mask.mp4) et la vidéo de détection de chaque visage
(faces/<prise>_detect<n>.mp4, pour contrôle). La prise
elle-même ne change pas. L'assemblage et le ×2 (RelayVSR) partent de la version affinée quand elle existe.

Ajouter un visage à la liste = une passe de plus sur la version affinée ; retirer ou changer un visage = toutes les
passes refaites depuis la prise.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from . import plan_core, plans, projects, prepare, takes
from .i18n import t as _t
from .projects import StudioError

DIR = "faces"
DETECTOR = "face_yolov8m.pt"
NODES = ("H3FaceTrackCrop", "H3FaceStitch", "ImageScaleBy", "H3V2VGranularFractionalDenoise", "MiniMaxH3ReferenceToVideo", "EmptyImage", "ImageToMask",
         "VHS_LoadVideo", "VHS_VideoCombine", "SamplerCustomAdvanced", "BasicScheduler", "BasicGuider", "RandomNoise",
         "KSamplerSelect", "VAEDecode", "MiniMaxH3SigmaShift", "MiniMaxH3AudioVAECompatibility")
PLUS_NODES = ("H3FaceStitchPlus", "H3FaceFlowLock")
TONEMATCH_NODE = "H3FaceToneMatch"
FFMPEG_LOADER_NODE = "VHS_LoadVideoFFmpeg"
FLOWLOCK_SIGMA_FRAC = 1.0 / 150.0
FLOWLOCK_THRESHOLD = 4.0
TONEMATCH_LUMA_FRAC = 0.01
TONEMATCH_CHROMA_FRAC = 1.0 / 300.0
STITCH_LOWPASS_FRAC = 0.15
STITCH_DETAIL_GAIN = 1.0
CANVAS = 512            # the square canvas a face is regenerated on
CROP_FACTOR = 2.5       # the crop around the face: 2.5 times its size (the face is about 40 % of the canvas)
STEPS = 4
DEFAULT_STRENGTH = 0.90   # 0.62: the strength of MultiRef's mask on a small face (its maximum)
MIN_STRENGTH, MAX_STRENGTH = 0.30, 0.99
LOW_STRENGTH = 0.30       # the strength on a face whose crop is no longer magnified (0.62.3: the default of « near »)
MIN_NEAR, MAX_NEAR = 0.10, 0.99   # 0.62.3: its bounds, set face by face
MAG_FULL, MAG_LOW = 2.0, 1.0      # magnification of the crop on the canvas: full strength from 2, low strength at 1
PASTE_FULL, PASTE_NONE = 1.1, 0.9  # the paste: whole from a magnification of 1.1, none under 0.9 (the crop reduced)
SMOOTH = 9                # frames: the curves are smoothed over them
MARGIN = 80               # 0.62.2: the margin added around the face's box before pasting, in canvas pixels (setting
MAX_MARGIN = 256          # faces_margin): the detector's box stops at the forehead, the hair needs room


def margin_of(config):
    try:
        return max(0, min(MAX_MARGIN, int((config or {}).get("faces_margin", MARGIN))))
    except (TypeError, ValueError):
        return MARGIN


def plus_of(config) -> bool:
    """0.71: use ComfyUI-H3-FaceRefine-Plus (Stitch Plus + Flow Lock) automatically when installed."""
    return bool((config or {}).get("faces_plus", True))


def tonematch_of(config) -> bool:
    """0.71: run H3FaceToneMatch (Lab skin & lip colour match) at the end of a FaceRefine Plus run."""
    return bool((config or {}).get("faces_tonematch", True))
MAX_FACES = 6
OUT_NODE = "900"
SAVE_CRF = 12           # what ComfyUI gives back (only its face areas are kept)
FINAL_CRF = 12          # the version Encore composes (one encode of the take's pixels)
WHITE = 0xFFFFFF


def _id_ok(take_id):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]*", str(take_id or "")):
        raise StudioError(_t("trash.take_missing", take_id=take_id))
    return str(take_id)


def file_of(project: Path, take_id) -> Path:
    """The take's version with its faces refined (it may not exist)."""
    return project / DIR / f"{_id_ok(take_id)}.mp4"


def sheet_of(project: Path, take_id) -> Path:
    return project / DIR / f"{_id_ok(take_id)}.json"


def detect_of(project: Path, take_id, number) -> Path:
    return project / DIR / f"{_id_ok(take_id)}_detect{int(number)}.mp4"


def mask_of(project: Path, take_id) -> Path:
    return project / DIR / f"{_id_ok(take_id)}_mask.mp4"


def files_of(project: Path, take_id):
    """Every file of a take's refined version (video, sheet, mask, detection videos)."""
    folder = project / DIR
    if not folder.is_dir():
        return []
    take_id = _id_ok(take_id)
    return sorted(f for f in folder.iterdir() if f.is_file() and (f.stem == take_id or re.fullmatch(re.escape(take_id) + r"_(detect\d+|mask)", f.stem)))


def video_of(project: Path, index, take_id) -> Path:
    """The video a take shows in an assembly or is made larger from: its refined version when there is one."""
    refined = file_of(project, take_id)
    return refined if refined.is_file() else takes.take_files(project, index, take_id)[2]


def read_sheet(project: Path, take_id):
    try:
        data = json.loads(sheet_of(project, take_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and file_of(project, take_id).is_file() else None


def listing(project: Path):
    """{take id: its sheet} of the takes whose faces were refined."""
    out = {}
    folder = project / DIR
    for file in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        sheet = read_sheet(project, file.stem)
        if sheet:
            out[file.stem] = sheet
    return out


def _choices(info, node, field):
    spec = (((info or {}).get(node) or {}).get("input") or {}).get("required", {}).get(field)
    if isinstance(spec, list) and spec and isinstance(spec[0], list):
        return spec[0]
    if isinstance(spec, list) and len(spec) > 1 and isinstance(spec[1], dict):     # the newer COMBO form
        return spec[1].get("options") or []
    return []


def detector_name(info):
    """How H3FaceTrackCrop names the face detector (« face_yolov8m.pt », or « bbox/face_yolov8m.pt » with Impact
    Pack), or None when ComfyUI does not have it."""
    for name in _choices(info, "H3FaceTrackCrop", "detector"):
        if re.split(r"[\\/]", str(name))[-1] == DETECTOR:
            return name
    return None


def availability(info):
    """{"ok": bool, "missing": [what is missing], "detector": its name in ComfyUI, "plus": bool, ...} from /object_info."""
    info = info or {}
    missing = [n for n in NODES if n not in info]
    detector = detector_name(info) if "H3FaceTrackCrop" in info else None
    if "H3FaceTrackCrop" in info and not detector:
        missing.append(DETECTOR)
    plus = all(n in info for n in PLUS_NODES)
    return {
        "ok": not missing,
        "missing": missing,
        "detector": detector,
        "plus": plus,
        "plus_tonematch": TONEMATCH_NODE in info,
        "plus_ffmpeg": FFMPEG_LOADER_NODE in info,
    }


def clean_faces(faces, width, height, frames):
    """The faces asked for: [{"x", "y", "frame", "strength", "near"}], checked (a click inside the picture, on one of
    its frames; a strength and a strength near (0.62.3) in their bounds, near brought down to strength)."""
    if not isinstance(faces, list) or not faces:
        raise StudioError(_t("faces.none_chosen"))
    if len(faces) > MAX_FACES:
        raise StudioError(_t("faces.too_many", count=MAX_FACES))
    out = []
    for face in faces:
        try:
            x, y, frame = int(round(float(face["x"]))), int(round(float(face["y"]))), int(face["frame"])
            strength = round(float(face.get("strength", DEFAULT_STRENGTH)), 3)
            near = round(float(face.get("near", LOW_STRENGTH)), 3)
        except (KeyError, TypeError, ValueError) as exc:
            raise StudioError(_t("faces.bad_face")) from exc
        if not (0 <= x < width and 0 <= y < height and 0 <= frame < frames):
            raise StudioError(_t("faces.bad_face"))
        if not MIN_STRENGTH <= strength <= MAX_STRENGTH:
            raise StudioError(_t("faces.bad_strength", low=MIN_STRENGTH, high=MAX_STRENGTH))
        if not MIN_NEAR <= near <= MAX_NEAR:
            raise StudioError(_t("faces.bad_near", low=MIN_NEAR, high=MAX_NEAR))
        out.append({"x": x, "y": y, "frame": frame, "strength": strength, "near": min(near, strength)})
    return out


def plan_passes(project: Path, take_id, faces):
    """What a launch does: ("add", the new faces) when the list only adds faces after those of the refined version
    (a pass more on it), otherwise ("redo", all the faces) from the take; raises when nothing changes."""
    sheet = read_sheet(project, take_id)
    old = (sheet or {}).get("faces") or []
    if old and faces == old:
        raise StudioError(_t("faces.nothing_new"))
    if old and len(faces) > len(old) and faces[:len(old)] == old:
        return "add", faces[len(old):]
    return "redo", list(faces)


def take_prompt(project: Path, name, index, take_id, record):
    """The prompt the take was made with (composed again from its portion of plan), and the names of its pictures in
    the order of <Picture N>, with their files: (prompt, [(name, file)])."""
    branch = takes.take_branch(record, None) or "b1"
    try:
        raw = plans.plan_of(project, branch, take_id, project_name=name)["plan"]
        sent = dict(json.loads(json.dumps(raw)), project=name, version=plan_core.PLAN_VERSION,
                    ref_image_size=(record.get("studio") or {}).get("ref_image_size") or projects.DEFAULT_REF_SIZE)
        plan = plan_core.normalize(sent)
        entry = plan["clips"][int(index) - 1]
    except (plan_core.PlanError, StudioError, IndexError, KeyError) as exc:
        raise StudioError(_t("faces.no_prompt", index=index, error=str(exc))) from exc
    studio = record.get("studio") or {}
    files = {}
    for ref, then in (studio.get("files") or {}).items():
        rel = (then or {}).get("image")
        if rel:
            local = projects.safe_join(project, rel)
            if local.is_file():
                files[ref] = local
    try:
        prompt, image_names, _voices, _notes = plan_core.resolve_prompt(entry["prompt"], entry["refs"], set(files), set(),
                                                                         use_voices=False)
    except plan_core.PlanError as exc:
        raise StudioError(_t("faces.no_prompt", index=index, error="; ".join(exc.errors))) from exc
    return prompt, [(n, files[n]) for n in image_names]


def sound_ready(ffmpeg, project: Path, video: Path, sha):
    """The video sent to ComfyUI: the same pictures, its sound followed by a little silence (0.1 s), because H3's
    audio grid can end a few milliseconds after the sound of the mp4 and MultiRef refuses a sound that is short."""
    prepare.need_ffmpeg(ffmpeg, _t("prepare.what_video"))
    target = prepare._cache(project, ("faces_sound", sha), ".mkv")
    if not target.is_file():
        tmp = target.with_suffix(".part.mkv")
        sound = prepare.probe(ffmpeg, video)[1]
        cmd = [ffmpeg, "-v", "error", "-y", "-i", str(video)]
        if sound:
            cmd += ["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy", "-af", "apad=pad_dur=0.1", "-ac", "2", "-c:a", "pcm_s16le"]
        else:
            cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000", "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "copy", "-c:a", "pcm_s16le", "-shortest", "-af", "apad=pad_dur=0.1"]
        prepare._run(cmd + [str(tmp)], _t("prepare.what_video"))
        tmp.replace(target)
    return target


def _colours(ffmpeg, video: Path):
    """The colour tags of a video (range, matrix), to give them to the version composed: ["-color_range", ...]."""
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-i", str(video)], capture_output=True, text=True, errors="replace",
                             timeout=60, **prepare._no_window()).stderr
    except (OSError, subprocess.SubprocessError):
        return []
    found = re.search(r"Video:.*?yuv\w*\((tv|pc)(?:, (bt709|bt470bg|smpte170m|bt2020nc))?", out)
    if not found:
        return []
    args = ["-color_range", found.group(1)]
    if found.group(2):
        args += ["-colorspace", found.group(2), "-color_primaries", {"bt709": "bt709", "bt2020nc": "bt2020"}.get(found.group(2), "smpte170m"),
                 "-color_trc", {"bt709": "bt709", "bt2020nc": "bt2020-10"}.get(found.group(2), "smpte170m")]
    return args


def video_size(ffmpeg, video: Path):
    """[width, height] of a video, or None."""
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-i", str(video)], capture_output=True, text=True, errors="replace",
                             timeout=60, **prepare._no_window()).stderr
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r"Video:.*?, (\d{2,5})x(\d{2,5})", out)
    return [int(found.group(1)), int(found.group(2))] if found else None


def scaled(passes, record_size, size):
    """The clicks (made on the take's picture at the size of its record) at the size of the video sent."""
    if not record_size or not size or not record_size[0] or not record_size[1] or list(record_size) == list(size):
        return passes
    fx, fy = size[0] / record_size[0], size[1] / record_size[1]
    return [dict(f, x=min(size[0] - 1, int(round(f["x"] * fx))), y=min(size[1] - 1, int(round(f["y"] * fy)))) for f in passes]


def compose(ffmpeg, base: Path, refined: Path, mask: Path, take_mp4: Path, target: Path):
    """The version kept: the pixels of base (the take, or its refined version when faces are added) everywhere, those
    of ComfyUI's video where the mask is white (its faces, their feathered edges, weighed by their size), mixed in YUV
    (no RGB on the way); the take's own sound."""
    tmp = target.with_name(target.stem + ".mix.mp4")
    sound = prepare.probe(ffmpeg, take_mp4)[1]
    graph = ("[2:v]extractplanes=y,lut=c0='clip((val-16)*255/219,0,255)'[m];"
             "[1:v]format=yuv420p[r];[r][m]alphamerge[ra];"
             "[0:v]format=yuv420p[b];[b][ra]overlay=format=yuv420:eof_action=pass:shortest=0[v]")
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(base), "-i", str(refined), "-i", str(mask), "-i", str(take_mp4),
           "-filter_complex", graph, "-map", "[v]"]
    cmd += ["-map", "3:a:0", "-c:a", "copy"] if sound else []
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", str(FINAL_CRF), "-pix_fmt", "yuv420p", *_colours(ffmpeg, base),
            "-movflags", "+faststart", str(tmp)]
    prepare._run(cmd, _t("prepare.what_video"))
    tmp.replace(target)


def mask_union(ffmpeg, old: Path, new: Path, target: Path):
    """The mask of every face refined: the old one and the one of the faces added (the lighter of the two)."""
    tmp = target.with_name(target.stem + ".union.mp4")
    prepare._run([ffmpeg, "-v", "error", "-y", "-i", str(old), "-i", str(new), "-filter_complex",
                  "[0:v]format=yuv420p[a];[1:v]format=yuv420p[b];[a][b]blend=all_mode=lighten[v]", "-map", "[v]",
                  "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-pix_fmt", "yuv420p", str(tmp)], _t("prepare.what_video"))
    tmp.replace(target)


# ---------------------------------------------------------------------- 0.62: the strength follows the face's size
def _frames(ffmpeg, video: Path, size):
    """The luma of each frame of a mask video, at size [w, h], full range (0 to 255), one bytes object per frame."""
    w, h = int(size[0]), int(size[1])
    cmd = [ffmpeg, "-v", "error", "-i", str(video), "-vf",
           f"extractplanes=y,lut=c0='clip((val-16)*255/219,0,255)',scale={w}:{h}:flags=area", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **prepare._no_window())
    try:
        while True:
            frame = proc.stdout.read(w * h)
            if len(frame) < w * h:
                break
            yield frame
    finally:
        proc.stdout.close()
        proc.wait()


def sizes_from(ffmpeg, area_video: Path, size):
    """The side of the crop window on each frame (source pixels), read on the analysis video (the window pasted white
    on black), or None where the face was not found."""
    step = 4
    w, h = max(1, int(size[0]) // step), max(1, int(size[1]) // step)
    out = []
    for frame in _frames(ffmpeg, area_video, [w, h]):
        white = frame.translate(bytes(255 if v >= 128 else 0 for v in range(256)))
        top = bottom = None
        left, right = w, -1
        for y in range(h):
            row = white[y * w:(y + 1) * w]
            stripped = row.lstrip(b"\x00")
            if not stripped:
                continue
            top = y if top is None else top
            bottom = y
            left = min(left, w - len(stripped))
            right = max(right, len(row.rstrip(b"\x00")) - 1)
        out.append(None if top is None else max(right - left + 1, bottom - top + 1) * step)
    return out


def _smooth(values, window=SMOOTH):
    half = window // 2
    return [sum(values[max(0, k - half):k + half + 1]) / len(values[max(0, k - half):k + half + 1]) for k in range(len(values))]


def curves(sizes, strength, near=LOW_STRENGTH):
    """From the crop's side on each frame: the strength of H3 (strength while the crop is magnified MAG_FULL times or
    more, near (0.62.3: set face by face, LOW_STRENGTH by default) from MAG_LOW down, in between along the log of the magnification) and the weight of the paste
    (1 from PASTE_FULL, 0 under PASTE_NONE: a face larger than the canvas stays the original), both smoothed. Frames
    without a face take the nearest known size."""
    import math
    known = [k for k, v in enumerate(sizes) if v]
    if not known:
        return [float(strength)] * len(sizes), [1.0] * len(sizes)
    filled = [sizes[min(known, key=lambda j: abs(j - k))] for k in range(len(sizes))]
    low = min(float(near), float(strength))
    strengths, weights = [], []
    for side in filled:
        mag = CANVAS / max(1.0, float(side))
        t = (math.log2(mag) - math.log2(MAG_LOW)) / (math.log2(MAG_FULL) - math.log2(MAG_LOW))
        strengths.append(low + (float(strength) - low) * max(0.0, min(1.0, t)))
        weights.append(max(0.0, min(1.0, (mag - PASTE_NONE) / (PASTE_FULL - PASTE_NONE))))
    return [round(v, 4) for v in _smooth(strengths)], [round(v, 4) for v in _smooth(weights)]


def strength_video(ffmpeg, project: Path, values):
    """MultiRef's mask for one face: a small grey video, one picture per frame, its grey the strength (white = 1), and
    a silent sound (0.62.3)."""
    import hashlib
    key = hashlib.sha1(json.dumps(["sound", values]).encode()).hexdigest()[:16]
    target = prepare._cache(project, ("faces_strength", key), ".mp4")
    if not target.is_file():
        tmp = target.with_suffix(".part.mp4")
        side = 64
        # 0.62.3: with a silent sound, or ComfyUI's cache (sizing its entries) fails to read one, loudly
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{side}x{side}", "-r", "24", "-i", "-",
               "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-map", "0:v", "-map", "1:a", "-shortest",
               "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "32k", str(tmp)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, **prepare._no_window())
        try:
            for v in values:
                proc.stdin.write(bytes([max(0, min(255, int(round(float(v) * 255))))]) * (side * side))
        finally:
            proc.stdin.close()
            if proc.wait() != 0:
                raise StudioError(_t("faces.mask_failed"))
        tmp.replace(target)
    return target


def weighted_mask(ffmpeg, mask_video: Path, weights, size, target: Path):
    """A face's paste mask weighed frame by frame (its paste fades out where the face is large)."""
    w, h = int(size[0]), int(size[1])
    tmp = target.with_name(target.stem + ".w.mp4")
    cmd = [ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}", "-r", "24", "-i", "-",
           "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-pix_fmt", "yuv420p", str(tmp)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, **prepare._no_window())
    tables = {}
    try:
        for k, frame in enumerate(_frames(ffmpeg, mask_video, [w, h])):
            weight = round(float(weights[min(k, len(weights) - 1)]) if weights else 1.0, 3)
            if weight not in tables:
                tables[weight] = bytes(int(round(v * weight)) for v in range(256))
            proc.stdin.write(frame.translate(tables[weight]))
    finally:
        proc.stdin.close()
        if proc.wait() != 0:
            raise StudioError(_t("faces.mask_failed"))
    tmp.replace(target)


def _track(face, images, detector):
    return {"class_type": "H3FaceTrackCrop", "inputs": {
        "images": images, "detector": detector, "confidence": 0.35, "crop_factor": CROP_FACTOR,
        "canvas_width": CANVAS, "canvas_height": CANVAS, "canvas_mode": "manual", "smooth_window": 21,
        "size_smooth_window": 51, "smooth_method": "gaussian", "size_mode": "per_frame", "identity_track": True,
        "identity_threshold": 0.28, "select": "closest_to_xy", "fallback_detector": "none", "fallback_head_frac": 0.5,
        "select_index": 0, "identity_model": "insightface", "cut_detection": "none", "cut_threshold": 3.0,
        "absent_shots": "off", "X": int(face["x"]), "Y": int(face["y"]), "frame_index": int(face["frame"])}}


def _paste(base, crops, crop, region="face_only", colour=1.0, margin=MARGIN, use_plus=False):
    soft = region == "face_only"
    if use_plus:
        return {"class_type": "H3FaceStitchPlus", "inputs": {
            "base_images": base, "refined_crops": crops, "transform": [crop, 1], "paste_region": region,
            "mask_dilation": int(margin) if soft else 0, "feather": 24 if soft else 0,
            "tone_mode": "freq_sep" if float(colour) > 0 else "none",
            "lowpass_face_frac": STITCH_LOWPASS_FRAC, "detail_gain": STITCH_DETAIL_GAIN,
            "blend": 1.0, "undetected_frames": "fade_out" if soft else "skip"}}
    return {"class_type": "H3FaceStitch", "inputs": {
        "base_images": base, "refined_crops": crops, "transform": [crop, 1], "paste_region": region,
        "mask_dilation": int(margin) if soft else 0, "feather": 24 if soft else 0, "colour_match": float(colour), "blend": 1.0,
        "undetected_frames": "fade_out" if soft else "skip", "feather_scales_with_crop": False}}


def _flowlock(base, refined):
    return {"class_type": "H3FaceFlowLock", "inputs": {
        "base_images": base, "refined_images": refined,
        "sigma_frac": FLOWLOCK_SIGMA_FRAC, "threshold": FLOWLOCK_THRESHOLD, "base_offset": 0}}


def _tonematch(source, processed, face_detector=DETECTOR):
    return {"class_type": TONEMATCH_NODE, "inputs": {
        "source_images": source, "processed_images": processed,
        "sigma_luma_frac": TONEMATCH_LUMA_FRAC, "sigma_chroma_frac": TONEMATCH_CHROMA_FRAC,
        "source_offset": 0, "lip_fix": True, "face_detector": face_detector or DETECTOR}}


def analysis_workflow(video, passes, detector, size, area_prefixes, detect_prefixes, models=None):
    """The analysis (no H3): each face followed from its click; its crop window pasted white on black (full_crop, no
    feather), saved (area_nodes), and its detection video (detect_nodes)."""
    p = _model_nodes(models) if models else {}         # 0.62.3: linked to nothing, kept in ComfyUI's cache
    p["10"] = {"class_type": "VHS_LoadVideo", "inputs": {"video": video, "force_rate": 24, "custom_width": 0, "custom_height": 0,
                                                       "frame_load_cap": 0, "skip_first_frames": 0, "select_every_nth": 1}}
    for n, face in enumerate(passes):
        b = 100 + 20 * n
        crop = str(b)
        p[crop] = _track(face, ["10", 0], detector)
        if "800" not in p:
            p["800"] = {"class_type": "EmptyImage", "inputs": {"width": int(size[0]), "height": int(size[1]), "batch_size": [crop, 6], "color": 0}}
        p[str(b + 1)] = {"class_type": "EmptyImage", "inputs": {"width": CANVAS, "height": CANVAS, "batch_size": [crop, 6], "color": WHITE}}
        p[str(b + 2)] = _paste(["800", 0], [str(b + 1), 0], crop, "full_crop", 0.0)
        p[str(b + 4)] = {"class_type": "ImageScaleBy", "inputs": {"image": [str(b + 2), 0], "upscale_method": "area", "scale_by": 0.25}}
        p[str(b + 3)] = _combine([str(b + 4), 0], None, area_prefixes[n], SAVE_CRF)
        p[str(b + 5)] = {"class_type": "ImageScaleBy", "inputs": {"image": [crop, 2], "upscale_method": "area", "scale_by": 0.5}}
        p[str(b + 7)] = _combine([str(b + 5), 0], None, detect_prefixes[n], 23)
    return p


def _model_nodes(models):
    """H3's loaders (UNET, attention, LoRAs, sigma shift, CLIP, VAEs): the refinement's, and the analysis's too, there
    linked to nothing (not run) so that ComfyUI keeps them in its cache between the two prompts (0.62.3)."""
    m = models or {}
    p = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": m.get("unet_name"), "weight_dtype": m.get("weight_dtype") or "default"}},
        "5": {"class_type": "CLIPLoader", "inputs": {"clip_name": m.get("clip_name"), "type": m.get("clip_type") or "minimax", "device": "default"}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": m.get("video_vae")}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": m.get("audio_vae")}},
        "8": {"class_type": "MiniMaxH3AudioVAECompatibility", "inputs": {"audio_vae": ["7", 0]}},
    }
    model = ["1", 0]
    if m.get("attention"):
        p["2"] = {"class_type": "ModelAttentionBackend", "inputs": {"model": model, "attention": m["attention"]}}
        model = ["2", 0]
    for k, lora in enumerate(m.get("loras") or []):
        if lora.get("enabled") is False:
            continue
        nid = str(30 + k)
        p[nid] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": model, "lora_name": lora["name"],
                                                                   "strength_model": float(lora.get("strength", 1.0))}}
        model = [nid, 0]
    p["4"] = {"class_type": "MiniMaxH3SigmaShift", "inputs": {"model": model, "shift_video": float(m.get("shift_video") or 12.0),
                                                             "shift_audio": float(m.get("shift_audio") or 3.0)}}
    return p


def area_nodes(count):
    return [str(100 + 20 * n + 3) for n in range(count)]


def detect_nodes(count):
    """The node that saves the detection video of each face (analysis)."""
    return [str(100 + 20 * n + 7) for n in range(count)]


def mask_nodes(count):
    """The node that saves the paste mask of each face (refinement)."""
    return [str(100 + 20 * n + 14) for n in range(count)]


def workflow(video, passes, prompt, images, models, seed, prefix, mask_prefixes, strength_videos, detector, size,
             names=None, ref_size="max", margin=MARGIN, use_plus=False, use_tonematch=False, use_ffmpeg_loader=False):
    """The refinement: the video (in ComfyUI's input folder, with its sound), one pass per face (track and crop from
    its click; MultiRef's V2V with its strength mask, a grey video, one value per frame, denoise 1.0; H3 in 4 steps
    with the take's prompt and pictures; stitched back — with H3FaceStitchPlus + H3FaceFlowLock when FaceRefine Plus
    is active — and optional H3FaceToneMatch at the end), chained; the last stitched video saved (OUT_NODE); the paste
    mask of each face saved (mask_nodes: white crops on black, no colour match), weighed by Encore afterwards.

    passes: [{"x", "y", "frame", "strength"}]; images: the take's pictures (input names) in the order of <Picture N>;
    models: the take's models (record studio.models); strength_videos: the input name of each face's strength mask;
    size: the video's [width, height]; names: how the R2V node names its picture inputs; margin: the margin around
    the face's box pasted (canvas pixels), the same for the picture and its mask."""
    form, first = names or ("ref_images.ref_image_{}", 0)
    names = [form.format(first + k) for k in range(len(images))]
    m = models or {}
    p = _model_nodes(models)
    p["10"] = {"class_type": "VHS_LoadVideo", "inputs": {"video": video, "force_rate": 24, "custom_width": 0, "custom_height": 0,
                                                       "frame_load_cap": 0, "skip_first_frames": 0, "select_every_nth": 1}}
    if use_plus and use_tonematch and use_ffmpeg_loader:
        # True BT.709 decode via FFmpeg so H3FaceToneMatch also cancels VHS_LoadVideo's BT.601 decode shift
        p["11"] = {"class_type": FFMPEG_LOADER_NODE, "inputs": {
            "video": video, "force_rate": 24, "custom_width": 0, "custom_height": 0,
            "frame_load_cap": 0, "start_time": 0}}
    p["23"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": m.get("sampler_name") or "res_multistep"}}
    for k, image in enumerate(images):
        p[str(50 + k)] = {"class_type": "LoadImage", "inputs": {"image": image}}
    frames_now = ["10", 0]
    for n, face in enumerate(passes):
        b = 100 + 20 * n
        crop, r2v, v2v, sched, sample, decode, stitch = (str(b + k) for k in range(7))
        flowlock = str(b + 7)
        guider, noise, white, pasted, strength, smask, msave = (str(b + k) for k in (8, 9, 10, 11, 12, 13, 14))
        p[crop] = _track(face, frames_now, detector)
        r2v_inputs = {"clip": ["5", 0], "vae": ["6", 0], "audio_vae": ["8", 0], "prompt": prompt,
                      "width": [crop, 4], "height": [crop, 5], "length": [crop, 6], "ref_image_size": ref_size}
        for k, _image in enumerate(images):
            r2v_inputs[names[k]] = [str(50 + k), 0]
        p[r2v] = {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": r2v_inputs}
        p[strength] = {"class_type": "VHS_LoadVideo", "inputs": {"video": strength_videos[n], "force_rate": 24, "custom_width": 64,
                                                                 "custom_height": 64, "frame_load_cap": [crop, 6], "skip_first_frames": 0,
                                                                 "select_every_nth": 1}}
        p[smask] = {"class_type": "ImageToMask", "inputs": {"image": [strength, 0], "channel": "red"}}
        p[v2v] = {"class_type": "H3V2VGranularFractionalDenoise", "inputs": {
            "latent": [r2v, 1], "model": ["4", 0], "vae": ["6", 0], "audio_vae": ["8", 0], "source_frames": [crop, 0],
            "source_audio": ["10", 2], "source_fps": 24.0, "mode": "spatial", "global_strength": 1.0, "inside_strength": 1.0,
            "outside_strength": 0.0, "audio_strength": 0.0, "source_fit": "start", "crop": "disabled",
            "mask_temporal_reduce": "max", "invert_mask": False, "source_mask": [smask, 0]}}
        p[guider] = {"class_type": "BasicGuider", "inputs": {"model": [v2v, 1], "conditioning": [r2v, 0]}}
        p[noise] = {"class_type": "RandomNoise", "inputs": {"noise_seed": int(seed) + n}}
        p[sched] = {"class_type": "BasicScheduler", "inputs": {"model": [v2v, 1], "scheduler": "simple", "steps": STEPS, "denoise": 1.0}}
        p[sample] = {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": [noise, 0], "guider": [guider, 0],
                                                                        "sampler": ["23", 0], "sigmas": [sched, 0],
                                                                        "latent_image": [v2v, 0]}}
        p[decode] = {"class_type": "VAEDecode", "inputs": {"samples": [sample, 0], "vae": ["6", 0]}}
        p[stitch] = _paste(frames_now, [decode, 0], crop, margin=margin, use_plus=use_plus)
        if use_plus:
            p[flowlock] = _flowlock(frames_now, [stitch, 0])
            pass_out = [flowlock, 0]
        else:
            pass_out = [stitch, 0]
        if "800" not in p:          # black, the video's size and length
            p["800"] = {"class_type": "EmptyImage", "inputs": {"width": int(size[0]), "height": int(size[1]), "batch_size": [crop, 6], "color": 0}}
        p[white] = {"class_type": "EmptyImage", "inputs": {"width": CANVAS, "height": CANVAS, "batch_size": [crop, 6], "color": WHITE}}
        p[pasted] = _paste(["800", 0], [white, 0], crop, colour=0.0, margin=margin, use_plus=use_plus)
        p[msave] = _combine([pasted, 0], None, mask_prefixes[n], SAVE_CRF)
        frames_now = pass_out
    if use_plus and use_tonematch:
        tm_source = ["11", 0] if "11" in p else ["10", 0]
        p["890"] = _tonematch(tm_source, frames_now, face_detector=DETECTOR)
        frames_now = ["890", 0]
    p[OUT_NODE] = _combine(frames_now, None, prefix, SAVE_CRF)
    return p


def _combine(images, audio, prefix, crf):
    inputs = {"images": images, "frame_rate": 24, "loop_count": 0, "filename_prefix": prefix, "format": "video/h264-mp4",
              "pix_fmt": "yuv420p", "crf": int(crf), "save_metadata": False, "trim_to_audio": False, "pingpong": False,
              "save_output": True}
    if audio:
        inputs["audio"] = audio
    return {"class_type": "VHS_VideoCombine", "inputs": inputs}
