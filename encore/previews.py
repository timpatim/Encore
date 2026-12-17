"""Light copies of the project's videos that the browser can play (H.264 MP4, at most 540 pixels high, sound kept).

Browsers play only a few formats (MP4 in H.264, WebM): an AVI, a ProRes MOV or an HEVC MP4 stays grey in the
player. When the browser fails to play a video, the page asks for its preview: ffmpeg makes it once in
previews/<path of the video>.mp4, in the background, with its progress. Only the player uses it: ComfyUI always
gets the original file. A preview older than its video is made again; deleting the video deletes its preview.

ffmpeg: the H3_FFMPEG environment variable, else the one of imageio-ffmpeg in ComfyUI's Python (the one the
plugin uses), else ffmpeg on the PATH."""
from __future__ import annotations

from .i18n import t as _t
import math
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

from . import comfy_setup, projects
from .projects import StudioError

PREVIEW_DIR = "previews"
HEIGHT = 540
_lock = threading.Lock()
_jobs = {}              # (project folder, rel) -> {"state", "progress", "error", "proc"}
_ffmpeg_cache = {}


def preview_rel(rel):
    return f"{PREVIEW_DIR}/{rel}.mp4"


def find_ffmpeg(config):
    path = os.environ.get("H3_FFMPEG", "").strip()
    if path:
        return path
    root = comfy_setup.comfy_root(config.get("comfy_dir"))
    python, _kind, _note = comfy_setup.find_python(root, config.get("comfy_python") or "")
    if python not in _ffmpeg_cache:
        found = ""
        if python:
            try:
                out = subprocess.run([python, "-c", "import imageio_ffmpeg, sys; sys.stdout.write(imageio_ffmpeg.get_ffmpeg_exe())"],
                                     capture_output=True, text=True, timeout=60, **_no_window())
                if out.returncode == 0 and out.stdout.strip() and Path(out.stdout.strip()).is_file():
                    found = out.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
        _ffmpeg_cache[python] = found or shutil.which("ffmpeg") or ""
    return _ffmpeg_cache[python]


def _no_window():
    return {"creationflags": 0x08000000} if os.name == "nt" else {}       # no console window on Windows


def _video(root, name, rel):
    path = projects.project_dir(root, name)
    if not rel.startswith("refs/videos/"):
        raise StudioError(_t("previews.not_a_video"))
    file = projects.safe_join(path, rel)
    if not file.is_file():
        raise StudioError(_t("server.file_not_found"))
    return path, file


def status(root, name, rel):
    path, file = _video(root, name, rel)
    return _status(path, file, rel, preview_rel(rel))


def _status(path, file, key, out_rel):
    target = projects.safe_join(path, out_rel)
    with _lock:
        job = _jobs.get((str(path), key))
        if job and job["state"] in ("running", "error"):
            return {"state": job["state"], "progress": job["progress"], "error": job.get("error"), "path": out_rel}
    if target.is_file() and target.stat().st_mtime >= file.stat().st_mtime:
        return {"state": "done", "progress": 1, "path": out_rel}
    return {"state": "none", "progress": 0, "path": out_rel}


def start(root, name, rel, config):
    path, file = _video(root, name, rel)
    return _start(path, file, rel, preview_rel(rel), config, [], f"scale=-2:'min({HEIGHT},ih)':flags=bilinear", 26)


def _start(path, file, key, out_rel, config, cut, scale, crf):
    current = _status(path, file, key, out_rel)
    if current["state"] in ("running", "done"):
        return current
    ffmpeg = find_ffmpeg(config)
    if not ffmpeg:
        raise StudioError(_t("previews.no_ffmpeg"), code="no_ffmpeg")
    target = projects.safe_join(path, out_rel)
    job = {"state": "running", "progress": 0, "error": None, "proc": None}
    with _lock:
        _jobs[(str(path), key)] = job
    threading.Thread(target=_make, args=(ffmpeg, file, target, job, cut, scale, crf), daemon=True).start()
    return {"state": "running", "progress": 0, "path": out_rel}


