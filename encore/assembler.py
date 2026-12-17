"""The final video made by Encore itself with ffmpeg, from the takes' previews (no new decoding of the latents,
no wait in ComfyUI's queue). It follows the plugin's assembly (H3 Plan - Assemble Final Video):

- picture: a « continue » clip loses its first frames (its context: a copy of the end of the clip before it); a new
  scene starts right after the clip before it (0.64: no lead-in, nothing cut);
  a start video « in the assembly » comes first, cut from its file and fitted to the size of the clips;
- sound: music video, the song on the timeline (the start video's own sound under it with « after the video »);
  free mode, the sound of each take joined like the picture (a « continue » clip keeps its own version of the
  overlap); an edited video with its original sound
  keeps that sound over the edited part.

Every take needs its preview, and ffmpeg (0.50: the plugin's assembly is not used any more).

0.62.1: at the cut between two clips that follow on, when one of them has its faces refined, the faces are blended
over the last frames before the cut (setting « faces_blend », 8 by default, 0 = none): a « continue » clip starts with
a copy of the end of the clip before it (its context, cut in the assembly), so these frames show the same moments on
both sides; inside the faces' masks (faces/<take>_mask.mp4, of either take), the end of the first clip passes into the
start of the next one, then the cut. Outside the faces, the picture of the first clip stays."""
from __future__ import annotations

import array
import os
import re
import subprocess
import threading
from pathlib import Path

from . import plan_core, previews, projects, takes
from .i18n import t as _t
from .projects import StudioError

FPS = plan_core.FPS
RATE = 48000
FACES_BLEND = 8           # 0.62.1: frames over which the refined faces are blended at a cut (setting faces_blend)


def faces_blend(config=None):
    try:
        return max(0, min(24, int((config if config is not None else projects.CONFIG or {}).get("faces_blend", FACES_BLEND))))
    except (TypeError, ValueError):
        return FACES_BLEND


def previews_of(project: Path, job):
    """The preview of each take of the job, or None when one is missing (0.55: an assembly made ×f takes the takes
    made larger, upscaled/; 0.61: a take whose faces were refined shows its refined version, faces/)."""
    from . import faces, vsr
    out = []
    for index in range(int(job.get("first") or 1), int(job["clips"]) + 1):
        take = (job.get("takes") or {}).get(str(index))
        if take and job.get("vsr"):
            mp4 = vsr.file_of(project, take, job["vsr"])
        else:       # 0.61: the faces refined, when they are
            mp4 = faces.video_of(project, index, take) if take else None
        if mp4 is None or not mp4.is_file():
            return None
        out.append(mp4)
    return out


