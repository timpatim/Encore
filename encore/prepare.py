"""Encore - the files a generation sends to ComfyUI, prepared beforehand with ffmpeg (0.50).

ComfyUI does all the inference; Encore only cuts and rewrites files, as the ComfyUI-H3-ClipPlan plugin did inside its
own node before:
- a voice cut to H3's limits (2 to 15 s each, 15 s in all);
- the song with silence before it, when it starts later than the plan;
- a piece of a video (the end of the start video, the slice an edited clip covers), at the branch size (resized to
  cover it, cropped in the middle), at 24 fps, with its sound.

Each prepared file is kept in the project (cache/comfy/), named after what made it: it is made once.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from . import plan_core
from .i18n import t as _t
from .projects import StudioError

FPS = plan_core.FPS
START_CONTEXT_SOURCE = 90      # frames of the start video given to continue it (17k + 5, on the audio grid)


def _no_window():
    import os
    return {"creationflags": 0x08000000} if os.name == "nt" else {}


def _run(cmd, what):
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=1800, **_no_window())
    except (OSError, subprocess.SubprocessError) as exc:
        raise StudioError(_t("prepare.ffmpeg_failed", what=what, error=str(exc))) from exc
    if done.returncode != 0:
        raise StudioError(_t("prepare.ffmpeg_failed", what=what, error=done.stderr.decode("utf-8", "replace").strip()[-300:]))
    return done


def _cache(project: Path, key, ext):
    folder = project / "cache" / "comfy"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / (hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:20] + ext)


def probe(ffmpeg, file: Path):
    """(duration in seconds or None, has sound)."""
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-i", str(file)], capture_output=True, text=True, errors="replace",
                             timeout=60, **_no_window())
    except (OSError, subprocess.SubprocessError):
        return None, False
    found = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", out.stderr)
    duration = int(found.group(1)) * 3600 + int(found.group(2)) * 60 + float(found.group(3)) if found else None
    return duration, "Audio:" in out.stderr


def need_ffmpeg(ffmpeg, what):
    if not ffmpeg:
        raise StudioError(_t("prepare.no_ffmpeg", what=what))


def voices(ffmpeg, project: Path, items):
    """items: [(name, file, sha)] the clip's voices in order. Each one cut to H3's limits: at least 2 s, and its
    share of 15 s. Returns [(file to send, sha of that file)] and the notes."""
    if not items:
        return [], []
    need_ffmpeg(ffmpeg, _t("prepare.what_voices"))
    budget = plan_core.VOICE_TOTAL_SECONDS / len(items)
    out, notes = [], []
    for name, file, sha in items:
        seconds, _sound = probe(ffmpeg, file)
        if seconds is None:
            raise StudioError(_t("prepare.cannot_read", file=Path(file).name))
        if seconds < plan_core.VOICE_MIN_SECONDS:
            raise StudioError(_t("prepare.voice_too_short", name=name, seconds=f"{seconds:.1f}",
                                 minimum=f"{plan_core.VOICE_MIN_SECONDS:.0f}"))
        keep = min(seconds, budget)
        target = _cache(project, ("voice", sha, round(keep, 3)), ".wav")
        if not target.is_file():
            tmp = target.with_suffix(".part.wav")
            _run([ffmpeg, "-v", "error", "-y", "-i", str(file), "-t", f"{keep:.3f}", "-vn", "-ac", "2", "-c:a", "pcm_s16le",
                  str(tmp)], _t("prepare.what_voice", name=name))
            tmp.replace(target)
        if keep < seconds - 0.05:
            notes.append(_t("prepare.voice_cut", name=name, seconds=f"{keep:.1f}"))
        out.append(target)
    return out, notes


def shifted_song(ffmpeg, project: Path, song: Path, sha, offset_frames: int, pad_frames: int = 0):
    """The song as heard on the timeline of the plan: offset_frames of silence first; 0.56: with pad_frames (the tail
    of Geiru drop), a second of silence after its end too (a last clip made longer goes past it)."""
    if offset_frames <= 0 and pad_frames <= 0:
        return song
    need_ffmpeg(ffmpeg, _t("prepare.what_song"))
    target = _cache(project, ("song", sha, int(offset_frames)) + (("pad", 1),) * bool(pad_frames > 0), ".wav")
    if not target.is_file():
        filters = []
        if offset_frames > 0:
            filters.append(f"adelay={int(round(offset_frames / FPS * 1000))}:all=1")
        if pad_frames > 0:
            filters.append(f"apad=pad_dur={max(1.0, pad_frames / FPS + 0.25):.3f}")
        tmp = target.with_suffix(".part.wav")
        _run([ffmpeg, "-v", "error", "-y", "-i", str(song), "-vn", "-ac", "2", "-af", ",".join(filters), "-c:a", "pcm_s16le",
              str(tmp)], _t("prepare.what_song"))
        tmp.replace(target)
    return target


# --------------------------------------------------------------------------- 0.58: the silent end buffer (free mode)
SILENT_FADE_FRAMES = 2      # the sound of the planned part fades into the silence of the buffer over these frames
AUDIO_HZ = 40               # H3's audio latent: time steps per second


def _audio_mask(frames, context, tail, feather, fade):
    """The sound's denoise mask, one value per audio step of the whole clip (0 = keep, 1 = generate): the context
    (MultiRef's own mask: kept, the last ``feather`` steps released along a half-cosine), the planned part generated,
    a short fade, the buffer kept (its silence)."""
    import math
    total = int(round((frames + tail) / FPS * AUDIO_HZ))
    ctx = int(round(context / FPS * AUDIO_HZ)) if context else 0
    end = int(round(frames / FPS * AUDIO_HZ))
    ramp = max(1, int(round(fade / FPS * AUDIO_HZ)))
    feather = max(0, min(int(feather), ctx))
    out = []
    for t in range(total):
        if t < ctx - feather:
            v = 0.0
        elif t < ctx:
            i = t - (ctx - feather) + 1
            v = 0.5 - 0.5 * math.cos(math.pi * i / feather)
        elif t >= end:
            v = 0.0
        elif t >= end - ramp:
            v = (end - t) / (ramp + 1)
        else:
            v = 1.0
        out.append(v)
    return out


def silent_tail(ffmpeg, project: Path, frames: int, context: int, tail: int, feather: int = 8, fade: int = SILENT_FADE_FRAMES):
    """0.58: what makes the end buffer of a free clip silent (frames: the planned part, context included; tail: the
    frames after it): a silent wav of the whole length (the target's sound is replaced by it, encoded by H3's audio
    VAE) and a mask video, one picture per frame (white = generate the sound, black = keep it), which
    MiniMaxH3SetAVNoiseMask resamples to the audio steps."""
    import wave
    total = int(frames) + int(tail)
    steps = int(round(total / FPS * AUDIO_HZ))
    silence = _cache(project, ("silence", steps), ".wav")
    if not silence.is_file():
        tmp = silence.with_suffix(".part.wav")
        with wave.open(str(tmp), "wb") as out:
            out.setnchannels(2); out.setsampwidth(2); out.setframerate(32000)
            out.writeframes(b"\0" * (steps * 800 * 4))       # 800 samples per audio step at 32 kHz
        tmp.replace(silence)
    mask = _cache(project, ("silent_tail_mask", int(frames), int(context), int(tail), int(feather), int(fade)), ".mp4")
    if not mask.is_file():
        need_ffmpeg(ffmpeg, _t("prepare.what_mask"))
        values = _audio_mask(int(frames), int(context), int(tail), int(feather), int(fade))
        pictures = bytearray()
        side = 16
        for f in range(total):       # the audio step under the middle of the frame (what a linear resampling reads)
            t = min(len(values) - 1, max(0, int(round((f + 0.5) * len(values) / total - 0.5))))
            pictures += bytes([int(round(255 * values[t]))]) * (side * side * 3)
        tmp = mask.with_suffix(".part.mp4")
        proc = subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{side}x{side}", "-r", "24",
                               "-i", "-", "-c:v", "libx264rgb", "-crf", "0", "-pix_fmt", "rgb24", str(tmp)],
                              input=bytes(pictures), capture_output=True)
        if proc.returncode != 0 or not tmp.is_file():
            raise StudioError(_t("prepare.ffmpeg_failed", what=_t("prepare.what_mask"), error=proc.stderr.decode("utf-8", "replace")[-400:]))
        tmp.replace(mask)
    return silence, mask


def locked_audio_mask(ffmpeg, project: Path, total_frames: int) -> Path:
    """0.73: all-black mask video (value 0 = keep the draft's audio untouched during pass-2 refinement)."""
    total = max(1, int(total_frames))
    mask = _cache(project, ("locked_audio_mask", total), ".mp4")
    if not mask.is_file():
        need_ffmpeg(ffmpeg, _t("prepare.what_mask"))
        side = 16
        pictures = bytes(total * side * side * 3)
        tmp = mask.with_suffix(".part.mp4")
        proc = subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{side}x{side}", "-r", "24",
                               "-i", "-", "-c:v", "libx264rgb", "-crf", "0", "-pix_fmt", "rgb24", str(tmp)],
                              input=pictures, capture_output=True)
        if proc.returncode != 0 or not tmp.is_file():
            raise StudioError(_t("prepare.ffmpeg_failed", what=_t("prepare.what_mask"), error=proc.stderr.decode("utf-8", "replace")[-400:]))
        tmp.replace(mask)
    return mask