# ---- the thumbnail of the start video's segment (Takes tab): only the segment, small, looping
THUMB_HEIGHT = 270


def thumb_rel(rel, start_frame, end_frame):
    return f"{PREVIEW_DIR}/thumbs/{rel}_{int(start_frame)}_{int(end_frame)}.mp4"


def _thumb_args(start_frame, end_frame):
    start_frame, end_frame = int(start_frame), int(end_frame)
    if start_frame < 0 or end_frame <= start_frame:
        raise StudioError(_t("previews.bad_segment"))
    return start_frame, end_frame


def thumb_status(root, name, rel, start_frame, end_frame):
    start_frame, end_frame = _thumb_args(start_frame, end_frame)
    path, file = _video(root, name, rel)
    out = thumb_rel(rel, start_frame, end_frame)
    return _status(path, file, out, out)


def thumb_start(root, name, rel, start_frame, end_frame, config):
    start_frame, end_frame = _thumb_args(start_frame, end_frame)
    path, file = _video(root, name, rel)
    out = thumb_rel(rel, start_frame, end_frame)
    cut = ["-ss", f"{start_frame / 24:.4f}", "-t", f"{(end_frame - start_frame) / 24:.4f}"]
    return _start(path, file, out, out, config, cut, f"scale=-2:'min({THUMB_HEIGHT},ih)':flags=bilinear", 28)


# ---- 0.55.1: the original passage of an edit take, at the take's size (the large viewer compares them)
def compare_rel(rel, start_frame, end_frame, width, height):
    return f"{PREVIEW_DIR}/compare/{rel}_{int(start_frame)}_{int(end_frame)}_{int(width)}x{int(height)}.mp4"


def _compare_args(start_frame, end_frame, width, height):
    start_frame, end_frame = _thumb_args(start_frame, end_frame)
    width, height = int(width), int(height)
    if not (16 <= width <= 8192 and 16 <= height <= 8192):
        raise StudioError(_t("previews.bad_segment"))
    return start_frame, end_frame, width - width % 2, height - height % 2


def compare_status(root, name, rel, start_frame, end_frame, width, height):
    args = _compare_args(start_frame, end_frame, width, height)
    path, file = _video(root, name, rel)
    out = compare_rel(rel, *args)
    return _status(path, file, out, out)


def compare_start(root, name, rel, start_frame, end_frame, width, height, config):
    """The passage at 24 fps, framed like the take (cover, centred), lightly compressed; kept (made once)."""
    start_frame, end_frame, width, height = _compare_args(start_frame, end_frame, width, height)
    path, file = _video(root, name, rel)
    out = compare_rel(rel, start_frame, end_frame, width, height)
    cut = ["-ss", f"{start_frame / 24:.4f}", "-t", f"{(end_frame - start_frame) / 24:.4f}"]
    scale = f"fps=24,scale={width}:{height}:force_original_aspect_ratio=increase:flags=bicubic,crop={width}:{height}"
    return _start(path, file, out, out, config, cut, scale, 18)


# ---- 0.67: continuous filmstrip sprite sheet of a source video (DaVinci-style strip in the Plan tab)
FILMSTRIP_HEIGHT = 112


