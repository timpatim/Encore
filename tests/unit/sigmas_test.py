"""0.54: the noise levels Encore computes (sigmas.py): ComfyUI's « simple » schedule with the video sigma shift, and
the end softened like « H3 Sigmas Tail »; the workflow sends them with ManualSigmas."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from encore import sigmas, workflows  # noqa: E402

fails = []


def check(label, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + label + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        fails.append(label)


base = sigmas.simple_sigmas(12.0, 8)
check("simple, shift 12, 8 steps: 100 99 97 95 92 88 80 63 then 0 (the levels ComfyUI gives)",
      [round(v * 100) for v in base] == [100, 99, 97, 95, 92, 88, 80, 63, 0], [round(v * 100, 2) for v in base])
check("…the last level before 0 is 0.6316 (12 × 0.125 / 2.375)", abs(base[7] - 1.5 / 2.375) < 1e-12, base[7])
check("shift 1: plain linear steps", [round(v, 4) for v in sigmas.simple_sigmas(1.0, 4)] == [1.0, 0.75, 0.5, 0.25, 0.0])
soft = sigmas.tail(base, 3, 0.5)
check("tail 3 at 0.5: only the last 3 levels before 0 move", soft[:5] == base[:5] and soft[-1] == 0.0
      and all(soft[i] > base[i] for i in (5, 6, 7)), soft)
check("…lifted toward the level before them, order kept", all(soft[i] < soft[i - 1] for i in range(1, len(soft))), soft)
anchor = base[4]
check("…by the formula anchor × (old / anchor)^(1/1.5)", abs(soft[7] - anchor * (base[7] / anchor) ** (1 / 1.5)) < 1e-12, soft[7])
check("strength 0 changes nothing", sigmas.tail(base, 3, 0.0) == base)
check("clean_tail: defaults, bounds", sigmas.clean_tail(None) == {"enabled": False, "steps": 3, "strength": 0.5}
      and sigmas.clean_tail({"enabled": 1, "steps": 99, "strength": -4}) == {"enabled": True, "steps": 6, "strength": 0.05})
on = {"enabled": True, "steps": 3, "strength": 0.5}
check("applies: on, simple, no upscale", sigmas.why_off(on, {"scheduler": "simple"}, None) is None)
check("…not with the latent upscale, not with another scheduler, not off",
      sigmas.why_off(on, {"scheduler": "simple"}, {"x": 1}) == "upscale" and sigmas.why_off(on, {"scheduler": "karras"}, None) == "scheduler"
      and sigmas.why_off(dict(on, enabled=False), {"scheduler": "simple"}, None) == "off")

# the workflow: ManualSigmas in place of BasicScheduler
settings = {"unet_name": "h3.safetensors", "weight_dtype": "default", "attention": "", "loras": [], "shift_video": 12.0,
            "shift_audio": 3.0, "clip_name": "t5.safetensors", "clip_type": "minimax_h3", "video_vae": "v.safetensors",
            "audio_vae": "a.safetensors", "sampler_name": "res_multistep", "scheduler": "simple", "steps": 8,
            "width": 960, "height": 544, "kj_preview": False, "crf": 19}
job = {"settings": settings, "mode": "free", "prompt": "x", "length": 209, "ref_image_size": "max", "seed": 1, "images": [],
       "voices": [], "song": None, "clip_start": 0, "context": 0, "feather": 8, "source": None, "edit": None,
       "save_prefix": "p/takes/t", "preview_prefix": "p/previews/t", "names": workflows.ref_inputs({}), "upscale": None, "context_latent": 0}
try:
    plain = workflows.clip_workflow(dict(job))
    check("without: BasicScheduler", plain["24"]["class_type"] == "BasicScheduler", plain["24"])
    made = workflows.clip_workflow(dict(job, sigmas=sigmas.schedule(on, settings)))
    check("with: ManualSigmas with the softened levels", made["24"]["class_type"] == "ManualSigmas"
          and [round(float(x), 4) for x in made["24"]["inputs"]["sigmas"].split(",")] == [round(v, 4) for v in soft], made["24"])
    check("…the sampler takes them", made["25"]["inputs"]["sigmas"] == ["24", 0])
except Exception as exc:          # the job fields the workflow reads may grow: say which one
    check("the workflow is built", False, repr(exc))

print(f"\n{'all passed' if not fails else str(len(fails)) + ' failed'}")
sys.exit(1 if fails else 0)