def _pcm(ffmpeg, path, start=0.0, duration=None):
    """The sound of a file as stereo float samples at RATE (silence if it has none)."""
    cmd = [ffmpeg, "-v", "error", "-nostdin"]
    if start > 0:
        cmd += ["-ss", f"{start:.6f}"]
    if duration is not None:
        cmd += ["-t", f"{duration:.6f}"]
    cmd += ["-i", str(path), "-vn", "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"]
    done = subprocess.run(cmd, capture_output=True, **previews._no_window())
    samples = array.array("f")
    if done.returncode == 0:
        samples.frombytes(done.stdout[: len(done.stdout) // 4 * 4])
    return samples


def _fit(samples, frames_count):
    """Exactly ``frames_count`` stereo samples (cut, or padded with silence)."""
    want = 2 * frames_count
    if len(samples) >= want:
        return samples[:want]
    return samples + array.array("f", bytes(4 * (want - len(samples))))


def _at(frame):
    """Sample index of a timeline frame."""
    return int(round(frame / FPS * RATE))


def _put(buffer, start, samples):
    """Write stereo samples into the buffer from sample ``start`` (what passes its end is dropped)."""
    start = max(0, start)
    end = min(len(buffer) // 2, start + len(samples) // 2)
    if end > start:
        buffer[2 * start:2 * end] = samples[: 2 * (end - start)]


def build(project: Path, job, ffmpeg, target: Path, on_progress=None, procs=None):
    """Make the final video of an assembly job in ``target``; returns the report."""
    spec = job["spec"]
    plan = plan_core.normalize(spec["raw"])
    count = int(job["clips"])
    first = int(job.get("first") or 1)       # 0.53.9: a portion after a gap (clips first..count)
    rows = plan_core.timeline(plan)[first - 1:count]
    files = previews_of(project, job)
    if files is None:
        raise StudioError(_t("assembler.preview_missing"))
    width, height = (int(v) for v in job["size"])
    first_frame = plan_core.final_start(plan) if first == 1 else rows[0]["visible"]
    end_frame = rows[-1]["end"]
    total = end_frame - first_frame
    report = [f"assembled clips {first} to {count} of {len(plan['clips'])} with ffmpeg, from the takes' previews; takes: "
              + ", ".join(f"{i}={job['takes'][str(i)]}" for i in range(first, count + 1))]

    # ---- picture: the pieces, each with the frames it shows
    inputs, pieces = [], []          # pieces: (input index, first local frame, end local frame, needs fitting)
    sv = spec.get("start_video")
    start_spec = plan.get("start_video") if sv and first == 1 else None
    if start_spec:
        source = projects.safe_join(project, sv["video"])
        inputs.append(["-ss", f"{start_spec['start_frame'] / FPS:.6f}", "-t", f"{start_spec['frames'] / FPS + 1:.6f}", "-i", str(source)])
        pieces.append((0, 0, start_spec["frames"], True))
        report.append(f"starts with {start_spec['frames'] / FPS:.2f} s of the video '{start_spec['ref']}'")
    for row, mp4 in zip(rows, files):
        inputs.append(["-i", str(mp4)])
        skip = row["visible"] - row["raw_start"] if (pieces or row["index"] > 1) else 0
        pieces.append((len(inputs) - 1, skip, row["frames"], False))
    # 0.62.1: the faces blended at the cuts between clips that follow on (piece k: its first frames blended)
    offset = 1 if start_spec else 0
    blend = _faces_blends(project, job, rows, pieces, offset, faces_blend())
    fit_size = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
    graph, labels = [], []
    for k, (inp, a, b, fit) in enumerate(pieces):
        head = f"fps={FPS}," if fit else ""
        cut = blend.get(k + 1, (0,))[0]
        graph.append(f"[{inp}:v]{head}{fit_size},"
                     f"trim=start_frame={a}:end_frame={b - cut},setpts=PTS-STARTPTS,setsar=1,format=yuv420p[v{k}]")
        labels.append((f"v{k}", b - cut - a))
        if cut:
            n, masks = blend[k + 1]
            b_inp, b_skip = pieces[k + 1][0], pieces[k + 1][1]
            ins = {}
            for key, path in (("a", files[k - offset]), ("b", files[k + 1 - offset])):
                inputs.append(["-i", str(path)]); ins[key] = len(inputs) - 1
            mask_labels = []
            for side, path in masks:
                inputs.append(["-i", str(path)])
                lo, hi = (b - n, b) if side == "a" else (b_skip - n, b_skip)
                graph.append(f"[{len(inputs) - 1}:v]extractplanes=y,lut=c0='clip((val-16)*255/219,0,255)',{fit_size},"
                             f"trim=start_frame={lo}:end_frame={hi},setpts=PTS-STARTPTS,format=gray[m{k}{side}]")
                mask_labels.append(f"m{k}{side}")
            if len(mask_labels) == 2:
                graph.append(f"[{mask_labels[0]}][{mask_labels[1]}]blend=all_mode=lighten[m{k}u]")
                union = f"m{k}u"
            else:
                union = mask_labels[0]
            graph.append(f"[{ins['a']}:v]{fit_size},trim=start_frame={b - n}:end_frame={b},setpts=PTS-STARTPTS,setsar=1,format=yuv420p[ta{k}]")
            graph.append(f"[{ins['b']}:v]{fit_size},trim=start_frame={b_skip - n}:end_frame={b_skip},setpts=PTS-STARTPTS,setsar=1,"
                         f"format=yuv420p[tb{k}]")
            graph.append(f"[{union}]geq=lum='p(X,Y)*(N+1)/{n + 1}'[mr{k}];[tb{k}][mr{k}]alphamerge[tba{k}];"
                         f"[ta{k}][tba{k}]overlay=format=yuv420:shortest=1,setsar=1,format=yuv420p[t{k}]")
            labels.append((f"t{k}", n))
    if blend:
        report.append("faces blended over " + ", ".join(f"{n} frames before clip {rows[k - offset]['index']}" for k, (n, _m) in sorted(blend.items())))
    graph.append("".join(f"[{label}]" for label, _n in labels) + f"concat=n={len(labels)}:v=1:a=0[vout]")
    video_out = "vout"

    # ---- sound, at RATE, over the timeline from first_frame
    if plan["mode"] == "free":
        buffer = array.array("f", bytes(4 * 2 * _at(end_frame)))
        start_sound = None
        if start_spec:
            source = projects.safe_join(project, sv["video"])
            start_sound = _fit(_pcm(ffmpeg, source, start_spec["start_frame"] / FPS, start_spec["frames"] / FPS),
                               _at(start_spec["frames"]))
        for row, mp4 in zip(rows, files):
            begin, end = _at(row["raw_start"]), _at(row["end"])
            own = _fit(_pcm(ffmpeg, mp4), end - begin)
            if row["index"] == 1 and start_sound is not None:
                _put(buffer, 0, start_sound)
            _put(buffer, begin, own)
        sound = buffer[2 * _at(first_frame):]
        edit = plan.get("edit_video")
        if edit and spec.get("edit_video"):
            spans = _edit_audio_spans(plan, count, first_frame, end_frame)
            if spans:
                source = projects.safe_join(project, spec["edit_video"]["video"])
                for tl_a, tl_b, src_a, src_b in spans:
                    off_a, off_b = _at(tl_a - first_frame), _at(tl_b - first_frame)
                    original = _fit(_pcm(ffmpeg, source, src_a / FPS, (src_b - src_a) / FPS), off_b - off_a)
                    _put(sound, off_a, original)
                edited_count = sum(1 for sl in plan_core.edit_slices(plan)[:count] if sl is not None)
                if len(spans) == 1 and spans[0][0] == first_frame and edited_count == count:
                    report.append(f"sound: the original sound of the video '{edit['ref']}'")
                elif len(spans) == 1 and spans[0][0] == first_frame:
                    report.append(f"sound: the original sound of the video '{edit['ref']}' "
                                  f"until {spans[0][1] / FPS:.2f} s, then the generated sound")
                else:
                    desc = ", ".join(f"{a / FPS:.2f}–{b / FPS:.2f} s" for _ta, _tb, a, b in spans)
                    report.append(f"sound: the original sound of '{edit['ref']}' ({desc})"
                                  + (" + generated sound on unedited clips" if edited_count < count else ""))
        if "sound:" not in " ".join(report):
            report.append("sound: the sound of the takes")
    else:
        song = projects.safe_join(project, spec.get("song") or "")
        if not song.is_file():
            raise StudioError(_t("engine.song_not_found", v0=spec.get("song")))
        begin = (first_frame - plan_core.song_offset(plan)) / FPS
        sound = array.array("f", bytes(4 * 2 * _at(total)))
        lead = _at(-begin * FPS) if begin < 0 else 0
        _put(sound, lead, _pcm(ffmpeg, song, max(0.0, begin), total / FPS - lead / RATE))
        if start_spec and start_spec.get("song") == "after_video":
            source = projects.safe_join(project, sv["video"])
            _put(sound, 0, _fit(_pcm(ffmpeg, source, start_spec["start_frame"] / FPS, start_spec["frames"] / FPS),
                                _at(start_spec["frames"])))
        report.append("sound: the song")
    sound = _fit(sound, _at(total))

    # ---- one encoding
    target.parent.mkdir(parents=True, exist_ok=True)
    raw_audio = target.with_name(target.name + ".pcm")
    part = target.with_name(target.stem + ".part.mp4")
    raw_audio.write_bytes(sound.tobytes())
    crf = int(job.get("crf") or (spec.get("settings") or {}).get("crf") or 19)
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-v", "error"]
    for item in inputs:
        cmd += item
    cmd += ["-f", "f32le", "-ar", str(RATE), "-ac", "2", "-i", str(raw_audio),
            "-filter_complex", ";".join(graph), "-map", f"[{video_out}]", "-map", f"{len(inputs)}:a",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(part)]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                                **previews._no_window())
        if procs is not None:
            procs[job["id"]] = proc
        errors = []
        reader = threading.Thread(target=lambda: errors.extend(proc.stderr.readlines()), daemon=True)
        reader.start()
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            if key in ("out_time_us", "out_time_ms") and value.isdigit() and on_progress:
                on_progress(min(0.99, int(value) / 1e6 / max(0.001, total / FPS)))
        proc.wait()
        reader.join(timeout=5)
        if proc.returncode != 0 or not part.is_file():
            raise StudioError(_t("assembler.failed", error=("".join(errors[-6:]).strip() or f"ffmpeg {proc.returncode}")[:600]))
        os.replace(part, target)
    finally:
        if procs is not None:
            procs.pop(job["id"], None)
        for leftover in (raw_audio, part):
            try:
                leftover.unlink()
            except OSError:
                pass
    report.append(f"{total} frames ({total / FPS:.2f} s), {width}x{height}, crf {crf}")
    return "; ".join(report)


def _faces_blends(project: Path, job, rows, pieces, offset, count):
    """{piece index: (frames, [(side, mask file)])}: the cuts where the faces are blended — a clip that continues the
    one before it (its context: the same moments), one of the two with its faces refined (its mask); as many frames as
    asked, no more than the context nor the frames the first one shows."""
    from . import faces
    out = {}
    if not count:
        return out
    for k in range(offset + 1, len(pieces)):
        row, before = rows[k - offset], rows[k - offset - 1]
        if not row["continue"] or not row["context"] or before["end"] != row["visible"]:
            continue
        a_take, b_take = (job.get("takes") or {}).get(str(before["index"])), (job.get("takes") or {}).get(str(row["index"]))
        masks = [(side, faces.mask_of(project, take)) for side, take in (("a", a_take), ("b", b_take))
                 if take and faces.mask_of(project, take).is_file() and faces.file_of(project, take).is_file()]
        n = min(count, int(pieces[k][1]), int(pieces[k - 1][2]) - int(pieces[k - 1][1]) - 1)
        if masks and n > 0:
            out[k] = (n, masks)
    return out


def _edit_audio_spans(plan, count: int, first_frame: int, end_frame: int):
    """Merged (tl_start, tl_end, src_start, src_end) frame spans of original audio to overlay on the timeline.
    Adjacent clips whose source frames are contiguous are merged into a single ffmpeg read."""
    rows = plan_core.timeline(plan)[:count]
    slices = plan_core.edit_slices(plan)[:count]
    spans = []
    for row, sl in zip(rows, slices):
        if sl is None:
            continue
        tl_a = max(row["visible"], first_frame)
        tl_b = min(row["end"], end_frame)
        if tl_b <= tl_a:
            continue
        src_a = sl["vis_start"] + (tl_a - row["visible"])
        src_b = src_a + (tl_b - tl_a)
        if spans and spans[-1][1] == tl_a and spans[-1][3] == src_a:
            spans[-1] = (spans[-1][0], tl_b, spans[-1][2], src_b)
        else:
            spans.append((tl_a, tl_b, src_a, src_b))
    return spans


def ready_for(project: Path, job, config):
    """(ffmpeg, None) when Encore can assemble this job, else (None, why) (0.50: it is the only way)."""
    ffmpeg = previews.find_ffmpeg(config)
    if not ffmpeg:
        return None, _t("assembler.no_ffmpeg")
    if previews_of(project, job) is None:
        return None, _t("assembler.take_without_preview")
    if not re.match(r"^[0-9]+x[0-9]+$", f"{job['size'][0]}x{job['size'][1]}"):
        return None, _t("assembler.unknown_size")
    return ffmpeg, None
