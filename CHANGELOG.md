# Changelog

Versions of Encore (called H3 Studio up to 0.16). Each version is delivered as `Encore_vX.Y.zip`.
Since 0.50, Encore no longer needs the ComfyUI plugin ComfyUI-H3-ClipPlan (up to 0.49: 4.0 or newer).

## 0.74.1

- **Context-aware ETA estimation (resolution in MP, sampler, steps, and `draft_upscale` tracking).**
  - `timings.json` now records `mp`, `steps`, `sampler`, `attention`, and `draft_upscale` per generation (keeping up to 120 clip entries and 60 for other job types; fully backward-compatible with existing `timings.json` files).
  - Estimation filters comparable runs (same sampler/attention and MP within ±15%) so switching from e.g. `0.6 MP` to `0.98 MP` or changing sampler immediately uses accurate timings instead of mixing unrelated runs; unseen resolutions extrapolate super-linearly across known MP buckets (clamped exponent `[0, 1.2]`).
  - Fixed `draft_upscale` ETA tracking: jobs record actual pass-2 step count and sampler, and websocket progress tracks ComfyUI node `75` alongside node `25` so live speed recalculation works from step 1 and shares per-step timings with normal clips at the same resolution.

## 0.74.0

- **Diffusion model, full LoRA stack, and sampling settings moved to each branch.**
  - Each branch now owns its own `unet_name`, `weight_dtype`, full `loras` stack (with per-LoRA enabled checkboxes), and sampling settings (`attention`, `sampler_name`, `scheduler`, `steps`, `shift_video`, `shift_audio`) — making each branch an independent test bench for comparing models, LoRAs, and samplers side by side.
  - Project Settings keeps project-wide essence (mode, video, song, context), previews (`crf`, live preview), and shared models (`clip_name`, `clip_type`, `video_vae`, `audio_vae`); Default Settings still stores all fields to initialize the first branch of new projects.
  - The Launch Panel (`New take` / `Next clip`) now displays the full LoRA stack (pre-filled from the branch or forked take) so any LoRA can be toggled, adjusted, or replaced for a single take.
  - Transparent migration on existing projects: pre-0.74 branches automatically inherit the project's diffusion model, sampling, and merged `project + branch` LoRAs without invalidating any existing take.

## 0.73.3

- **Takes graph: adjacent alternative takes stay on the same row.**
  - Omitted the full-column dashed `+ clip following` slot box on non-master-line takes between existing clips of the
    plan (kept on the master line and after the last clip of the plan; each take's hover `+ next clip` button remains
    available). Adjacent forks (e.g. clips 17 and 18) no longer push each other down onto separate rows.

## 0.73.2

- **Fixed draft-upscale ComfyUI crash (`'list' object has no attribute 'unbind'`).**
  - `MiniMaxH3MotionContextLoadLatent` intentionally returns a plain `[video, audio]` list rather than a `NestedTensor`,
    which `LTXVSeparateAVLatent` cannot unbind.
  - Encore now splits the saved draft `.safetensors` into stock ComfyUI `.latent` files (`latent_tensor` +
    `latent_format_version_0`) via `latents.split_to_comfy_latents` and loads them with ComfyUI's built-in `LoadLatent`
    node directly into the upscaler and `LTXVConcatAVLatent`.

## 0.73.1

- **Fixed « New take » error `the plan chosen does not go through this take of clip N`.**
  - `_compose_launch_plan` in `encore/engine.py` now passes the explicit `after` take for `index - 1` into
    `plans.plan_of(..., prefer=...)` (and skips the mismatch check when `after` is omitted for a standalone new scene),
    preventing false rejections when forking a new-scene clip (`✂`) whose predecessor differs from the currently saved
    `selection.json` (or lives on another branch).
  - `plans.predecessor_of` now also falls back to `record.parent` (matching `takes.predecessor`), and pending queue
    records expose `draft_upscale` metadata.

## 0.73.0

- **Draft-to-target resolution branch upscale (latent upscale + pass 2 only).**
  - In **Duplicate branch**, added **"upscale to a new resolution"** (`how="upscale"`): creates a new branch at a higher
    resolution (e.g. `0.6 MP → 0.9 MP`), carrying over the selected clips as pending drafts backed by their existing
    `.safetensors` latents (hardlinked/copied under `store/draft_upscale/<branch>/`).
  - Pending draft clips appear on the new branch's master line with their lower-res preview video, an amber dashed border,
    a `⇧ to regenerate` badge, and a `source → target` resolution pill (plus a pending count pill in the branch header).
  - Regenerating a pending clip (individually or sequentially via `▶▶`) skips pass 1 completely, upscales the saved draft
    latent with the locked upscaler (`LBH 3D` / `LBH 2D` / `ComfyUI`), splices the already-refined high-res context frames
    when continuing the previous clip, locks the draft's audio by default in free mode (optional), and runs only the pass-2
    diffusion steps (`ManualSigmas`).
  - Upscale parameters and target resolution are locked for the branch; once regenerated, each high-res take replaces its
    pending draft cell in place while retaining its link to the draft latent so **New take** can retry pass 2 with another
    seed. Any new clips added afterwards generate normally at the new branch's resolution.

## 0.72.1

- **Takes graph: compact per-column contour layout (fixes staircase vertical offset).**
  - Replaced the global subtree bounding-box height calculation (`sizeOf`/`place`) in `ui/plan_takes_ui.js` with a
    per-column contour layout (`layoutForest`). Disjoint alternative takes along the master line now share the same row
    right below the master plan instead of cascading downward in a staircase from right to left, while preserving a
    straight master line, zero card overlaps, and zero edge crossings.

## 0.72.0

- **New subject kind `scene` (scene inspiration reference, non-anchored).**
  - Added `scene` to `SUBJECT_KINDS` (`🎬 scene (inspiration)`), described to H3 as *"a scene reference (setting,
    characters, lighting and atmosphere)"* with default retention **`partially_preserved`** (preserving the room,
    characters' appearance, lighting and atmosphere while letting camera angle, framing, positions and motion move
    freely instead of freezing the frame like an anchor). Mentioned via `@name` like any other subject.
- **Dialogue lines without an attached subject.**
  - Dialogue lines in free mode can now select **"— No subject"** (empty `speaker`, e.g. for voice-over, narrator,
    off-screen or background characters without a subject definition), with optional delivery/tone prefix. Validation,
    H3 speaker numbering (`mark_speakers` / `speakersOf`), and structured shot round-trip parsing preserve unattached
    lines without wrongly binding them to a nearby `@subject`.

## 0.71.0

- **ComfyUI-H3-FaceRefine-Plus integration (anti-wobble Flow Lock, Stitch Plus & Tone Match).**
  - Added `ComfyUI-H3-FaceRefine-Plus` (`AnniCodex/ComfyUI-H3-FaceRefine-Plus`) as an optional 1-click installable pack
    in the Installation screen (`node_packs.json`).
  - When installed and enabled (on by default), face refinement (`faces.py`) automatically upgrades each pass from
    stock `H3FaceStitch` to **`H3FaceStitchPlus`** (`tone_mode="freq_sep"`, antialiased sub-pixel placement) followed by
    **`H3FaceFlowLock`** (frame-by-frame optical flow pinning to kill face wobble), and finishes with
    **`H3FaceToneMatch`** (`lip_fix=True`, using `VHS_LoadVideoFFmpeg` when available for accurate BT.709 reference
    colours). Falls back cleanly to stock `H3FaceStitch` when not installed or disabled.
  - Added **FaceRefine Plus** and **Tone Match** toggles under Home → *Faces refined*, plus a live status indicator in
    the *Refine the faces* dialog.

## 0.70.0

- **Curtain before/after viewer on the mobile page (for edited clips).**
  - Added `GET /api/compare/<job_id>` on the mobile server (`mobile.py`) and whitelisted `previews/compare/*.mp4`
    so edited clip takes expose `can_compare: true` and reuse the cached source passage aligned to the take's exact
    multi-interval slice (`edit_slice` / `edit_start` / `edit_video`).
  - In `mobile.html`, opening a finished edited clip shows a **Curtain** toggle button (hidden on non-edited takes,
    assemblies, VSR and face refinements) with touch-friendly handle/swipe dragging, synchronized original/edited
    playback (original muted), and mobile play/pause + range scrubbing controls.

## 0.69.5

- **Fix inactive mode rows staying visible in the Auto scenes modal.** `.tk-inline { display: flex; }` was overriding the
  HTML `hidden` attribute; added `.tk-inline[hidden] { display: none; }` so only the controls matching the selected
  radio mode are shown in sections 1 and 2 of **✨ Auto…**.

## 0.69.4

- **Auto scene intervals: target final duration mode & ~5 s default clip length.**
  - Added **By target final duration** as the default sizing mode in the filmstrip's **✨ Auto…** modal: specify the
    desired final assembled duration (clips end-to-end), and Encore automatically computes how many ~5 s clips to place
    across the selected scenes (spreading evenly across scenes, overflowing to longer scenes when a short scene caps
    out, or picking evenly spaced scenes when the target duration is shorter than 1 clip per scene).
  - Default clip duration in the Auto modal is now **~5.2 s** (`124` frames for scene starts, `119` frames / `5.0 s`
    visible for continued clips). Both existing per-scene modes (*By clips / scene* and *By excerpt duration / scene*)
    remain available.

## 0.69.3

- **Fix model & LoRA changes occasionally dropped in Project Settings.**
  - Changing a project-level setting in *The project* (`essenceBox`) while Project Settings is open no longer detaches
    the modal's edited settings object from `P.settings` (`applyProject` now updates `P.settings` in place and skips
    clobbering pending settings saves; `essenceBox` flushes pending settings before `PUT /essence`).
  - Discrete changes in Project Settings (model/VAE/encoder/LoRA dropdowns, checkboxes, add/remove LoRA) now save
    immediately (0 ms delay) instead of waiting 300 ms, typed numeric/text fields also sync on `input`, and
    `generate`/`fillBranch`/`assemble` await `flushSaves()` before sending jobs to the server.
  - Hardened `H3Pick` filterable dropdowns (`preventScroll: true` on focus, `overscroll-behavior: contain` on the list)
    and invalidated the server text cache explicitly in `takes.write_text_atomic`.

## 0.69.2

- **Fix Curtain & Side-by-Side comparison offset on multi-interval edited clips.** `compareView()` in the Takes viewer
  now uses the take's actual source video slice (`record.studio.edit_slice`, `portion.clip.edit_start - context`, or
  `H3.editSlice(p, index)`) instead of the legacy `edit_video.start_frame + raw_start` formula, so the original passage
  in Curtain and Side-by-Side modes always stays frame-aligned with the edited clip. New takes also record their exact
  `edit_slice` in `record.studio`, and `exports.py` safely handles plans with an omitted `edit_video.end`.

