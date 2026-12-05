"""Encore - the noise levels of a generation, computed by Encore (0.54).

« Adoucir la fin du débruitage » (a setting of the branch): H3's schedule ends with one large step (about 0.63 to
0 with 8 steps), and that step settles nearly all of the fine detail; down a chain each clip comes out a little
crisper than the frames it continues, which reads as aging on faces. The last few levels before 0 are lifted
toward the level just before them, so the last step starts from a slightly noisier point. The formula is the one
of « H3 Sigmas Tail » (ComfyUI-H3-Motion-Context, NikoDemon80):

    new = anchor * (old / anchor) ** (1 / (1 + strength))

Encore computes the whole schedule itself and sends it with ComfyUI's ManualSigmas, in place of BasicScheduler:
only for the « simple » scheduler, which is reproduced here exactly (ComfyUI's simple_scheduler over the table of
ModelSamplingDiscreteFlow with the video sigma shift).
"""
from __future__ import annotations

TIMESTEPS = 1000            # ModelSamplingDiscreteFlow's table
DEFAULT_TAIL = {"enabled": False, "steps": 3, "strength": 0.5}
TAIL_STEPS = (1, 6)
TAIL_STRENGTH = (0.05, 2.0)


def time_snr_shift(shift: float, t: float) -> float:
    """ComfyUI's flow sigma of a time t in [0, 1] with a sigma shift."""
    if shift == 1.0:
        return t
    return shift * t / (1 + (shift - 1) * t)


def simple_sigmas(shift: float, steps: int):
    """The schedule BasicScheduler gives with « simple » and denoise 1: steps levels, then 0."""
    steps = int(steps)
    table = [time_snr_shift(float(shift), (i + 1) / TIMESTEPS) for i in range(TIMESTEPS)]
    ss = TIMESTEPS / steps
    return [table[-(1 + int(x * ss))] for x in range(steps)] + [0.0]


def tail(values, tail_steps: int, strength: float):
    """The schedule with its last tail_steps levels before the final 0 lifted (H3 Sigmas Tail). The first level,
    the levels before the tail and the final 0 do not move; order is kept."""
    v = [float(x) for x in values]
    if abs(float(strength)) < 1e-9:
        return v
    end = len(v) - 1 if v and v[-1] == 0.0 else len(v)
    start = max(1, end - int(tail_steps))
    if start >= end:
        return v
    anchor = v[start - 1]
    if anchor <= 0:
        return v
    p = 1.0 / (1.0 + float(strength))
    out = list(v)
    for i in range(start, end):
        out[i] = anchor * (max(v[i], 0.0) / anchor) ** p
    for i in range(start, end):
        if out[i] >= out[i - 1]:
            out[i] = out[i - 1] * 0.999
    return out


def clean_tail(value):
    """A complete setting: {"enabled", "steps", "strength"} (the known keys of value over the defaults, bounded)."""
    out = dict(DEFAULT_TAIL)
    if isinstance(value, dict):
        if "enabled" in value:
            out["enabled"] = bool(value["enabled"])
        try:
            if "steps" in value:
                out["steps"] = min(TAIL_STEPS[1], max(TAIL_STEPS[0], int(value["steps"])))
            if "strength" in value:
                out["strength"] = round(min(TAIL_STRENGTH[1], max(TAIL_STRENGTH[0], float(value["strength"]))), 3)
        except (TypeError, ValueError):
            pass
    return out


def why_off(tail_setting, settings, upscale) -> str | None:
    """Why the setting does nothing for a generation (a short code), or None when it applies."""
    if not tail_setting.get("enabled"):
        return "off"
    if upscale:
        return "upscale"
    if (settings.get("scheduler") or "simple") != "simple":
        return "scheduler"
    return None


def schedule(tail_setting, settings):
    """The levels sent to ManualSigmas for a generation with the setting on."""
    base = simple_sigmas(float(settings.get("shift_video") or 1.0), int(settings.get("steps") or 8))
    return tail(base, tail_setting["steps"], tail_setting["strength"])