def lock_values(total, context, insert, free, feather=8):
    """0.63 (« refaire en gardant la suite »): the denoise masks of a take kept at both ends (0 = keep, 1 = generate):
    (video: one value per latent step, audio: one value per audio step). total: frames of the take (tail included),
    context: frames continued at its start (0: none), insert: the frame where the end kept starts. The sound: the
    start's context released along a half-cosine over its last ``feather`` steps (as MultiRef does), the end kept
    after a mirrored release; a music video keeps all its sound (the song)."""
    import math
    from .workflows import latent_frames
    steps = latent_frames(int(total))
    start = latent_frames(int(context)) if context else 0
    end = int(insert) // 17 * 5
    video = [0.0 if (k < start or k >= end) else 1.0 for k in range(steps)]
    count = int(round(int(total) / FPS * AUDIO_HZ))
    if not free:
        return video, [0.0] * count
    ctx = int(round(int(context) / FPS * AUDIO_HZ)) if context else 0
    ins = int(round(int(insert) / FPS * AUDIO_HZ))
    f_start, f_end = max(0, min(int(feather), ctx)), max(0, min(int(feather), count - ins))
    audio = []
    for t in range(count):
        if t < ctx - f_start:
            v = 0.0
        elif t < ctx:
            v = 0.5 - 0.5 * math.cos(math.pi * (t - (ctx - f_start) + 1) / f_start)
        elif t >= ins + f_end:
            v = 0.0
        elif t >= ins:
            v = 0.5 + 0.5 * math.cos(math.pi * (t - ins + 1) / f_end)
        else:
            v = 1.0
        audio.append(v)
    return video, audio