## 0.69.1

- **Fix desync when deleting, splitting, resizing, or merging a clip before already-generated clips.** Added
  `POST /branches/<id>/remove-clips` (`projects.remove_branch_clips`) to shift following takes back down on disk
  (`clip_NNN`, `raw_start`, suites, `selection.json`) when deleting or shrinking an unlaunched interval before a
  generated clip, and routed all filmstrip clip-count changes before `S.locked` (delete `✕`, single-clip split `✂`,
  merge bridge, and append/prepend/shrink resize) atomically through the server so `plan.clips` and `takes/` never go
  out of sync. Also ensured reloading after pre-take insertion/removal always opens the branch's master plan.

## 0.69.0

- **Insert new intervals before or between already-generated clips (in-place take shifting).** Dragging on an empty
  area of the source filmstrip before a generated clip is no longer blocked: Encore inserts the new clips directly into
  the current branch (`POST /branches/<id>/insert-clips`) and cleanly shifts all following takes on disk (`clip_NNN`,
  `raw_start`, anchored `edit_start`, twig suites, and `selection.json`) while leaving other branches untouched and
  refusing only if a job is running in the branch or if inserting would split a generated `continue: true` chain.
  Newly inserted clips before an explicitly anchored generated clip remain fully editable and resizable.

## 0.68.3

- **Fix missing edited-video clip preview thumbnails in the Takes view.** `projects.master_line()` and `P.lines` in
  `plan_studio.js` now preserve per-clip `edit` and `edit_start` fields (instead of stripping them to `{frames,
  continue}`), and master-line cells (`cellCard`) now always read their branch's master line so source video preview
  thumbnails display accurately for every multi-interval clip across all branches.

## 0.68.2

- **Auto-center source filmstrip on clip selection.** Selecting an edited clip (from the clip list or global timeline)
  now automatically scrolls the zoomed source filmstrip to center on that clip's interval (and seeks the preview player
  when open), without jumping when clicking directly on the filmstrip itself.

## 0.68.1

- **Fix filmstrip timestamp drift & add high-precision zoomed filmstrip sprites.** Fixed three compounding sources of
  visual shift between the source filmstrip and the edited video slice: (1) `previews.filmstrip` now uses exact uniform
  sampling `fps=total/span:start_time=0:round=down` (with `tpad` tail padding) instead of `(total + 0.45)/dur`,
  eliminating progressive drift across the strip (and versioned the cache filename so old sprites refresh automatically);
  (2) canvas tiles now sample at their **left edge** instead of their center (eliminating the systematic half-tile
  shift); (3) short videos (`< 10 s`) no longer inflate the filmstrip timeline to 10 s. Zooming in (`≥ 1.8×`) now
  automatically loads a high-resolution local filmstrip sprite for the visible range (`?start=&end=`) for accurate
  placement, the drag rubber-band snaps to the exact covered H3 length, and non-open branch thumbnails in the Takes tab
  now preserve `edit` / `edit_start`.

## 0.68.0

- **Cancel generations from the mobile queue page.** Running and waiting jobs on the mobile page (`mobile.html`) now
  have a touch-friendly **✕** cancel button with a confirmation dialog, backed by `POST /api/queue/cancel` on the
  mobile server (protected by the `X-Encore: 1` header and same-origin check; all other `POST` endpoints remain
  refused).

## 0.67.4

- **Fix ntfy notifications toggle not saving immediately.** Toggling the **ntfy** checkbox on the Projects screen now
  saves immediately to `config.json` (matching the other toggles on that screen), instead of reverting when leaving
  and reopening the Projects screen without clicking *Save*.

## 0.67.3