def _jpeg_size(path: Path):
    """Read (width, height) from a JPEG SOF header without external dependencies."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) < 4 or data[0] != 0xFF or data[1] != 0xD8:
        return None
    i = 2
    n = len(data)
    while i + 4 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if i + 2 > n:
            break
        seg_len = (data[i] << 8) | data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 7 <= n:
                h = (data[i + 3] << 8) | data[i + 4]
                w = (data[i + 5] << 8) | data[i + 6]
                return w, h
            break
        i += seg_len
    return None


def filmstrip_rel(rel, cols: int, rows: int, start_ms: int = 0, end_ms: int = 0):
    suffix = f"_{int(start_ms)}_{int(end_ms)}" if end_ms > start_ms else ""
    return f"{PREVIEW_DIR}/filmstrips/{rel}_{int(cols)}x{int(rows)}_{FILMSTRIP_HEIGHT}_v2{suffix}.jpg"


def filmstrip(root, name, rel, config, count: int = 80, start=None, end=None):
    """Build (once, cached by mtime) a crisp 2D JPEG sprite sheet of `rel` covering [start, end] (default [0, duration])
    at exact uniform timestamps t_k = start + k * ((end - start) / count)."""
    path, file = _video(root, name, rel)
    dur = duration_of(file, config)
    if not dur or dur <= 0:
        return {"path": None, "duration": 0, "start": 0, "end": 0, "step": 0, "count": 0, "cols": 0, "rows": 0, "thumb_w": 0, "thumb_h": 0}
    s0 = max(0.0, min(dur, float(start))) if start is not None else 0.0
    s1 = max(s0, min(dur, float(end))) if end is not None else float(dur)
    span = s1 - s0
    if span < 0.25:
        s0, s1, span = 0.0, float(dur), float(dur)
    ranged = s0 > 0.001 or s1 < dur - 0.001
    want = max(8, min(100, int(count or 80)))
    want = min(want, max(8, int(round(span * 12))))
    cols = min(10, want)
    rows = max(1, math.ceil(want / cols))
    total = cols * rows
    out_rel = filmstrip_rel(rel, cols, rows, int(round(s0 * 1000)) if ranged else 0, int(round(s1 * 1000)) if ranged else 0)
    target = projects.safe_join(path, out_rel)
    if not (target.is_file() and target.stat().st_mtime >= file.stat().st_mtime):
        ffmpeg = find_ffmpeg(config)
        if not ffmpeg:
            raise StudioError(_t("previews.no_ffmpeg"), code="no_ffmpeg")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name[:-4] + ".part.jpg")
        # Exact uniform grid: frame k sits at t_k = s0 + k * (span / total), padded at the tail so tile always fills
        fps_expr = f"{total / span:.6f}"
        seek = ["-ss", f"{s0:.4f}", "-t", f"{span + 0.1:.4f}"] if ranged else []
        cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error", *seek, "-i", str(file), "-an",
               "-vf", f"fps=fps={fps_expr}:start_time=0:round=down,tpad=stop_mode=clone:stop_duration=1,"
                      f"scale=-2:{FILMSTRIP_HEIGHT}:flags=lanczos,tile={cols}x{rows}",
               "-frames:v", "1", "-q:v", "3", str(part)]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=120, **_no_window())
            if out.returncode != 0 or not part.is_file():
                raise RuntimeError((out.stderr or "").strip()[-300:] or f"ffmpeg {out.returncode}")
            os.replace(part, target)
        except Exception as exc:  # noqa: BLE001
            try:
                part.unlink()
            except OSError:
                pass
            raise StudioError(_t("previews.failed", error=str(exc)[:300])) from exc
    size = _jpeg_size(target)
    thumb_w = (size[0] // cols) if size else int(round(FILMSTRIP_HEIGHT * 16 / 9))
    thumb_h = (size[1] // rows) if size else FILMSTRIP_HEIGHT
    return {
        "path": out_rel, "duration": round(float(dur), 4),
        "start": round(s0, 4), "end": round(s1, 4), "step": round(span / total, 6),
        "count": total, "cols": cols, "rows": rows,
        "thumb_w": thumb_w, "thumb_h": thumb_h,
    }


# ---- changes of shot in a segment (edited video: one new scene per shot)
SCENE_THRESHOLD = 0.35


def scene_cuts(root, name, rel, start_frame, end_frame, config):
    """Frames of the file (24 fps grid) where the picture changes at once, between start_frame and end_frame."""
    start_frame, end_frame = _thumb_args(start_frame, end_frame)
    _path, file = _video(root, name, rel)
    ffmpeg = find_ffmpeg(config)
    if not ffmpeg:
        raise StudioError(_t("previews.no_ffmpeg"), code="no_ffmpeg")
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-ss", f"{start_frame / 24:.4f}", "-t", f"{(end_frame - start_frame) / 24:.4f}",
           "-i", str(file), "-an", "-vf", f"scale=320:-2,select='gt(scene,{SCENE_THRESHOLD})',showinfo", "-f", "null", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=1800, **_no_window())
    except (OSError, subprocess.SubprocessError) as exc:
        raise StudioError(_t("previews.scenes_failed", error=str(exc)[:300])) from exc
    cuts = []
    for found in re.finditer(r"pts_time:\s*([0-9.]+)", out.stderr):
        frame = start_frame + int(round(float(found[1]) * 24))
        if start_frame < frame < end_frame and (not cuts or frame - cuts[-1] > 2):
            cuts.append(frame)
    return {"cuts": cuts}


# ---- 0.67.3: auto-calibrated scene detection (macro-scenes, not individual shot/reverse-shot cuts)
_scenes_cache = {}


def auto_scene_params(duration: float):
    """Calibrate (min_scene_sec, max_scenes, sample_fps) automatically from video duration."""
    dur = max(1.0, float(duration))
    min_scene = max(6.0, min(240.0, round(dur / 12.0, 1)))
    max_scenes = max(2, min(14, int(round((dur / 12.0) ** 0.55)) + 1))
    sample_fps = max(0.25, min(2.0, 240.0 / dur))
    return {"min_scene": min_scene, "max_scenes": max_scenes, "sample_fps": round(sample_fps, 4)}


def _find_scenes_from_frames(raw: bytes, sample_fps: float, duration: float,
                             min_scene: float, max_scenes: int, sensitivity: float = 0.5):
    """Detect macro-scenes from 32x18 RGB24 sampled frames using windowed 64-bin color histogram novelty + dark fades."""
    frame_bytes = 32 * 18 * 3
    n = len(raw) // frame_bytes
    if n < 6 or duration < min_scene * 1.4:
        return [{"start": 0.0, "end": round(duration, 3), "duration": round(duration, 3),
                 "mid": round(duration / 2.0, 3), "score": 0.0}]

    pixels = 32 * 18
    inv_p = 1.0 / pixels
    hists = []
    lumas = []
    for idx in range(n):
        base = idx * frame_bytes
        chunk = raw[base:base + frame_bytes]
        hist = [0.0] * 64
        luma_sum = 0
        for p in range(0, frame_bytes, 3):
            r, g, b = chunk[p], chunk[p + 1], chunk[p + 2]
            hist[((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)] += inv_p
            luma_sum += (3 * r + 6 * g + b)
        hists.append(hist)
        lumas.append(luma_sum * inv_p * 0.1)

    w = max(2, min(8, int(round(min_scene * sample_fps * 0.3))))
    if 2 * w >= n:
        w = max(1, (n - 1) // 2)

    scores = [0.0] * n
    for i in range(w, n - w):
        h_before = [0.0] * 64
        h_after = [0.0] * 64
        lb = la = 0.0
        for k in range(i - w, i):
            hk = hists[k]
            lb += lumas[k]
            for b in range(64):
                h_before[b] += hk[b]
        for k in range(i, i + w):
            hk = hists[k]
            la += lumas[k]
            for b in range(64):
                h_after[b] += hk[b]
        inv_w = 1.0 / w
        hist_diff = 0.5 * sum(abs(h_before[b] - h_after[b]) * inv_w for b in range(64))
        luma_diff = abs((la - lb) * inv_w) / 255.0
        dark_bonus = 0.25 if lumas[i] < 14.0 and max(lb * inv_w, la * inv_w) > 25.0 else 0.0
        scores[i] = hist_diff + 0.35 * luma_diff + dark_bonus

    sens = max(0.05, min(0.95, float(sensitivity)))
    interior = scores[w:n - w]
    mean = sum(interior) / max(1, len(interior))
    var = sum((x - mean) ** 2 for x in interior) / max(1, len(interior))
    std = math.sqrt(var)
    min_abs = 0.42 - 0.30 * sens
    thresh = max(min_abs, mean + (1.25 - 1.0 * sens) * std)

    edge_pad = min_scene * 0.55
    peaks = []
    for i in range(w, n - w):
        s = scores[i]
        if s >= thresh and s >= scores[i - 1] and s >= scores[i + 1]:
            t = i / sample_fps
            if edge_pad <= t <= duration - edge_pad:
                peaks.append((s, t))
    peaks.sort(key=lambda x: -x[0])

    chosen = []
    for s, t in peaks:
        if len(chosen) >= max(1, int(max_scenes)) - 1:
            break
        if all(abs(t - prev_t) >= min_scene for prev_t, _ in chosen):
            chosen.append((t, s))
    chosen.sort(key=lambda x: x[0])

    bounds = [(0.0, 0.0)] + chosen + [(duration, 0.0)]
    scenes = []
    for k in range(len(bounds) - 1):
        a, _ = bounds[k]
        b, sc = bounds[k + 1]
        if b - a >= 2.5:
            scenes.append({
                "start": round(a, 3),
                "end": round(b, 3),
                "duration": round(b - a, 3),
                "mid": round((a + b) / 2.0, 3),
                "score": round(sc, 3),
            })
    return scenes or [{"start": 0.0, "end": round(duration, 3), "duration": round(duration, 3),
                       "mid": round(duration / 2.0, 3), "score": 0.0}]


def detect_scenes(root, name, rel, config, min_scene=None, max_scenes=None, sensitivity: float = 0.5):
    """Detect macro-scenes across the whole video, auto-calibrating defaults from duration. Cached by file mtime."""
    _path, file = _video(root, name, rel)
    dur = duration_of(file, config)
    if not dur or dur <= 0:
        return {"duration": 0, "scenes": [], "params": auto_scene_params(1.0)}
    auto = auto_scene_params(dur)
    ms = float(min_scene) if min_scene is not None and float(min_scene) > 0 else auto["min_scene"]
    mx = int(max_scenes) if max_scenes is not None and int(max_scenes) > 0 else auto["max_scenes"]
    sens = max(0.05, min(0.95, float(sensitivity if sensitivity is not None else 0.5)))
    sample_fps = auto["sample_fps"]

    # Cache the raw sampled RGB frames per (file, mtime, sample_fps) so re-tuning sensitivity/max_scenes is instant!
    fkey = (str(file), file.stat().st_mtime_ns, sample_fps)
    raw = _scenes_cache.get(fkey)
    if raw is None:
        ffmpeg = find_ffmpeg(config)
        if not ffmpeg:
            raise StudioError(_t("previews.no_ffmpeg"), code="no_ffmpeg")
        cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(file), "-an",
               "-vf", f"fps={sample_fps:.4f},scale=32:18:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=300, **_no_window())
        except (OSError, subprocess.SubprocessError) as exc:
            raise StudioError(_t("previews.scenes_failed", error=str(exc)[:300])) from exc
        if out.returncode != 0:
            err = (out.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
            raise StudioError(_t("previews.scenes_failed", error=err or f"ffmpeg {out.returncode}"))
        raw = out.stdout
        if len(_scenes_cache) > 12:
            _scenes_cache.clear()
        _scenes_cache[fkey] = raw

    scenes = _find_scenes_from_frames(raw, sample_fps, dur, ms, mx, sens)
    return {
        "duration": round(float(dur), 4),
        "scenes": scenes,
        "params": {"min_scene": ms, "max_scenes": mx, "sensitivity": sens,
                   "auto_min_scene": auto["min_scene"], "auto_max_scenes": auto["max_scenes"]},
    }


def cancel(root, name, rel):
    path = projects.project_dir(root, name)
    with _lock:
        job = _jobs.pop((str(path), rel), None)
    if job and job["state"] == "running":
        job["state"] = "cancelled"
        if job["proc"]:
            try:
                job["proc"].kill()
            except OSError:
                pass
    return {"state": "none"}


def remove(path: Path, rel):
    """Deletes the preview of a video and its segment thumbnails (the video was deleted)."""
    try:
        projects.safe_join(path, preview_rel(rel)).unlink()
    except (OSError, StudioError):
        pass
    try:
        for folder, ext in (("thumbs", ".mp4"), ("filmstrips", ".jpg")):
            thumbs = projects.safe_join(path, f"{PREVIEW_DIR}/{folder}/{rel}").parent
            prefix = Path(rel).name + "_"
            for item in thumbs.iterdir() if thumbs.is_dir() else ():
                if item.name.startswith(prefix) and item.name.endswith(ext):
                    item.unlink()
    except (OSError, StudioError):
        pass


_durations = {}


def video_duration(root, name, rel, config):
    """0.53.3: the length in seconds of a video of the project (ffmpeg), or None; cached by file and date."""
    _path, file = _video(root, name, rel)
    return duration_of(file, config)


def duration_of(file, config):
    key = (str(file), file.stat().st_mtime_ns)
    if key not in _durations:
        ffmpeg = find_ffmpeg(config)
        if not ffmpeg:
            raise StudioError(_t("previews.no_ffmpeg"), code="no_ffmpeg")
        _durations[key] = _duration(ffmpeg, file) or None
    return _durations[key]


def fit_segment(plan, duration):
    """0.53.3: the start or edited segment of a plan kept inside a video of `duration` seconds: an end after the
    video is brought back to its last frame, a start at or after that end back to 0. Returns what changed, or None."""
    sv = (plan or {}).get("start_video") or (plan or {}).get("edit_video")
    if not isinstance(sv, dict) or not duration:
        return None
    last = math.floor(float(duration) * 24 + 1e-6) / 24
    before = (sv.get("start"), sv.get("end"))
    end = sv.get("end")
    if end is None or float(end) > last + 1e-6:
        sv["end"] = round(last, 6)
    if float(sv.get("start") or 0) >= float(sv["end"]) - 1e-6:
        sv["start"] = 0
    if (sv.get("start"), sv.get("end")) == before:
        return None
    return {"start": sv.get("start"), "end": sv["end"], "duration": round(float(duration), 3)}


def _duration(ffmpeg, file):
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-i", str(file)], capture_output=True, text=True, timeout=60,
                             errors="replace", **_no_window())
    except (OSError, subprocess.SubprocessError):
        return 0
    found = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", out.stderr)
    return int(found[1]) * 3600 + int(found[2]) * 60 + float(found[3]) if found else 0


def _make(ffmpeg, file, target, job, cut, scale, crf):
    part = target.with_name(target.name[:-4] + ".part.mp4")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        total = float(cut[3]) if cut else _duration(ffmpeg, file)
        cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error", *cut[:2], "-i", str(file), *cut[2:], "-map", "0:v:0", "-map", "0:a:0?",
               "-vf", scale, "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart",
               "-progress", "pipe:1", "-nostats", str(part)]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", **_no_window())
        job["proc"] = proc
        errors = []
        reader = threading.Thread(target=lambda: errors.extend(proc.stderr.readlines()), daemon=True)
        reader.start()
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if key in ("out_time_us", "out_time_ms") and total > 0 and value.isdigit():
                job["progress"] = max(0.0, min(0.99, int(value) / 1e6 / total))
        proc.wait()
        reader.join(timeout=5)
        if job["state"] == "cancelled":
            return
        if proc.returncode != 0 or not part.is_file():
            raise RuntimeError("".join(errors[-5:]).strip() or f"ffmpeg {proc.returncode}")
        os.replace(part, target)
        job["progress"], job["state"] = 1, "done"
    except Exception as exc:  # noqa: BLE001 - reported to the page
        if job["state"] != "cancelled":
            job["state"], job["error"] = "error", _t("previews.failed", error=str(exc)[:400])
    finally:
        try:
            part.unlink()
        except OSError:
            pass