def lock_masks(ffmpeg, project: Path, total, context, insert, free, feather=8):
    """0.63: lock_values as two small videos, one picture per value (MultiRef's mask node resamples a mask to the
    stream's length: the same length leaves it as it is): (video mask, audio mask)."""
    video, audio = lock_values(total, context, insert, free, feather)
    out = []
    for kind, values in (("video", video), ("audio", audio)):
        mask = _cache(project, ("lock_mask", kind, [round(v, 4) for v in values]), ".mp4")
        if not mask.is_file():
            need_ffmpeg(ffmpeg, _t("prepare.what_mask"))
            side = 16
            pictures = b"".join(bytes([int(round(255 * v))]) * (side * side * 3) for v in values)
            tmp = mask.with_suffix(".part.mp4")
            proc = subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{side}x{side}", "-r", "24",
                                   "-i", "-", "-c:v", "libx264rgb", "-crf", "0", "-pix_fmt", "rgb24", str(tmp)],
                                  input=pictures, capture_output=True)
            if proc.returncode != 0 or not tmp.is_file():
                raise StudioError(_t("prepare.ffmpeg_failed", what=_t("prepare.what_mask"),
                                     error=proc.stderr.decode("utf-8", "replace")[-400:]))
            tmp.replace(mask)
        out.append(mask)
    return out[0], out[1]


def video_piece(ffmpeg, project: Path, video: Path, sha, start_frame: int, frames: int, width: int, height: int,
                sound: bool):
    """frames pictures of a video from start_frame (24 fps timeline), resized to cover width x height and cropped in
    the middle, with its sound (stereo) when asked; a .mkv file (lossless enough, any sound codec)."""
    need_ffmpeg(ffmpeg, _t("prepare.what_video"))
    target = _cache(project, ("video", sha, int(start_frame), int(frames), int(width), int(height), bool(sound)), ".mkv")
    if not target.is_file():
        tmp = target.with_suffix(".part.mkv")
        cmd = [ffmpeg, "-v", "error", "-y", "-ss", f"{start_frame / FPS:.6f}", "-i", str(video),
               "-vf", f"fps={FPS},scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height}",
               "-frames:v", str(int(frames)), "-c:v", "libx264", "-preset", "veryfast", "-crf", "8", "-pix_fmt", "yuv420p"]
        cmd += (["-t", f"{frames / FPS:.6f}", "-ac", "2", "-c:a", "pcm_s16le"] if sound else ["-an"])
        _run(cmd + [str(tmp)], _t("prepare.what_video"))
        tmp.replace(target)
    return target