- **Automatic scene-interval mode (`✨ Auto…`) on the source filmstrip.** Detects macro-scenes across the entire source
  video (`GET /resources/detect-scenes` using windowed color-histogram novelty + dark-fade detection, automatically
  calibrated to the video's duration) or splits into evenly spaced chapters, then places a centered interval in the
  middle of each scene — configurable either **by number of clips** (e.g. 2–3 clips per scene) or **by excerpt
  duration** (e.g. 15 s per scene), with optional local shot-cut snapping (`ffmpeg`), live per-scene thumbnail preview
  with checkboxes, and safe replacement of unlocked clips while preserving locked takes.

## 0.67.2

- **Fix duplicate clip names when creating multi-clip intervals.** Batch clip creation on the source filmstrip
  (drag-create, extend/prepend resize, merge bridge) and shot-cut splitting now share a single set of reserved names
  across the entire batch so two newly created clips can never receive the same `edit_XX` name.

## 0.67.1

- **Filmstrip visual & zoom polish.** Replaced stretched background filmstrip with a sharp `112 px` 2D Lanczos JPEG
  sprite sheet rendered on a HiDPI `<canvas>` at true native video aspect ratio at every zoom level (never squished or
  stretched); doubled track height (`104 px`); redesigned interval overlays with a vivid solid top header bar and
  100%-brightness unobstructed video frames inside edited intervals (with unused regions subtly dimmed for instant
  contrast); added **Shift + mouse wheel** zoom anchored on the cursor (up to 40x) and a **⊞ Intervals** button to zoom
  directly onto the span covered by your intervals.

## 0.67.0

- **Multi-interval video editing & DaVinci-style source video filmstrip.** Edited-video branches are no longer restricted
  to a single contiguous segment: each clip can follow the previous edited clip, jump to a later chronological interval
  (`edit_start`), or switch to pure generation (`edit: false`, keeping H3's sound between edited intervals), while
  preserving 100% compatibility and take fingerprints for existing v8 projects.
- **Graphical clip-creation assistant on the source filmstrip.** Displays a cached continuous thumbnail strip of the
  entire source video (`GET /resources/filmstrip`) with colored overlays for each edited interval, collapsible synced
  video preview, zoom controls, and direct mouse manipulation: drag empty space to create an interval with a **live
  clip-count indicator** and preview dividers (regular chunks or automatic `ffmpeg` shot cuts), drag an interval to move
  its clips together, drag left/right handles to resize with smart clip recalculation (preserving existing prompts),
  **split** an interval in two (`✂`), **merge** consecutive intervals (`🔗`), or delete (`✕`). Moving to a non-contiguous
  interval automatically switches `continue` to `false` while letting you re-enable `continue = true` manually.
- **Multi-interval original audio assembly.** When assembling an edited-video branch with original audio, `assembler.py`
  now extracts original audio per contiguous interval span and preserves H3's generated sound on interleaved unedited
  clips.

## 0.66.3

- **Export plan button.** Added an **Export plan** button in the Plan screen toolbar (next to *Import a plan…*) to
  download the currently displayed master or selection plan as a `.plan.json` file.

## 0.66.2

- **Draggable timeline junctions (shots & clips).** Drag the seam handles directly on the internal clip mini-timeline
  to adjust shot timestamps (`At 00:xx.xxx`) and keyframe positions live (updating shot inputs, H3 shifted times, and
  per-shot speaking rates in real time; hold `Alt` for 0.05 s steps). Drag the right-edge handle of any unlocked clip
  on the global timeline to resize its length along the legal 17-frame grid (hold `Shift` to roll the cut with the next
  clip without shifting later clips).

## 0.66.1

- **Shot Assistant fixes.** Mini-timeline now highlights the matching shot on hover (clearing cleanly on mouse leave)
  instead of leaving a sticky outline on click; removed stray `"null"` text under the mini-timeline when no overflow
  warning is shown; fixed speaker detection for inline-introduced lines so a location subject (e.g. `at @place`) is
  never mistaken for the speaker, preserving the real speaker (`person` / `dialogue.speaker`) and avoiding duplicate
  `@speaker says:` prefixes on serialization.

## 0.66.0

- **Shot Assistant in the Plan editor (no raw `[Shot N]` / `At 00:xx.xxx` syntax needed).** Replaces the raw
  `description` textarea with a dedicated **Visual style** field (copied from the previous clip when adding a new
  clip), an interactive **internal clip mini-timeline** showing shot segments, keyframes, and automatic H3 context
  offset (`↪ +1.63 s` on `continue` clips) with 1-click timestamp fitting, per-shot cards with start-time inputs
  and sliders, quick **Framing / Camera / H3 tips** dropdowns, and a continuity preview of the previous clip's end.
- **Unified dialogues inside shots (free mode).** Removes the duplicate top « Lines » form: spoken lines are now
  edited directly as ordered **Line** blocks inside each shot (Speaker, optional delivery/tone, Language, spoken
  text — no `<d>[Language]…</d>` markup needed), automatically synced with `clip.dialogue`, with both global and
  **per-shot speaking-rate alerts** (`> 3 words/s`).
- **Cleaner clip layout & full v8 project compatibility.** Empty **Anchors** and free-mode **Music** sections
  collapse cleanly by default, and existing v8 projects and takes stay untouched and valid.

## 0.65.0

- **Plan merge into a new branch (« Merge with plan… »).** Compare a branch (its master plan and generated
  takes) with an imported `.json` plan to create a merged branch that preserves all compatible takes (with
  remapped clip indices and updated `raw_start`). Supports 1→N clip splits, additions, deletions (with warning),
  label mismatches (manual pairing/unlinking), per-clip plan text choices, automatic subject/file copy renaming on
  conflicts (`@name → @name_2`), clickable explicit blockers, per-interval musical timing brackets, cascade
  continuity locks (`↪`), and video thumbnails of takes (double-click to enlarge).
- **Import a clip from a plan into « New take ».** Button **Import from plan…** in the `New take` / `Next clip`
  launch panel locates the clip with the same label (or opens a clip picker), validates duration and continuity in
  musical/timed mode with explicit blockers (and an option to adapt timing), and embeds the clip's subjects/files
  into the take without modifying the branch's master plan.
- **Maintainability & Windows E2E support.** Split `Engine` into modular mixins, decomposed `Handler.route()` and
  `plan_core.validate()`/`compose_clip()`, switched JSON/text writes to atomic writes with locked caches, and enabled
  native Windows execution for the unit and Playwright E2E test suites.

## 0.64.0

- **Clip lengths are the visible lengths.** A clip's length, in the plan and in the editor, is what it adds to the
  video. The overlap of a clip that continues the previous one (39 frames by default) is added and removed by Encore
  alone: it shows nowhere any more (editor, timeline, take cells). Possible lengths: 17k + 5 frames for the first clip
  and a new scene, a multiple of 17 for a clip that continues; ticking or unticking « continues » brings the length
  to the nearest allowed value.
- **No hidden lead-in any more.** A new scene (✂) starts right after the clip before it and shows from its first
  frame: no more 1.6 s generated then thrown away, no « hidden lead-in » sentence in the prompt (H3 did not follow it:
  the scene started at frame 0 and its beginning was cut).
- **Times in the texts count from the visible start** (`[Shot 2] At 00:03.000`, keyframes, frames to retouch): for a
  clip that continues, Encore adds the context to them when it composes the prompt.
- **Crossfade removed** (the plan's « Crossfade at seams » setting): hard cuts everywhere. The blend of refined faces
  at the seams stays.
- **Plan format v8.** An imported v7 plan is converted: a clip that continues loses its context from its length, a new
  scene keeps its own. **Projects made before 0.64 no longer open** (a message says so): make them again by importing
  their plan.
- The `h3-clip-plan` skill, the plan specification, its schema and the LLM system prompt follow format v8.

## 0.63.5

- **Fix: « the chain of takes is broken » after a deletion.** A new scene (✂) whose take before was deleted stays
  alone: the selection and the tree already treated it so, but the chain check refused it when nothing chosen before
  it took over. Launching a clip after it on the master line, or assembling from the end, then failed. It now starts
  the chain. Its link to the deleted take is kept: with that take restored from the trash, the whole chain is back.

## 0.63.4

- **Faster with many branches and takes.** The server read every take file of the project from disk several times per
  request (once per branch for the Takes screen): with 30 clips and 4 branches, a change took seconds. The takes now
  stay in memory; on each request, Encore only lists the clip folders and reads again the files added or changed.
  `plans.json` and `project.json` the same. A take added, moved or deleted by hand in the folder is seen at the next
  request.

## 0.63.3

- **Clip labels per branch.** On the Takes screen, each branch has its own row of labels (number, clip name, ↪ or ✂,
  the branch's take count, ≡) above its takes, from its master plan: two branches with different plans no longer
  show the selection's names and cuts. The row pinned at the top of the screen is the visible branch's; it changes
  when another branch's row goes under it (that row then hidden, so it does not show twice). The dashed cut lines
  run only along their branch's height, at its own cuts. ≡ on a branch's label shows the clip of its plan.

## 0.63.2

- **A command running blocks the page.** When a click (or Enter) sends a command to the server — launch, delete,
  save… —, the whole page is blocked until the answer: no click, no typing, no value can change, and the command
  cannot leave twice. After 0.3 s the screen dims with a spinner (the button clicked outlined if still there); after
  2 s, « The server is working on it… N s ». Reads and the saves made while typing do not block.

## 0.63.1

- **The plan coloured.** The clip's fields (summary, description, sound, music) and the H3 prompt tab colour their
  text: the `@subjects` by kind (an unknown `@name` red and underlined), the speaker mark `(S)`, the lines `<d>…</d>`
  on a light background (their `[Language]` dimmed), `[Shot N]` and the times (`At 00:03.600`), the words of the trade
  (shot sizes, camera moves, « Instrumental », « No music at all », « The shot ends with »…), and in the H3 prompt its
  `<Picture N>` / `<Audio N>` and section names. The fields stay real fields (@ completion, drops, caret): the
  coloured text is drawn under them, the same. The ≡ plan window of a take colours its texts too.
- **The clips of a subject.** Each subject of the plan's list says the clips it is used in (« In 4 clip(s): 2, 5,
  7–9 »: its @mentions, the dialogue's speakers, the clip's subject settings); a number opens the clip, hovering lights
  those clips in the list on the left. The same line in the subject's ✎ window.

## 0.63.0

- **Make again keeping what follows (↻⇥).** A take the next clip continues can be made again without losing what
  follows it: a new take of the same clip, sister of the old one, with the clip's current plan and a new seed, **kept
  at both ends**. Its start continues the same take as the old one; its end is the old one's end (the frames what
  follows took as context, re-encoded and put back at their place by MultiRef's existing-video node); H3 makes the
  middle only. The sound of both ends is kept in free mode (released over 8 steps on each side), the whole song in a
  music video; with the latent upscale, both passes keep both ends. Tested by hand: the middle changes (even with
  another gesture in the text) and joins the end kept naturally.
- Once the take is made, **the takes that followed the old one are copied after it**, up to the first new scene: the
  whole tree (default) or only the selected chain, chosen in the window. The copies keep their files, their versions
  made larger, their faces refined and the plan after them, and are marked ⧉ like branch copies. The old take and what
  follows it stay; the selection goes to the new one and the copy of the chain chosen before.
- Refused, with the reason, when nothing continues the take, when the clip's length changed in the plan, when its
  « continue » setting changed or the branch is no longer at the take's size.

## 0.62.6

- **Mobile page: the generation info.** An **ⓘ** button on every line of the queue (running, waiting, finished) and in
  the viewer shows: the clip and its name, the take, the seed, the size, the length, the date and time taken; the
  whole **prompt sent to H3** (or the one about to go), with a Copy button; which picture is `<Picture N>` and which
  voice `<Audio N>`; the model, LoRAs, steps and upscale. For a VSR or a refinement of faces: those of the take it
  starts from, plus the scale or each face's strengths. A take's prompt is composed again from the portion of plan
  kept with it (the same as the one sent). The page stays read only; the desktop app does not change.

## 0.62.5

- **Importing a plan keeps the pictures and voices of the subjects.** With every new version of a plan imported, the
  subjects lost their pictures and voices (the file declares them without the real file): everything had to be
  attached again. The import now offers a box « Keep the pictures and voices of the subjects of the same name »,
  ticked by default: a subject with the same name as before takes back its pictures and voice, with their files; any
  other file of the same label and kind (set, anchor) takes back its real file. The rest (descriptions, clips, new
  subjects) comes from the new plan. The old plan's media win: to take the file's, untick the box. The message after
  the import says what was kept.
- The same box for a **new branch from a plan file**: it keeps the media of the selected branch.

## 0.62.4

- **Voices: only the voices of those who speak go with the clip.** Encore sent the voice of every subject named in a
  clip, even when it said nothing there: in a scene with many characters, H3's limit (3 voices, 12 reference files in
  all) was soon passed. A subject now has its voice only if it speaks in the clip (a line `<d>…</d>` of the summary or
  description is its own, it is written `@name (S)`, or a `dialogue` line is). A character there but silent has only its picture; if it makes a
  sound anyway, H3 picks a timbre for it.
- **Voices: a setting per subject and per clip.** In the clip's subjects, next to the voice retention: « voice if
  speaking » (default), « voice always » (a laugh, a shout with no line), « no voice » (H3 picks one). Plan key
  `voice_use` (`auto`, `always`, `never`), optional: existing plans stay valid and become `auto`. A clip with a prompt
  written by hand keeps all its voices (its `<Audio N>` numbers do not change).
- Compatibility: older clips also become « voice if speaking »; a new take of a clip where a silent character had its
  voice therefore has a prompt without it. The takes already made do not change.

## 0.62.3

- **Faces refined: no more reloading of the models between the analysis and the refinement.** ComfyUI only keeps in
  its cache the nodes of the last generation: the analysis (no H3) made it forget the models, which the refinement
  read again from the disk (about 40 s per refinement, and often again for the next clip). The analysis now also holds
  H3's loaders, linked to nothing (they do not run, ComfyUI keeps them).
- **Faces refined: a « near » strength per face.** The strength of a face no longer magnified (a close face) was fixed
  at 0.30; a 2nd slider « near » now sets it face by face in the refine window (0.10 to 0.99, 0.30 by default, never
  above the max strength). In between, the strength still follows the face's magnification.
- **Faces refined: the mask's values in Before / after.** Under the video, for the frame shown: its number and, for
  each face, the strength asked of H3, the paste weight (0 = the original kept, 1 = the face made again) and the
  face's magnification on the 512 canvas. To set both strengths while seeing what is applied (MultiRef rounds the
  strength a little and takes the strongest of each group of 4 frames). The magnification only shows for faces
  refined from this version on.
- **Faces refined: less noise and a little faster.** The strength video now has a silent sound track: ComfyUI no longer
  raises a long error trying to read a sound from it. The analysis videos are smaller (the area at a quarter, the
  detection at half) and the masks encoded fast, lossless. Encore's log gives the time of each step (« faces timing »).

## 0.62.2

- **Faces refined: a margin around the face, adjustable.** The detector frames the face from forehead to chin, without
  the hair: when H3 made the head again a little smaller, the original hair showed above it. The area pasted back now
  grows by a margin on every side (80 pixels of the 512 canvas by default, so in proportion to the face: about 40 % of
  its size more each side), for the picture and its mask; setting « Margin around the face » in the settings
  (section Faces refined, 0 to 256). Used by the next refinements.

## 0.62.1

- **Faces refined: blended at the cuts.** A small jump stayed at the cut between two clips that follow on. A
  « continue » clip starts with a copy of the end of the clip before it (its context, cut in the assembly): these
  frames show the same moments on both sides. The assembly now blends the faces over the last frames before the cut
  (8 by default, setting « Blend at the cuts » in the settings, 0 = none, no more than the context), inside the faces'
  masks of either take: the face of the first clip passes into the face of the next one, nothing invented, then the
  cut. Outside the faces the picture does not change; the length neither. Only between clips that follow on, when
  one of them has its faces refined.

## 0.62.0

- **Faces refined: the strength follows the face's size, frame by frame.** At a fixed strength, a face coming closer
  drifted (a jump at the cut with the next clip) and lost detail. A short analysis now comes first (no H3: each face
  followed, its crop window pasted white on black, measured by Encore on every frame). From it, two curves, smoothed
  in time: the strength of H3 (the one chosen, 0.90 by default, while the crop is magnified twice or more on the
  canvas; down to 0.30 once it is not magnified) and the weight of the paste (none under a magnification of 0.9: a
  face larger than the canvas stays the original). The strength goes through MultiRef's fractional mask (mode
  `spatial`, a small grey video, one value per frame; denoise 1.0): nothing is changed in ComfyUI. Calibrated on
  tests: 0.90 rebuilds the shape of a distant face, 0.50 only smooths it.
- The strength in the window is now the maximum one (0.30 to 0.99, 0.90 by default).
- The references of the refinement have the take's size setting (max by default) instead of match.

## 0.61.1

- **Faces refined: only the faces change.** The whole take used to come back from ComfyUI (decoded to RGB, stitched,
  encoded again), so the picture around the faces moved a little in colour and quality, which showed at the cut with
  the next clip. ComfyUI now also gives the exact mask of what was pasted (the same stitch node, white crops on black,
  no colour match), and Encore composes the version itself with ffmpeg, in YUV: the take's own pixels everywhere, the
  faces from ComfyUI. Kept as `faces/<take>_mask.mp4` (the faces added are merged into it).
- The clicks are scaled to the real size of the video sent, should it differ from the take's record.

## 0.61.0

- **Refining distant faces (☺, optional).** MiniMax H3 renders badly a face that is small in the picture. ☺ on hover
  of a take opens a window showing it: click each face to refine on a frame where it is visible (a numbered dot, at
  most 6), give each a strength (0.35 by default), « Refine ». One job, one pass per face, chained: the face nearest
  the click is followed through the take (by its own identity), cropped on a 512 canvas, made again by H3 at low
  denoise in 4 steps (the take's prompt, pictures and models, its sound held for the lips), stitched back. Needs the
  ComfyUI-H3-FaceRefine pack and its `face_yolov8m.pt` detector (both offered on the Installation screen); the
  regeneration uses MultiRef's V2V node. Idea and nodes from ComfyUI-H3-FaceRefine (Carasibana).
- The result is a version of the take (`faces/`, with the take's own sound, its faces and a detection video each):
  ☺ badge, **Before / after** (refined, side by side, curtain), download, trash. The assembly and the ×2 start from
  it; a ×2 made before goes to the trash. Adding a face is one pass more on the refined version; removing or
  changing one makes them all again from the take. A duplicated branch copies it.
- The take's sound is sent with a little silence after it: H3's audio grid can end a few milliseconds after the
  sound of the mp4, which MultiRef refuses.

## 0.60.0

- **Duplicating a branch really copies its takes.** Each clip kept becomes a new take of the new branch, on its master
  line, with its own files (video, latent, upscaled versions) and links between the copies (a scene start continues
  nothing). The branches are fully independent: no more takes shared by reference. This fixes, in a duplicated branch,
  clips that could not be selected, a click lighting a link of the other branch, and a generation waiting for an
  unrelated clip left free several clips before.
- **⧉ badge on a copy.** Hovering it lights the original take; clicking it unfolds the original's branch, takes the
  view there and makes it flash. Tooltip « Copied from « Branch 1 » — click to go there », or « Copied from a deleted
  take ».
- Behaviour changes: deleting the source branch (or a take of it) deletes its takes, the copies stay; the new
  branch's master plan subjects stay editable until its own first take; in free mode, the length of the clips left
  free is no longer locked. Branches duplicated before 0.60 are not converted.

## 0.59.0

- **« Next clip » past the master plan: the clip joins the master plan.** When the master plan has no clip at that
  index, the launch panel offers a copy of the clip before, as before; once the generation is launched (not when the
  panel opens), that clip, as launched with its changes, becomes the branch's master plan's next clip (a name of its
  own, no seed), and the master line shows its empty cell. Only then: a clip the master plan already has is taken
  from it and not added again.

## 0.58.0

- **Silent end buffer in free mode.** In free mode the model spread its lines over the clip made 17 frames longer,
  and the end of the sentence fell in the buffer cut by the edit. The buffer's sound is now kept silent (a silence
  encoded by H3's audio VAE in place of the target's sound, a mask on the sound alone: the context kept as before,
  the planned part generated, a 2-frame fade, the buffer kept): the lines end within the planned part; the buffer's
  picture is still generated. Tested in ComfyUI before. Nodes used: native, VHS and MultiRef (« H3 Set AV Noise
  Mask »), no new pack. Music videos do not change. Free mode with the latent upscale: no buffer yet (a note says so).

## 0.57.2

- **Mobile page: the phone's « back » button closes the video.** It went to the page before (the browser's home); it
  now closes the video or the enlarged preview and goes back to the list. « Close » does the same.

## 0.57.1

- **Live preview in the queue (and on the mobile page) fixed.** The sampling preview can be a short video (KJNodes),
  not a picture: the queue showed it as a broken image. It now plays as a video (muted in the line, with sound when
  enlarged) or shows as a picture, whichever ComfyUI sends, and the large preview follows the new ones.

## 0.57.0

- **The queue keeps finished generations.** A « Finished » section under « Running » and « Waiting »: what ended
  since Encore started (clips, assemblies, upscales), newest first, with its status (✓ done, ✗ error and its message,
  ⊘ cancelled), its time and duration. **Clear finished** empties the list; so does a restart (200 lines at most).
- **Thumbnails and preview in the queue.** A finished take has its thumbnail (the part that goes into the edit), an
  assembled video too; the running clip shows the sampling preview. Double-click: the take's large window (the takes
  screen's for the project open, with short and long versions), the player for another video, the preview enlarged,
  following the generation.
- **Mobile page on the local network.** Home screen setting, off by default: a second small server (port 8263 by
  default) shows the queue on a phone of the same network (running with the preview, waiting, finished with
  thumbnails; a tap plays a take full screen, long version on demand). Read only, no code; Encore's API stays on
  this PC. The address to open is shown on the home screen and in the console.

## 0.56.1

- **Large window: the play bar no longer jumps.** The time text has a fixed width: going from one part to the next
  (context, edit, buffer), the bar changed length and its zones moved. Shorter part labels; no blue frame around the
  bar after a click.

## 0.56.0

- **End buffer (Geiru drop).** New branch setting (**settings…** window, Generation), off by default: each clip is
  generated 17 frames longer than planned, the last one included. The clip after it continues from the end of the
  planned part, not from the very last frames generated (often the least stable): Encore sends it a copy of the
  take's latent cut back to its planned frames (video and sound), with no sound offset. About 8 % more generation
  time; the timeline and the plan do not change; a take made without it is never cut. Not applied to a clip that
  edits a video. In a music video, the song gets a second of silence after its end for a last clip that goes past
  it. The take's information and the assembled video's mention it.
- **Short / long version of a take.** Thumbnails, the large window (and the comparison, and playing a take made
  larger) show the part that goes into the edit: no longer the context (the end of the clip before, made again) at
  the start, nor the buffer at the end. The **Long version** button shows the whole file, its parts marked on the
  play bar (context and buffer hatched, crossfade hatched blue); the time shown says which part it is in. The large
  window now has its own controls (play, sound, bar, full screen).

## 0.55.1

- **Comparing an edited take with the original.** In the large window of a take (double-click), for a clip that
  edits a video, three buttons: **Edited** (the edited video alone, as before), **Side by side** (the original left,
  the edited right) and **Curtain** (both on top of each other, a bar to drag: the original on its left, the edited
  on its right, with ▶ and a play bar). The original passage is exactly the take's (start of the segment + its place
  on the timeline, lead-in included), made once by ffmpeg at the take's size and framing, then kept; it follows the
  edited video (play, pause, seek, loop), without sound. The window opens again in the last mode chosen.

## 0.55.0

- **Upscaling with RelayVSR (×2 or ×4).** RelayVSR is ComfyUI's native video upscaler: a one-step Wan2.2 5B model
  sets reference frames, a small decoder makes the others; the ×2 one was retrained to follow H3. The **⤢** button
  opens a window offering ×2 (the default) or ×4; a choice is offered only when its two files (model and VAE) are in
  ComfyUI, otherwise the window says what is missing.
  - **A take (a single clip)**: ⤢ on hover of its card. The whole take is upscaled, sound included; the take itself
    does not change. The result stays with the card (badge « ×2 » / « ×4 »): the window plays it, downloads it or
    puts it in the trash. It is not in the list of assembled videos.
  - **An assembled video**: ⤢ in the videos pane and in the « Assembled videos… » window. Its takes are upscaled
    (except those done already), then the video is made again identically (same cuts, same sound) at the ×2 / ×4
    size. The new video goes under the original, indented, with a badge; its information says where it comes from.
    A video assembled before this version can be upscaled too (from its information file).
  - Each upscaled take is kept (the project's `upscaled/` folder) and reused: nothing is computed twice.
  - In the queue like the generations (progress, cancel, pause); a take put in the trash takes its upscaled
    versions with it, restoring it gives them back.
  - Installation screen: the RelayVSR ×2 and ×4 files (optional) download like the other models.
  - Figures measured on a real machine: ×2 ≈ 6 s of work per second of video, ×4 ≈ 23 s.

## 0.54.2

- **Fixed: 🗑 on a take took new scenes with it.** Deleting a take took every take placed after it, a new scene (✂)
  that depends on nothing of it included, and everything after that. Now only the takes that continue it go. A new
  scene whose take before is deleted stays, alone, like a scene made first: the selection keeps it (after a gap),
  its plan takes the clip before from the master plan, « assemble » makes its portion; restoring the take from the
  trash links it again.
- **Fixed: the « generations depend on these takes » refusal** when a new scene was queued after the take: only a
  generation that really continues one of the deleted takes blocks now.
- **Duplicated branch**: the clips taken over that are deleted become free clips there, instead of cutting every
  clip taken over after them.
- **Queue**: a new scene launched after a generation still queued no longer waits for it; cancelling it, removing
  it or its failure no longer cancels the scene nor what continues it.
- **Fixed: the master line on several rows.** Clips of the line that start a scene, launched before the clips
  ahead of them, each went to a new row once those clips were launched. They stay on the line, after the clip
  before.

## 0.54.1

- **Deleting a take no longer makes every thumbnail again** nor sends the view back to the top left. After the
  deletion the page read the project again as if it opened another one: the whole takes screen started afresh
  (thumbnails loaded again, a few seconds of freeze on a large graph). Now only the takes are read again: the
  thumbnails stay, the view too. Only opening a project starts afresh.
- **Back from the master plan, the view is where it was.** While the plan screen was open, the hidden takes screen
  recorded a position of 0.
- **At start-up the plan screen no longer shows for an instant** before the takes screen.

## 0.54.0

- **Soften the end of denoising (against drift)**, a new branch setting (Branch settings → Generation), off by
  default. H3's noise schedule ends with one large step (from 63 % to 0 with 8 steps) that settles nearly all the
  fine detail: down a chain each clip comes out a little crisper than the one it continues, which ages faces. On,
  Encore computes the noise levels itself (« simple » scheduler with the project's video sigma shift) and lifts the
  last ones before zero, with the formula of « H3 Sigmas Tail » (ComfyUI-H3-Motion-Context); it sends them with
  ComfyUI's ManualSigmas node, nothing to install. Settings: levels lifted (3) and strength (0.5), the values its
  author tested. No effect, and the window says so, with the latent upscale or a scheduler other than « simple ».
  Each take keeps the setting it was made with (the take's plan window, the assembled videos' information); a new
  branch takes the one of the branch it comes from. To judge it: two identical branches, one with, one without.

## 0.53.9

- **Selections with gaps work everywhere.** A gap is one or more clips without a take before a new scene made
  early (0.53.6): for example 1 → 2, nothing for 3 and 4, then 5 → 6. Until now several places stopped at the gap
  and lost what came after it. Fixed:
  - the selection keeps both parts: on the page, when it is saved, when a take arrives (automatic choice) and when
    takes go to the trash (only the deleted takes and the ones depending on them go);
  - the selection bar shows it as « 1 → 2 ⋯ 5 → 6 »;
  - folding a branch or switching branch takes the first twig past the gap;
  - the plan of the selection (and « new branch with this plan ») takes each clip with its take, and the clips of
    the gap from the master plan;
  - the « duplicate » window shows every chosen clip, with « ⋯ » in place of the gap; the clips of the gap stay
    free in the copy;
  - **▶▶ complete the selection** also generates the clips of the gap (each after the one before, from the master
    plan), then what follows, and assembles through the end.
- **Assembling a portion.** « assemble » on a clip with a gap before it is no longer refused: it assembles the
  clips from the gap up to it. The label gives the right range (« ▶ assemble 5–6 » on clip 6, « ▶ assemble 1–2 »
  on clip 2), on the takes, in the selection bar and in the queue. The video starts at the first clip of the
  portion (without the start video); its information file and the video list say which clips it holds.

## 0.53.8

- **Master plan: only the subjects used are frozen.** Until now the first generation of a branch froze every
  subject of its master plan. Now a subject (and its pictures, its voice) is frozen only when a take of the branch
  or a generation waiting or running used it; the others stay editable. Each take keeps the list of its subjects:
  that list counts, not the master plan as it is now. A generation cancelled or failed frees what nothing uses
  any more. Nothing is recorded apart: what is frozen is read from the generations (existing branches follow the
  new rule as soon as they are opened).

## 0.53.7

- **Fixed: going on from a new scene launched early.** A new scene generated before the clips ahead of it (0.53.6)
  could not be followed: launching the clip that continues it, a new take of it or the next clip from its card
  failed with « Clip N has no take yet in this branch ». The plan of a twig that starts at such a scene now takes
  the clips before it from the master plan (no take, read-only). The assembly still needs a take for every clip,
  and says so; ▶▶ offers those missing.

## 0.53.6

- **A clip that starts a scene is generated at any time**, without waiting for the clips before it: on the master
  line its box is active from the start (▶). It needs nothing of the clip before (no latent nor picture is sent to
  ComfyUI). Its take goes on the line, after the box of the clip before; ▶▶ then generates what is missing, and the
  assembly takes it at its place. A clip that continues a scene still needs the take (or the generation waiting) of
  the clip right before.
- **Master plan: only the clips launched are frozen.** Until now the first generation of a branch froze every clip
  of its master plan. Now only the clips launched on its line (a take, or a generation waiting or running) are
  read-only. The others stay editable; before the last clip launched nothing is inserted, removed or moved, and in
  a timed plan (music video, edited video) their length and link stay, so that the clips launched keep their
  moment. A generation cancelled or failed frees its clip. The subjects stay frozen from the first generation (the
  contract of the branch). Existing branches are recomputed when opened.

## 0.53.5

- **Fixed: a saved setting could be overwritten by an older save.** Adding a LoRA then choosing it sends two saves;
  a busy server (a generation, the page asking it things) could handle the first one after the second, and the
  file kept an empty line (« no LoRA value » when launching). True of every delayed save: project settings,
  default settings, a branch's upscale and LoRA, the selection of takes.
  - These saves leave one at a time (the next one waits for the end of the one before and sends the latest
    state), carry the page's id and a growing number (the server ignores a save older than one already applied,
    and logs it), and stay with the project where the change was made.
  - Closing a window sends what was waiting; the settings window reads the server when it opens and shows
    « Saved ✓ » (a failure stays shown).
- **Projects kept apart.** An answer of a project that comes back once another project is open is no longer
  applied to it; switching project first saves the plan and the waiting saves of the project left.
- **One change at a time per project.** Every request that changes a project, and the engine when it writes a take
  and the selection, go one after the other for that project; two projects no longer wait for each other (one lock
  for the whole application until now). Refused changes are logged.

## 0.53.4

- **Fixed: « Cut on the shots » kept a new plan's example clip** after the segment (too long for a short video, it
  passed for a clip that continues the video). The clips after the segment are only kept when asked: the
  confirmation has a box « keep the N clip(s) after the segment », unchecked.
- **The segment ends where the clips end**: H3's clip lengths (5 + 17 × n frames) do not always cover the whole
  segment (a 5.08 s video: 4.46 s). After cutting, the end of the segment is brought back to the end of the last
  edited clip, and the settings say how many seconds do not fit (move the start of the segment to shift it).

## 0.53.3

- **Fixed: editing a video shorter than the default segment** (a 5 s video, segment 0 to 10 s): « Cut on the
  shots » filled the 10 s, clips fell after the end of the video and everything after went wrong. The segment never
  goes past the video any more: Encore measures its length with ffmpeg, and an end after the video is brought back
  to its last frame (a start after that end back to 0), when the video is chosen, when the plan is saved and in the
  plan settings, with the note « Segment brought back inside the video ». « Cut on the shots » checks the real
  length before cutting; a clip whose piece goes past the end of the video is refused before it is sent to
  ComfyUI, with the reason.

## 0.53.2

- **Editing a video: « Cut on the shots » no longer writes « Same framing, camera motion, actions and timing as
  <Video 1>, frame by frame. »** at the top of each clip's Shots. H3 takes the framing and motion of `<Video 1>` by
  itself; that request for frame-by-frame faithfulness pulled it towards the original, the character to replace
  included. `[Shot 1] Everything the edit does not change stays as in <Video 1>.` stays. The help of an edited
  clip's Shots says to describe the change made, without asking to copy the original. Existing plans keep their
  texts: remove the sentence by hand where it is.

## 0.53.1

- **Error log**: `logs/encore.log`, beside `config.json` (five files of 1 MB at most). It keeps the generations and
  assemblies that fail (project, branch, clip, take, and ComfyUI's whole error: node, message, trace), the takes
  that could not be collected, the server's internal errors, the connection to ComfyUI (opened, lost, generations
  taken over at start), the generations removed or cancelled. **Installation… → See the log…** shows its end, with
  Download and Copy.
- **Deleting an assembled video**: 🗑 on each video, in the side pane and in the « Assembled videos… » window.
  After a confirmation the video goes to the project's trash with its sheet (Restore puts it back); the takes it
  is made of stay.
- **Fixed: black thumbnail of a take taken over by a copy of a branch.** A take shown in a branch and in the copy
  that takes it over had its video in one of the two cards only (one video per take for the whole page); each
  card now has its own.

## 0.53.0

- **Frames to retouch** (editing a video): a **Frames to retouch…** button, in the common instruction and at the
  top of each edited clip. Choose the clips and the moments (by default the last frame of each clip and the first
  one of each scene; as an option one frame every N seconds in the long shots); Encore cuts with ffmpeg the exact
  frames of the original video, at the branch size and framed as H3 receives them, into a folder of the project
  (`retouche/<branch>_<date>/`, path shown and copyable) and a zip to download. Retouched in an image editor and
  dropped back in the window, they become the anchors of their clips by their names (`clip03_debut` → first
  frame, `clip03_fin` → last frame, `clip03_04.500s` → keyframe at 4.500 s), after a summary of what will be
  placed, what replaces an anchor, and what is refused and why (unknown name, clip already generated or frozen,
  first frame of a clip that continues the one before, more than 9 pictures for the clip).
- **Fixed: the video slice of a cell of another branch** was cut with the clip lengths of the plan open; with
  two branches cut differently, the slices shown were wrong. Each cell now takes the lengths of its branch's
  master plan.

## 0.52.4

- **Editing a video**: every cell of the master line not made yet shows the slice of the video it edits (only the
  first one did), played when hovered; a generation waiting shows it too, the hourglass in a corner, until its
  live preview comes. The slices are cut when their card comes into view.
- **An edited clip** shows the common instruction at its top (read-only, with a button to change it), and its
  Summary and Shots say what they are for in an edit: what this clip changes besides the common instruction;
  what the edited video shows, shot by shot.

## 0.52.3

- **Fixed: a clip left free in a duplicate was made with the old subjects.** The master plan of a copy starts from
  the plan of the selection, whose generated clips carry the subjects and files they were made with (`defs`); the
  clips left free kept them, so a picture changed in the master plan of the copy was ignored. The clips of a master
  plan no longer carry them (only a clip taken over keeps them, as it was made); copies made before are repaired
  when read. A new take in the same branch still keeps the subjects of the take it redoes (the branch's resources
  are frozen).

## 0.52.2

- **A note of a subject in a clip** (beside « identical »): the field no longer loses the focus while typing (the
  list was drawn again when the composed prompt came back); the caret stays where it was.
- **Thumbnails of pictures show the whole picture** (no longer cropped to a square): subject window, picture
  picker, files of the project, pictures of the plan on the takes screen. The very small ones (chips, library) stay
  cropped.
- **Hovering a thumbnail shows the picture large** again, everywhere (it was lost in 0.46 with the subjects):
  subject window, library, picker, files of the project, chips, completion; the large picture is above the windows.

## 0.52.1

- **The branch header no longer jiggles**: while it stays at the top of the view, it lives in a layer the browser
  keeps in place (like the clip names); pushed by the next branch, it goes back into its band, at its bottom.
- **« New branch » always in view**, in the bar above the graph; once a branch is made (or duplicated), the view
  scrolls to it.
- **Subject window**: the « + picture… » menu keeps the width of its column (it covered the picture before).
- **Restarting Encore during a generation**: its progress is found again (step, %). The client id given to
  ComfyUI is now kept in `config.json` (ComfyUI tells the progress only to the client that queued the prompt).

## 0.52

- **Notifications: starts and « 📊 State ».** A notification when a generation starts while nothing ran; the end
  of a generation and the start of the next one are one notification (« ✓ Clip 3 done · ▶ Clip 4 started »).
  A notification that tells a start has the button « 📊 State »: one tap sends « etat » to the commands topic
  (the topic + `-cmd`), which Encore listens to through an outgoing connection (nothing opened on the PC, works
  away from home); Encore answers with the generation running (step, %, time left) and the queue (how many wait,
  the next three).

## 0.51

- **The branch header stays in view**: scrolling down a tall branch, its header stays at the top left of the view
  while the branch is there, pushed up by the next branch's header as it arrives; it never leaves its band.
- **Notifications on the phone** through ntfy (ntfy.sh or a server of one's own, with a token if protected): one
  per generation over (project, branch, take, time taken), per assembly over and per error (high priority; the
  generations cancelled with it are counted in it), each with the state of the queue; never a picture. Settings
  on the ☰ Projects screen: on/off, server, topic (🎲 draws a name hard to guess), token, « Send a
  test », last error. A server out of reach never stops nor slows a generation.

## 0.50

**Encore without ComfyUI-H3-ClipPlan.** ComfyUI still does all the inference; Encore composes, prepares the
files and sends ComfyUI workflows made of its own nodes and those of MultiRef and VideoHelperSuite.

- **The workflow of a clip**: MiniMax H3 Reference to Video (native) gets the prompt composed by Encore (the one
  of the « Prompt H3 » tab), its pictures (Load Image) and voices (Load Audio); the latent to sample is prepared
  by MultiRef's nodes: the end of the take continued (Load Latent + generated AV context), the song (song
  context), the end of the start video (existing video context); an edited clip gives its slice of the video
  as the reference video (VHS Load Video), with its sound. The take is saved by MultiRef (Save Latent, a
  `.safetensors` file), its preview by VHS. The names of the growing inputs of the reference node are read in
  ComfyUI's `/object_info`. The latent upscale is unchanged.
- **Files prepared by Encore with ffmpeg** (kept in `cache/comfy/` of the project): the voices cut to H3's
  limits (2 to 15 s each, 15 s in all), the song with silence before it when it starts later than the plan,
  the end of the start video and the slice of an edited clip at the branch size.
- **The record of a take** is written by Encore; the latent and the preview are fetched from ComfyUI at the end.
  On ComfyUI's side, everything is under `input/encore/…` and `output/encore/<project>/`; it is emptied when no
  generation waits, only when ComfyUI's folder is known (ComfyUI cannot delete files through its API: with a
  ComfyUI on another machine they stay, the settings say so).
- **Takes made before 0.50**: their `.pt` latent (written by the plugin) is rewritten once in MultiRef's format
  when the project is opened, with a progress window (a plain rewriting of files, without torch). A take that
  cannot be converted stays visible and can be assembled, but cannot be continued.
- **Assembly**: by Encore with ffmpeg only, from the takes' previews; a take without its preview is not assembled
  (make it again). The plugin's assembly node is no longer used.
- **Installation screen**: ComfyUI-H3-ClipPlan is no longer in the list; MultiRef and VideoHelperSuite stay
  required (with the nodes now used); the ffmpeg Encore found is shown; a ComfyUI-H3-ClipPlan folder still in
  `custom_nodes` is pointed out (no longer used; keep it if you use it in ComfyUI).
- **The plan format is Encore's**: `docs/PLAN_SPEC.md`, `docs/plan.schema.json`, and the system prompt to have
  a plan written by a language model, `docs/LLM_SYSTEM_PROMPT.md` (with its rule 12 on continuity: a movement
  that leaves something and comes back to it stays within one clip). The robot examples are in `examples/`.
- Tests: the fake ComfyUI has fake native, MultiRef and VHS nodes (it no longer runs the plugin).


## 0.49.1

- **↻ new take starts with a new seed** (drawn at random, 🎲 for another one). « ↺ seed of the take redone » puts
  its seed back; with the same prompt, Encore still warns that the take will be identical.

## 0.49

**Portions taken over in a duplicate.** « duplicate » with clips no longer takes clips 1 to k only:

- The dialog shows the selection as small thumbnails, scene by scene (✂ between them). A click takes a clip over
  with its scene from its start, or leaves it free with the rest of its scene: the portions always keep their
  continuity (a clip that continues another one is taken over only with it). « Take over all » is the default.
- The new band shows the clips taken over and an empty box for each clip left free; the clips taken over after
  it hang on it. ▶▶ complete makes only the clips left free; the assembly of the line goes through the clips
  taken over after them.
- The clips left free start from the plan of the selection and stay editable in the master plan, like the clips
  after k before: the master line freezes them as it makes them. Only their length and their link (↪/✂) are
  locked, in the master plan and in the launch panel, so that the portions after them stay at their moment of
  the song; the server refuses another length.
- A clip taken over after a clip left free follows the branch's own take of that clip (the selected one, or the
  one of its master line); before that take exists, its ↻ and + are greyed.

## 0.48.2

- **Pictures to supply**: a picture an imported plan declares without a file shows as a dashed box with its
  label and its note, instead of a broken image. Choose a project image or import one from the computer (or
  drop it): the label gets the file, keeps its name, note and role, so the clips that use it stay right.
  Clicking a picture's thumbnail replaces it, the role kept. The library has a section « Images to supply ».
- **Import by drag and drop** from the computer: on the Resources window (an audio file goes to the section it
  is dropped on, or Encore asks voices or songs), on « Files of the project », on the subject window (pictures,
  voice) and on « Images to supply ». The picture picker imports directly, without the Resources window.
- **↻ new take and + next clip on a clip taken over** from another branch: the new take is a variant of the
  duplicated branch; the branch it comes from does not change.
- **Launch panel, « Plan of the following clips »**: one choice per distinct plan (not per twig), with the
  twig's takes as thumbnails (the new take dashed) and a yellow tag of what changed (« clip 3 changed »).
  Hidden when every twig keeps the same plan.
- **Queue**: a group is dragged by its ≡ handle, a line shows where it lands, the list scrolls at its edges;
  « See the n jobs » opens again.
- The minimap draws the graph from its top; the label of the folded pane of assembled videos no longer blinks.
- Fixed: dropping a file on Encore no longer offers to open it as a plan (« unsaved changes will be lost »).

## 0.48.1

- Fixed: after « Save the plan », the plan shown on the plan screen said version 3, and its checks showed
  « 'version' must be 7 » (the plan saved on disk was right).

## 0.48

**The master plan as a starting pattern, the master line.** A branch has a master plan and a master line; the
twigs are free to go their own way.

- **Master line**: the takes made from the master plan itself, one per clip, in a row at the top of the
  band (« master plan » tag), followed by empty boxes for the clips not generated yet. The first empty box (▶)
  opens the launch panel of that clip (read only; seed, LoRA, upscale can be set); a box is generated once, in
  order. A change goes through « ↻ new take… », which makes a
  fork. After a take of the master line comes the master plan itself.
- **▶▶ complete** (branch header) fills the master line. **▶▶ complete the selection** (selection bar)
  generates the rest of the selected twig's plan.
- **The master plan is frozen once the branch has a take** (or a generation waiting): its clips and its
  subjects (with the files they use) are read only — 🔒 on the clips and in the library; a frozen subject's
  window has no « Save ». Clips can be added at the end (free until the master line generates them), and new
  subjects. The server refuses any other change.
- **duplicate** in the branch header: without the clips (the copy's master plan is free again) or with the clips
  1 to k of the selection. **+ new branch** keeps « Empty » and « From a plan file… ».
- **« Use this plan… » becomes « New branch with this plan… »**: a master plan is never replaced once its
  branch has takes.
- Takes screen: the trees are aligned on the top (the first child of a take is on its row), so the master
  line is a straight row.
- Plan screen: the « H3 prompt » tab of a generated or frozen clip can be read.
- Projects made before: their branches with takes have their master plan frozen as it is; their master line is
  empty (its boxes can be generated).
- Tests: new `d1_api_test`, `d2_ui_test`; `a2_ui_test` and `a3_api_test` follow the changes.

## 0.47

The takes screen and the plan screen, tidied up.

- **Folded branch**: no more ▶▶ on it; folding the branch of the selection moves the selection to the
  first twig (top line of the tree) of the first unfolded branch.
- **◎ Generation running** (top bar of the takes screen): brings the take being generated to the middle of
  the view, unfolding its branch.
- **The name of a branch is a field**: type the new name, Enter or a click elsewhere saves it, Esc gives the
  old one back. No more « rename » button.
- **Overview map**: the graph alone fills it, centred, like in ComfyUI; the frame of the view is cut at its
  edges when the view goes past the graph. The selection is drawn in blue, links included, all along the
  twig.
- **Scrolling down stops** when the lowest take reaches the top of the view.
- **Assembled videos open on a double click**, like the takes. **Every video opened large loops.**
- **Columns mode removed**: the takes are always shown as a tree.
- **Top bar of the takes screen**: the « 1 running · n waiting » label and the Stop button are gone (the
  queue indicator says it all). **Cancel all** in the queue manager (every job of every project, after
  confirmation).
- **Assembly with the video pane folded**: a message says it is added to the queue, and the folded tab
  shows the assemblies waiting or running.
- **Queue indicator**: fixed width; a text too long ends with « … », the whole text is in the tooltip.
- **Progress bar of a generation**: at the bottom of its thumbnail, no longer under « new take » and
  « cancel ».
- **Plan screen**: a row of its own under the project's: « ← Takes », the title (● when changes are not
  saved), ⚙ Plan settings, Import / Use this plan, then ↶ Undo, ↷ Redo and Save the plan with their
  names. The project's buttons stay in the row above. The title no longer shows the chain of take ids
  (it was shown twice).
- Tests: new `c1_ui_test`; `v29_test` follows the new folding rules.

## 0.46

**Subjects, files and anchors** (chantier B). The plan screen no longer asks to write MiniMax's own form:
Encore composes it. **Plans of earlier versions are refused** (version 7 plans only); needs
ComfyUI-H3-ClipPlan **4.0**.

- **Subjects** (character, place, object, outfit, style, action, pose) are kept in the plan, with a
  description, as many pictures as needed (each with what it gives) and, in free mode, a voice. They are
  named `@name` in plain fields: Summary, Shots, Sound, Music. **Files** are the project's: the plan names
  them by a label made automatically. Branches no longer have references of their own: their master plans
  hold the subjects and their pictures.
- **Anchors** of a clip: first frame, keyframes at a given second, last frame.
- **Subjects of the clip**: how closely each one is kept (pictures, voice) and a note for this clip only.
  A counter against H3's limits (9 pictures, 3 voices, 12 files).
- **« H3 prompt » tab**: the prompt MiniMax H3 gets, composed by Encore (numbers of the subjects, pictures
  and voices, definitions, retention, task prefix, opening sentence of a continuation or a new scene), with
  chips giving each number. It can be **written by hand** (`@name` still gets its number); « Back to the
  composed prompt » undoes that.
- **Speakers of the lines found automatically**: the subject named in the sentence of a line, or the one of
  the dialogue whose text matches; numbered S1, S2… in the order they speak. `@name (S)` only to choose
  another speaker.
- **« / » for the camera**: MiniMax's vocabulary of moves (with amplitude and speed), cuts and framings,
  written in English where the caret is.
- **A generated clip keeps its subjects and files** as they were when it was made, even if the plan changes
  them afterwards (plan windows ≡, plan of the selection, branches taking clips over).
- **Common instruction of an edit**: the subjects named with `@`; it opens the summary of the edited clips.
- **Resources**: each file shows whether it is used, used by takes only, or unused; **Delete the unused
  files** removes the unused ones at once.
- **Deleting a project** (🗑 on its card, ☰ Projects): for good, after a confirmation that counts its takes,
  assembled videos and size; its copies in ComfyUI go too. Refused while one of its generations or
  assemblies is waiting or running.
- **▶▶ complete** is no longer greyed while a generation is running.
- Fixed: a clip added after the segment of an edited video kept `<Video 1>` in its texts.
- Development: `plan_core.compose_clip` (identical in the plugin), `snapshot_defs`, `preview`
  (`POST /plan/compose`), `resources.usages` and `delete_unused`, `projects.delete_project`; new tests
  `b1_api_test`, `b2_ui_test`; `sha_test` and `roundtrip_test` removed.

## 0.45.1

- README: new screenshots (takes screen, launch panel, plan of the selection, plan window, queue); the
  screenshot script works again (the song is the project's since 0.43). No change to the application.

## 0.45

- **« Use this plan… »** on the plan of a selection: its plan (the generated clips as they were made, then what
  follows) becomes **the master plan of its branch** (the previous one goes to the trash, from which it comes back
  in one click) or the master plan of **a new branch** with the settings of that branch (nothing taken over,
  everything to generate; the current branch does not change). To try prompts that work in other branches.
- **A generation still queued or running can be chosen** with a click, like a take: the selection goes through the
  take it will make; « Plan of the selection… », « Use this plan… » and « ▶ assemble » (planned after it) work
  without waiting. Once made, the take stays chosen.
- Development: `projects.use_twig_plan`, `trash.replace_master`; the twig of a selection can go through a take not
  made yet (`plans.PENDING`). Tests in `a3_api_test`, `a3_ui_test`.

## 0.44.1

- Fixed: the **Project settings** (diffusion model, sampling, LoRA stack, previews…) were no longer saved since
  0.42 (« internal error … save_settings »), and « Apply the default settings » failed the same way. A test now
  changes the model of a project and checks that the next generation uses it.

## 0.44

**Deleting and the trash** (chantier A, lot 3).

- **🗑 on a take** (on hover): deletes it with every take made after it, in any branch. The confirmation lists
  them by clip, and says what a branch that took the take over keeps (« « Branch 3 » will keep clips 1 to 2
  only »). Refused while a generation queued or running needs one of them.
- **Deleting a branch** no longer deletes the takes another branch takes over: they stay, shown in that branch.
- **Trash** (« Trash… » button of the project): nothing is erased when something is deleted. A take with what
  followed it, or a branch with its takes, master plan and assembled videos, waits there: **Restore** puts it back
  whole (and the clips other branches took over); **Erase** or **Empty the trash** deletes the files for good.
- **Ctrl+Z / Ctrl+Y** only where the plan is edited (plan screen, launch panel): no more change to the plan by
  mistake from the takes screen.
- **« + next clip »** with no clip planned (neither the selection nor the master plan): a copy of the clip before
  (prompt, length, references, lines), continuing it (↪).
- **The launch panel lies over the screen**: the takes and the assembled videos no longer move; the take it starts
  from is brought beside it, and the view goes back when it closes.
- Fixed: scrolled to the bottom (last branch at the top of the view), the frame of the overview went out of it.
- Development: new `encore/trash.py` and `ui/plan_trash.js`; new tests `a3_api_test`, `a3_ui_test`.

## 0.43

**Branches** (chantier A, lot 2). Projects of earlier versions are not converted.

- **The project holds what the video is; branches hold variations.** Mode (music video or free), video (none,
  continue one, edit one) and its file, song and context are set in **Project settings**, the same for every
  branch, and fixed by the first take of the project. A branch keeps its picture size, the segment of the video
  (in its master plan), its reference files, LoRA and upscale.
- **New branch window**: empty, **from a plan file**, or **duplicate a branch** — without clips, or **taking over
  the clips 1 to k of the selection** (by reference, nothing is copied: they show dimmed, « ⇡ Branch 1 », and
  generation goes on from clip k+1). The window says which references stay fixed (used by a clip taken over).
- **Branch settings window** (one « settings… » button instead of references…, LoRA…, upscale…): what the takes
  fix is greyed from the start, with a tooltip saying why and how (duplicate the branch); no more refusal after
  the change. The same in the plan settings (segment) and the project settings.
- **New scenes (✂) follow the selection again**, as before the refonte: a new-scene take hangs on the take selected
  before it when it starts there at the same moment of the song (free mode: always). Plan of the selection, ▶▶ and
  assemblies follow.
- **« + next clip » after every take without continuation**, even past the end of the plan: the panel is
  pre-filled with the next clip of the selection's plan, else of the master plan, else a new clip taking over the
  one before.
- **↻ new take…** also on a generation still queued or running.
- **Import a plan…** only on the master plan screen of a branch, greyed once the branch has takes (make a new
  branch from the file). While the project has no take, an imported or saved plan sets its mode, video and context.
- Fixed: the launch panel showed the pictures of the selected branch instead of its own.
- Development: new `ui/plan_branch.js`; `plans.cut_fits`, `plans.fits_map`, `projects.new_branch`,
  `projects.set_essence`; new tests `a2_api_test`, `a2_ui_test`, `unit/cuts_test.py`.

## 0.42

**Each twig has its own plan** (chantier A, lot 1). Projects of earlier versions are not converted: start new
projects.

- **A take never goes stale any more.** Each branch has a **master plan**; each take records the plan of what
  follows it. The plan of a twig (a take and the takes it continues) is the frozen part of each of its takes, then
  the plan that follows its last take. Changing the master plan or the plan of one twig changes nothing for the
  others. Invalidated takes (yellow stripes), ⟲ redo and the assembly of invalidated takes are gone.
- **The takes screen is the main screen.** The Plan tab is replaced by a plan screen opened from it: **master
  plan…** (branch header) or **Plan of the selection…** (new selection bar above the graph), back with
  **← Takes**. In the plan of a selection, the clips already generated show 🔒 and are read only; clips can be
  added or changed after them.
- **Launch panel**: **↻ new take…** and **+ next clip…** open a panel over the takes: which twig's plan to start
  from (when several go through the take; hover highlights it), seed (a new take keeps the seed of the take it
  redoes, 🎲 for a random one, warning when the take would be identical; the next clip gets a random seed),
  LoRA and upscale of the take, and the clip in the plan editor. It replaces the « tuned take » dialog (▾).
- **The selection is a twig**: clicking a take selects it and the takes it continues. ▶▶ completes the selected
  twig to the end of its plan; ▶ assemble 1–k assembles the twig of the take.
- **Frozen once a branch has a take**: its size, its song, the files of its references already used, and the
  plan settings that the takes depend on (mode, start or edited video, context). The start video can only be
  changed while no branch has a take. Assembly options stay free.
- **Import a plan…** goes into a branch: it replaces the master plan of a branch without takes, otherwise it makes
  a new branch. The seeds of the file are ignored. A new project starts with « Branch 1 »; a new branch copies the
  master plan of the last one.
- **Removed**: checkpoints (and the automatic checkpoint limit of the home page), the per-clip LoRA (⚙ of a clip
  column). Deleting a branch deletes its takes,
  plans and videos for good.
- Development: new `encore/plans.py` and `ui/plan_launch.js`; `encore/checkpoints.py` removed; new tests
  `a1_api_test`, `a1_ui_test`; `v24_test` and `v24_ui_test` removed. Plugin unchanged (3.11).

## 0.41

No change in behaviour: code reorganisation for maintenance.

- `encore/engine.py` (2,400 lines) loses its stateless parts, moved to their own files: `encore/workflows.py`
  (ComfyUI workflows, latent upscale, missing nodes), `encore/exports.py` (assembled videos: names, info files,
  list) and `encore/diagnostic.py` (preview diagnostic). The moved code is unchanged.
- New [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (in French): which file does what, the sections of the engine
  and its shared state, where to make a change, and which tests to run for each file.
- The test pictures (`tests/fixtures/*.png`) are back in the delivered archive: they were missing from 0.40's.

## 0.40

- **Video editing rolled back: it works as in 0.38 again** (plugin 3.11). The 0.39 sharpness fix broke the
  consistency between clips (for instance the red dress lost in clip 2): the reference video is the original
  video over its whole length again, and Encore no longer sends the takes' previews to ComfyUI. Takes made in
  0.39 for edit clips that continue another one are outdated. For the final render of an edit, avoid the latent
  upscale.
- **New: the final video is assembled by Encore with ffmpeg**, from the takes' previews, without ComfyUI's queue
  and without decoding the latents again. It can run while a generation is going on. Same result as the plugin's
  assembly: overlaps removed (or crossfaded), start video, song, each take's sound in free mode, original sound
  over the edited part. The queue shows « assembling (ffmpeg)… N % ». When a take has no preview or ffmpeg is
  not found, the plugin assembles as before; `"assembly_engine": "plugin"` in config.json forces it. The video's
  information file says which one made it. The previews are re-encoded at the configured crf.
- Kept from 0.39: in the Takes tab, the last branch scrolls up to the top of the view.

## 0.39

- **Fixed: edited videos lost sharpness clip after clip** (with a latent upscale above all). An edit clip that
  continues the previous one now gets, as the start of its reference video, the frames of the take it continues
  instead of the original video, so that H3 is no longer torn between the two (plugin 3.10). Encore sends the
  take's preview to ComfyUI with its latent when needed. The takes of edit clips that continue another one,
  made before, are stale: generate them again.
- Takes tab: scrolled down to the bottom, the last branch now comes up to the top of the view (it used to stay
  at the bottom of the screen).

## 0.38

- **New, edited video: the common instruction.** The edit common to the clips is written once, in
  « ✎ Common instruction », the first entry of the clip list (in its own editor, with the references on
  the right: drag one or type `@`), and put in the prompts as `{edit}` (« Cut on the shots » does it; no
  more TODO). A picture it names is added to every clip that uses it. The entry says which clips use it,
  which have their own text, and shows how H3 gets it; the settings show it on one line. Needs the
  plugin 3.9.
- **New, edited video: going on after the segment.** The clips that end after the end of the segment
  continue the video instead of being an error: the timeline shows the end of the segment, the edited
  clips have 🎞, the settings say which clips edit and which continue. A clip added after the segment gets
  a fresh prompt (no `<Video 1>`, which is an error there). « Cut on the shots » keeps these clips. With
  the original sound, the final video keeps it over the edited part only.
- The « Preview sent to H3 » tab shows `{edit}` replaced.
- Plans are saved in version 6 (sent in version 6 when they edit a video, in version 4 otherwise).

## 0.37

- **New: editing an existing video** (free mode; needs the plugin 3.8). In ⚙ Plan settings, the « Video »
  section offers « No video / Continue a video / Edit a video ». When editing, the timeline of the plan is the
  chosen segment and each clip edits its own slice of it, given to H3 as `<Video 1>` with its sound; the
  clip's voices are numbered after it. The final video keeps the original sound of the segment (default) or
  the sound H3 made.
- **✂ Cut on the shots**: the changes of shot of the segment are found (ffmpeg) and the clips made from them:
  a new scene at each change of shot, long shots cut in equal parts that continue each other, clips of at
  most 10.1 s by default. Each clip gets a prompt that keeps the framing, motion and timing of `<Video 1>`;
  only the edit is left to write (TODO).
- The branches are told when they do not have the video's proportions, and given them on request.
- Takes tab: the empty card of a clip shows the part of the video it edits (hover: plays it).
- Plans are saved in version 5; plans without an edited video are sent to ComfyUI in version 4, so that the
  plugin 3.7 still reads them.

## 0.36

- **Fixed**: the start video card of the Takes tab was slow to appear (it loaded the whole video file), was
  reloaded each time the tab was drawn again (a new take reset them all), and could go on playing without the
  mouse on it. It now plays a small copy of the segment only (270 pixels high, sound kept), made once by ffmpeg
  in the background (the card says « preparing… » meanwhile) and made again when the video or the segment
  changes; it works for videos the browser cannot play too. The same player is kept when the tab is drawn
  again, and it is stopped like the takes' thumbnails when it plays without the mouse on it. Without ffmpeg,
  the card plays the file itself from the start of the segment. The cards of assembled videos in the graph
  also keep their player. Deleting the video deletes its copies.

## 0.35

- **Fixed**: in the Takes tab, with more assembled videos than the side pane could hold, their thumbnails were
  squeezed into thin strips and the pane did not scroll. They now keep their size and the list scrolls (scroll
  bar and wheel).

## 0.34

- **Fixed**: a big file (a video, typically) was refused by ComfyUI (« 413 … Maximum request body size
  104857600 exceeded »): its upload route takes 100 MB at most by default. When ComfyUI's folder is known,
  Encore now copies the files straight into ComfyUI's `input` folder (and the takes into `output`), with no size
  limit, the progress still shown in the queue. Otherwise the upload route stays, and a refusal now says what to
  do: give ComfyUI's folder, or start ComfyUI with `--max-upload-size 4096`.
- **New**: a video the browser cannot play (AVI, ProRes, HEVC…; the player stayed grey) gets a light playable
  copy (H.264, 540 pixels high at most, sound kept), made by ffmpeg with its progress under the player (cancel
  possible). The players of the plan settings and of the resources use it; ComfyUI always gets the original.
  ffmpeg is the one of imageio-ffmpeg in ComfyUI's Python (the plugin's), else the one on the PATH. Deleting
  the video deletes its copy.

## 0.33

- **Fixed**: with the upscale on, clip 1 continuing the start video lost the video in the second pass: the
  video's last frames were not put back (nor protected), so the second pass redrew them from the blurry first pass
  and the character could turn into a similar but different one. They now go back into the second pass, as for
  the clips that continue another clip.

## 0.32

- **Fixed**: the 🗑 button of a resource was hidden when its file name was long (it was cut off with the name). It
  now stays visible: in the corner of the thumbnail, or at the end of the line.

## 0.31

- **Start video, all in the plan settings**: the video is chosen (or imported) in ⚙ Plan settings > Start video,
  one for the project, used by every branch. It is no longer a reference of the branches nor of the plan's
  reference list. Changing it asks first when takes of clip 1 use it.
- **Start video column** in the Takes tab, before clip 1, when the segment opens the final video: the segment in
  each branch, linked to the takes of clip 1 that continue it (hover: plays; click: its settings).
- **Big files**: an import shows a progress window (file, %, MB, cancel) and is written as it arrives, never held
  in memory; files are sent to ComfyUI piece by piece, the queue showing the progress.
- **Deleting resources** (🗑 in Resources): refused while a branch or the start video uses the file, after a
  warning when only checkpoints or takes need it. The copy in ComfyUI's input folder goes too. Total size shown.
- Checkpoints keep the start video too.
- **Fixed**: « null » written in the plan settings (free mode, start video).

## 0.30

- **Start from an existing video**: in ⚙ Plan settings, « Start video »: clip 1 continues a segment of a
  video file (same shot) or cuts after it. The video is imported in Resources (new « Videos » section) and
  chosen per branch in « references… ». The segment is chosen in a player (« ⇤ here » / « here ⇥ », « ▶ play
  the segment ») and snapped onto the frame grid. Option: the segment opens the final video, or is only a
  springboard. Music video: the song starts with the video (default) or after it (the video keeps its own
  sound). The segment shows on the Plan tab's timeline and in the branch header.
- Changing the branch's video file or the segment invalidates the takes of clip 1 and those that continue them.
- **Needs ComfyUI-H3-ClipPlan 3.7**: plans are now version 4 (the installation screen asks for the update).

## 0.29

- **Folded branches**: they all have the same width, the ▶▶ buttons lined up on the right; no more
  « · selection » label.
- **A folded branch never holds the selection**: folding the branch of the selection moves it to an
  unfolded branch (the one of the latest valid take of clip 1), and a take finished in a folded branch
  is not chosen on its own.
- **At least one branch stays unfolded**: the fold arrow of the last one is greyed out.
- **For the GitHub repository**: a README with the logo, screenshots and a quick start, the GPL-3.0 license,
  and `tests/screenshots/` that makes the screenshots.

## 0.28

- **Upscale of a take, simpler**: the « tuned take » dialog (▾) no longer has the « as the branch / with /
  without » choice. It shows the branch's upscale settings on a folded line (« like branch « X » »);
  **modify…** unfolds the full form to change them, or turn upscale off, for this take only; **reset to
  the branch's settings** goes back to them.
- **Removed: upscale per clip** (⚙ of the column): only the clip LoRA remain. The « with / without » choice
  and own settings given to a clip in 0.27 are ignored.
- **Plan window ≡: Generation block**: models, LoRA, upscale settings and where they come from, seed, size,
  reference image size and song — those used for a take or a running generation, or those that would be
  used if launched now (placeholder, column header).
- **Fixed**: « nullnullnull » written in the « tuned take » dialog (and in a few other windows).

## 0.27

- **≡ (plan) also on the « generate » and « following » boxes** (the plan of the clip now, to read the
  prompt again before launching) **and on a generation queued or running** (the plan it was launched with,
  compared with the plan now).
- **Upscale settings of a clip and of a take**: the clip settings (⚙ of the column) can have their own
  upscale settings (model, start size, passes…), used for this clip in every branch; the « tuned take »
  dialog (▾) can give settings for one take only, kept by the take (« ⟲ redo » and ▾ start again from
  them). The plan window of a take says which settings it was made with.
- **▶▶ « complete »**: a fixed label (it no longer overflows the branch header); what it will do is in its
  tooltip.
- **Version check**: when the page and the server running are not the same version (Encore updated while
  it was running), a banner asks to restart Encore.
- Last French texts translated (checkpoint made before an import, sigma errors of the upscale, seed field).

## 0.26

- **Sources in the repository**: the interface's sources are now in `ui/` (`python ui/build.py` builds
  `web/index.html`), the tests in `tests/` (`python tests/run_tests.py`, see `tests/README.md`), with a fake
  ComfyUI that runs the real plugin code.
- **New test**: the validity of the takes, computed both by the server and by the page, is checked to give
  the same result (and the same fingerprints) on a set of cases.
- **Removed**: the code of the app that the plugin served until its version 3.6 (it no longer exists), and of
  the even older « open the project folder » mode of the Takes tab. Nothing changes in use.
- **Fix**: editing the « detailed_description » of a continuation clip whose opening sentence was written
  without the sound sentence (free mode, plans made before or by an LLM) rewrote that sentence, which
  invalidated the clip's takes. An ordinary edit now keeps the opening sentence as it is; only « use the
  right sentence » replaces it.

## 0.25

- **Security**: Encore refuses requests from other web pages (another site, or a site whose name points
  to your PC); `--host 0.0.0.0` to open it from another device of your network.
- **ComfyUI restarted or unreachable**: the jobs it lost go back to Encore's queue and are sent again
  (twice at most); pictures, voices and takes are sent again too, also after a change of ComfyUI's address.
  With the English interface, a ComfyUI unreachable at dispatch made the job fail: it now waits.
- **Takes tab**: on an invalidated take, « ⚠ ▶ assemble » moved to the bottom left of the picture (it hid
  « ⟲ redo »); ▶▶ says « generating… » in English too; the Takes tab works when Encore is opened by its
  network address (no secure context).
- **Assembling invalidated takes** works after a reference was renamed.
- Remaining French texts translated (decimals of the info sheets, Hugging Face messages, install scripts).
  In `.infos.json`, `branche` becomes `branch` (old sheets still read) and `video.clips` is a number.

## 0.24

- **Plan of a clip** (≡ in the column header) and **plan of a take** (≡ on a take): the plan the take was made
  with, compared with the plan now (fields, prompt word by word, reference pictures, song passage).
  Takes record their plan from now on; older ones are looked for in the plans Encore keeps.
- **Fold a branch** (▾ / ▸): a thin band with name, take count and ▶▶; remembered per project.
- **Assemble invalidated takes**: « ⚠ ▶ assemble 1–k » assembles the takes really made, after a
  confirmation; refused if picture sizes differ; the info sheet lists them.

## 0.23

- **ComfyUI shared with other work**: Encore shows the jobs ahead of its own in ComfyUI and gives its time
  estimates as minimums; « pause now » and « cancel » interrupt only Encore's job.

## 0.22

- **Light theme** (☀/☾ in the top bar, or Default settings › Theme).

## 0.21

- **Languages**: English by default, French; one file per language in `encore/locales` (add yours). The
  language is chosen in Default settings.

## 0.20

- **Plan tab redesign**: subjects (@names with autocomplete, drag and drop), retention rows, summary,
  one block per shot with its automatic opening sentence, « ↺ from the previous clip »; a new clip takes over
  subjects, retention, style, soundscape and references; reference thumbnails, voices and the song passage of
  the clip playable; plan settings in « ⚙ Plan settings ».
- **Takes tab**: the ▾ dialog of a take starts from that take's LoRA and upscale; every list of 8 choices or
  more has a filter field.

## 0.19

- ▶▶ can assemble the branch at the end; « ▶ assemble 1–k » on a queued take plans the assembly.
- **Lots**: what one ▶▶ launches moves, pauses and cancels as one block; a failure stops only what depends on it.

## 0.18

- « + clip k next » box after each take, ↻ (another take from the same previous take), ▶▶ (fill every hole of
  a branch), « tuned take » dialog (LoRA, upscale, seed), ⟲ redo with the same seed.

## 0.17

- **Renamed Encore**, with its icon. Welcome screen on first start: ComfyUI's folder and Python, required node
  packs installed by `git clone` (optional ones on request), default models downloaded (disk space checked),
  ComfyUI connection indicator. Linux install scripts (0.17.x).

## 0.6 to 0.16 (H3 Studio)

- Local server and browser interface driving ComfyUI through its API; projects in their own folder (plan and
  resources copied in); checkpoints of the whole project state; takes kept forever and invalidated (never
  deleted) when what made them changes.
- Branches of takes, each with its own references, picture size and song; LoRA stacks (project, branch, clip,
  take); latent upscale; live preview during generation (ComfyUI's or KJNodes'); queue with estimates,
  pause and reordering; assembled videos with their info sheet.
