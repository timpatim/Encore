# Encore's tests

```bash
python tests/run_tests.py                                   # unit tests (a few seconds)
python tests/run_tests.py --e2e                             # + end-to-end tests (~25 min)
python tests/run_tests.py --e2e v25                         # only the end-to-end tests whose name contains v25
```

The first line printed gives the version tested. Since 0.50 the tests no longer need the ComfyUI-H3-ClipPlan
plugin.

## Unit tests (`unit/`) — need node

| Test | What it checks |
|---|---|
| `sections_test.js` | the plan screen (plan v7): subjects a clip names, files in the order the server numbers them, file labels, renaming a subject, checks of the page |
| `parity_test.py` | the timing of a start video, the slices of an edited video and (0.62.4) the voices of a clip — only the subjects that speak, `voice_use`, a prompt by hand keeps them all — are the same on the server (`encore/plan_core.py`) and in the page (`ui/plan_core.js`) |
| `cuts_test.py` | new scenes (✂) that fit after another take of the clip before |
| `cache_test.py` | 0.63.4: the takes' records in memory: a second call reads nothing; a new take, a new clip folder, a record rewritten in place, a deleted take or folder are seen; preview found without a stat; plans.json and project.json read again when they change, plans.load a copy |
| `parity_test.py` (0.64) | also 8 timing variants: visible lengths, new scenes without lead-in, continuations with their context, the same verdict (17k + 5 / 17k) and the same timing in Python and in the page |
| `sigmas_test.py` | 0.54: the noise levels Encore computes (« simple » with the video sigma shift: 100 99 97 95 92 88 80 63 0 at 12 / 8 steps), the end softened (formula, only the tail moves, order kept), when it applies, ManualSigmas in the workflow |
| `retouch_test.js` | 0.53, frames to retouch: file names, frames cut for the clips chosen, where retouched pictures go and what is refused (name, clip, locked, continues, time, twice, 9 pictures), anchors replaced |
| `latents_test.py` | 0.50: a take's latent written in MultiRef's `.safetensors` format; an old `.pt` of the plugin rewritten without torch (and refused when it holds anything else); 0.56: a latent cut back to its planned frames (Geiru drop), F32 and F16; 0.73.2: `split_to_comfy_latents` stock `.latent` export |
| `maintainability_test.py` | server routing/security, atomic writes, `_compose_launch_plan` cut-predecessor cases (0.73.1), branch-level model/LoRA/sampling & legacy migration (0.74.0), context-aware ETA estimation by MP/sampler/steps & node 75 tracking (0.74.1) |
| `merge_test.py` | 0.67: plan merge analysis, `continue` cascade blocking, musical duration segment matching, split-clip replacement, subject conflict renaming, and `extract_clip` |
| `edit_intervals_test.py` | 0.69: multi-interval video editing (`edit_start`, `edit: false`), Python/JS parity, scene auto-detection, and in-place `insert_branch_clips` / `remove_branch_clips` take shifting |

## End-to-end tests (`e2e/`) — Linux or WSL

Each test starts Encore's server on its own port with a project folder in `/tmp`, the fake ComfyUI of
`mock/` (port 8771) and a headless browser. Needs `pip install pillow numpy playwright`, then
`playwright install chromium` (or `CHROME=/path/to/chrome`). The fake ComfyUI has fake models and fake nodes
(ComfyUI's own, MultiRef, VHS): each node checks what it gets like ComfyUI would, and writes outputs of the right
form (a `.safetensors` latent, a preview video); what the nodes received is kept for the tests. `ffmpeg` must be
on the PATH (Encore cuts the voices and the pieces of video with it, and assembles). Logs and screenshots: `e2e/out/`.

The tests are run in a fixed order (`run_tests.py`): some reuse the project made by the one before.
`v24_test`, `v25_test`, `v25_ui_test`, `v28_test`, `v29_test`, `v30_test` and `v31_test` check their results themselves (PASS / FAIL lines); the others are
mostly scenarios that must run through without error, page error or exception — their printed values are
for a human reader (`e2e/out/<test>.log`).

| Test | Scenario |
|---|---|
| `v20_test` | Plan screen: music video project, subjects, @ autocompletion, song passage |
| `v20b_test` | Plan tab on a free-mode plan (prompts untouched by viewing), tuned take dialog, filtered lists |
| `v21_test`, `v21b_test` | English interface: no French text left |
| `v22_test` | light theme |
| `v23_test` | ComfyUI busy with other work, targeted interrupt |
| `leaf_test`, `infos_test` | assembling from a take, assembled videos and their info sheets, checkpoints |
| `upscale_test` | latent upscale settings and the workflow sent to ComfyUI |
| `queue_ui_test` | queue: groups, moving, cancelling |
| `v24_test`, `v24_ui_test` | plan of a take, assembling invalidated takes, folding branches |
| `v25_test`, `v25_ui_test` | refusing other pages' requests, ComfyUI unreachable / restarted, buttons of an invalidated take, page opened by network address |
| `v28_test` | ≡ on « generate » boxes and queued generations with the « Generation » block, ▶▶ label, upscale settings of a take (folded form of ▾), LoRA-only column settings, version banner, no « null » in the windows |
| `v29_test` | folded branches: same width, no « selection » label, the selection moves to an unfolded branch, at least one branch stays unfolded |
| `v30_test` | start video: the project's video (plan settings), clip 1 continuing the segment (read and encoded), validity, assembly with and without the segment, plan settings without « null », timeline, start video column |
| `v38_test` | edited video: common instruction, clips after the segment, sound; 0.52.4: the instruction recalled in an edited clip and its fields' hints, the slice of the video on every cell and on a generation waiting |
| `a1_api_test`, `a1_ui_test` | plans of a branch and of each take, the plan of the selection, frozen clips |
| `a2_api_test`, `a2_ui_test` | the project's essence, branches (empty, from a file, duplicated with its clips copied), frozen settings |
| `a3_api_test`, `a3_ui_test` | deleting a take or a branch, the trash, « Use this plan… », choosing a generation still queued |
| `b1_api_test` | plan v7: the composed H3 prompt (numbers, definitions, anchors, speakers), a prompt written by hand, the subjects and files frozen in a take, ▶▶ during a generation, the state of the files and deleting the unused ones, deleting a project |
| `b2_ui_test` | plan screen v7: library, subject window, subjects of the clip, anchors, @ and / lists, « H3 prompt » tab and writing by hand, Resources window, deleting a project |
| `c1_ui_test` | 0.47: no columns mode, no Stop in the bar, ◎ to the generation running, branch name edited in place, scrolling down stops at the lowest take, the minimap filled by the graph, an assembly shown on the folded pane, assembled videos on a double click and looping, « Cancel all », the plan screen's own row |
| `d1_api_test` | 0.48: the master line (generated once, in order; no suite), the master plan frozen by the takes (clips, subjects, files; clips and subjects added), ▶▶ of a branch and of a selection, « New branch with this plan », a duplicated branch's line |
| `d2_ui_test` | 0.48: the master line on the takes screen (cells, row), ▶▶ of the branch and of the selection, the frozen master plan screen, « duplicate », « + new branch », « New branch with this plan… » |
| `e1_ui_test` | 0.48.2: pictures to supply (dashed box, picker, replace, « Images to supply »), import by drop from the computer, ↻ on a copied clip, « Plan of the following clips », queue handle and « see the n jobs », minimap top, folded pane label |
| `f1_api_test` | 0.49: portions copied in a duplicate (start of a scene; 0.60: real copies), clips left free made by ▶▶, the twig through them, assemblies; 0.52.3: a clip left free takes the subjects of the copy's master plan (a picture changed there) |
| `f1_ui_test` | 0.49: the duplicate dialog (thumbnails by scene), the band (boxes of the clips left free), a clip left free editable in the master plan with its length locked (also in the launch panel) |
| `g1_setup_test` | 0.50: the installation screen without ComfyUI-H3-ClipPlan (MultiRef and VHS required with the nodes used, ComfyUI's own nodes, the ffmpeg found, an old plugin folder pointed out) |
| `g2_notify_test` | 0.51–0.52: notifications through a fake ntfy server (a start when nothing ran, an end grouped with the next start, assembly, error, the queue state, « Send a test », off, out of reach), « 📊 State » (the button, the commands topic listened to, the answer) and the branch header that stays at the top (0.52.1: in the pinned layer, without moving) |
| `i1_retouch_test` | 0.53: frames to retouch of an edited video (exact frames at the branch size, folder and zip, the window, the summary with refusals, the anchors placed and given to H3); each branch's cells cut with its own clip lengths |
| `j1_log_test` | 0.53.1: the error log (a failed generation with ComfyUI's whole error, a job removed, the connection; « See the log… »); an assembled video deleted into the trash from the side pane and from the « Assembled videos » window, restored; a take shown in a branch and its copy has its video in both cards |
| `k1_short_video_test` | 0.53.3: a 5 s video edited with the default segment of 0 to 10 s: the segment brought back inside the video (video chosen, plan saved, plan settings), « Cut on the shots » only inside the video, a clip past the end refused before ComfyUI; 0.53.4: the example clip after the segment not kept unless asked, the segment ending where the clips end |
| `l1_consistency_test` | 0.53.5: delayed saves in order (page id and number; an older one ignored and logged), two changes of one project at once both kept, a LoRA added then chosen with the first save held up, the settings window reading the server and « Saved ✓ », a late answer of another project not applied |
| `m1_scene_test` | 0.53.6: a new scene launched before the clips ahead of it (its box active, its take on the line), a continued clip refused alone, 0.53.7: a clip continuing it and a new take of it before clips 1-4, its twig plan, the the portion 5–6 assembled until then (0.53.9), only the launched clip frozen in the master plan (clip 3 edited meanwhile), ▶▶ then the assembly with the five clips |
| `o1_gaps_test` | 0.53.9: a selection with a gap (1 → 2 ⋯ 5 → 6) kept by the harvest, the save and the trash; its plan (gap from the master plan); portion assembly (1–2, 5–6: lengths, infos, labels on the takes and the bar); the duplicate dialog (⋯, gap left free); folding past the gap; in the copy: its plan, 5–6, ▶▶ filling the gap then the whole video |
| `p1_sigma_tail_test` | 0.54: « soften the end of denoising » per branch: BasicScheduler off, ManualSigmas with the levels on, recorded by the take (plan window, video information), none with the latent upscale or another scheduler, kept by a copy of the branch, the branch window (change, switch off, the no-effect warning) |
| `q1_view_test` | 0.54.1: deleting a take keeps the view and the other thumbnails (the same `<video>`), the master plan and back puts the view back, the plan screen never shows before the takes screen at start-up |
| `r1_scene_links_test` | 0.54.2: 🗑 takes only the takes that continue (a new scene after it stays: selection, plan with the gap, portion assembled; 0.60: the copies in a duplicated branch untouched), a new scene queued after a take neither blocks its deletion nor is cancelled with the generation before it, the master line launched in any order stays on one row |
| `s1_vsr_test` | 0.55: RelayVSR — a take ×2 (default) / ×4 with the native nodes (upscaled/, its card's badge and dialog), an assembled video ×2 (its takes not made yet, then the same assembly at twice the size, listed under the original), models missing said, an older video upscaled from its information file, the trash (an upscaled version alone, or with its take) |
| `t1_compare_test` | 0.55.1: the large viewer of an edit take — « Edited », « Side by side », « Curtain »: the take's own original passage made at its size (frame for frame), played/paused/moved with the edited video and silent, the bar dragged, the mode remembered |
| `u1_geiru_test` | 0.56: « tampon de fin » (Geiru drop) — 0.58: in free mode the buffer silent (silence encoded, the mask on the sound: its values with and without context, wired after the context; none when off); each clip generated 17 frames longer (the take records its tail and its context), the clip after it continues from a copy of the latent cut back to the planned frames (video and audio steps), a take made without it never cut, the assembly of the planned parts only, the information file, a copied branch, the song padded with silence; the branch window, a thumbnail resting in the planned part, the viewer's short version and « Long version » with its parts marked |
| `w1_queue_test` | 0.57: the queue's finished list (done, cancelled, newest first; file, record, time), thumbnails kept between drawings, the live preview (a KJNodes video, then a picture; in the line, large, on the phone), a double-click on a take (its viewer, above the queue) or an assembly, « Clear finished », empty after a restart; the mobile page: its own port, the queue, a take's video with ranges, nothing else (no project file, no API, no POST), a phone viewport (sections, thumbnail, full-screen play, the phone's « back » closing it), switched off and on from the home screen 0.62.6: the mobile page's ⓘ Infos — a finished take (its prompt again, its pictures, its models), an assembly (its header), a generation waiting (the prompt about to be sent), an unknown one (404); ⓘ on a line and in the viewer. |
| `x1_master_next_test` | 0.59: « next clip » past the master plan's end — nothing added when the panel is closed; launched, the clip (as changed in the panel, a name of its own, no seed) becomes the master plan's next clip, the master line knows it without a reload and shows its empty cell on its row; a clip the master plan has is not added again; the clip after it is added in turn |
| `y1_copies_test` | 0.60: a duplicate copies its takes — the user's case (new takes in the selection, 1-3 and 7-8 kept): new ids, own files, the new branch's line, « copy of », links between the copies; a click on a copy selects in the new branch only, a take after the copy of a scene start waits for nothing; the ⧉ badge (its text, hover lights the original, a click unfolds its branch and takes the view to it, greyed once the original is deleted) |
| `y2_faces_test` | 0.61: faces refined (FaceRefine) — availability (pack, detector missing said), wrong lists refused, one face (the pass from the click: closest_to_xy, 512 canvas, 4 steps at its strength, the take's sound held, its prompt and pictures; `faces/` with the take's own sound, detection video, list; 0.61.1: the paste mask — white crops stitched on black, no colour match — and only the faces change, the rest the take's own pixels; clicks scaled to the real video size; 0.62: two runs — the analysis then the refinement with MultiRef's spatial mask (a strength video per face, denoise 1.0) — the curves kept per frame, the curves' shape (full strength from ×2, 0.30 at ×1, paste gone under ×0.9, smoothed); 0.62.1: the faces blended over 8 frames before the cut with the clip that continues the take (frame by frame), the length unchanged, the setting at 0 gives a plain cut; 0.62.2: the margin around the face's box, 80 canvas px by default, the same for picture and mask, its setting held in 0–256; 0.62.3: the « near » strength per face — 0.30 by default, out of bounds refused, brought down to the strength, given to the curves — and the sizes kept in the sheet), the same list refused, a face added (one pass on the refined version), a face changed (all again, chained), a run that fails keeps the version, the ×2 from the refined version and sent to the trash when refined again, the assembly takes it, a duplicate copies it; the page: ☺ badge and button, the window (a click = a numbered dot, strength, « Refine », add / remove), before / after (modes, the two videos, 0.62.3: the values of the frame shown), trash from the window and with the take 0.62.6: the mobile page's ⓘ Infos of a refinement (the take refined, its prompt, its face's strengths). |
| `z1_keep_media_test` | 0.62.5: an imported plan keeps the media of the plan it replaces — the subjects of the same name their pictures and voice with their real files, the other files of the same label and kind their real file (not another kind, not a new label), the rest the new plan's, what was kept said; unticked (`keep=0`) the file as it is; a new branch from a file with `keep_from` the media of that branch, without it the file as it is |
| `z2_retake_test` | 0.63: « ↻ refaire en gardant la suite » — what the button says (the tree, the selected chain, the end kept; refused after a new scene); the workflow (start from the take before, the old take's end at frame 170 with its sound, masks one value per latent / audio step; music video and latent upscale built right; the masks' values); the new take (sister, off the line, retake_of); the tree copied after it up to the new scene (parents, ⧉ same branch, files, plans after them), the old takes kept, the selection on the copy of the chain chosen; the chain only; refused when the clip's length changed; the page: ↻⇥ only on takes continued, its window, a launch |
| `z3_highlight_test` | 0.63.1: the clip's description coloured (subject by kind, unknown marked, (S), the line and its language, [Shot N], the time, the words), the layer exactly under the textarea (box, font, padding, line height; its text transparent), colouring as one types; the H3 prompt (<Picture N>, section names) without writing a prompt by hand; each subject's clips (as `H3.clipSubjects` gives them, in runs), hovering lights them in the list, a click goes to the clip, the same in the subject's window |
| `z4_busy_test` | 0.63.2: a command clicked (the server's answer held 3 s): the page blocked at once, nothing shown before 0.3 s, then dimmed with a spinner; the block is what lies under the mouse, the keyboard does nothing (Escape does not close the window under it); « the server is working on it… N s » after 2 s; all unblocked at the answer, the command sent once |
| `z7_visible_test` | 0.64: a v7 plan imported is converted (continuations less 39, new scene unchanged, no crossfade); shot times moved by the context for a continuation only, no lead-in sentence; a continuation of 17k + 5 refused; generated lengths 209/209/209/175/175 with contexts 0/39/39/39/0, the new scene starting right after clip 4; the plan of a take in visible lengths; the video lasts the sum of the lengths; a project made before 0.64 listed as too old and refused |
| `z6_chain_test` | 0.63.5: line 1-6 (5 a new scene), 🗑 on 4 then on 6, selection empty: 6 launched again on the master line (no « chain broken »), its plan starts at 5, the assembly from 6 gives 5-6; 4 restored from the trash: the chain 1-6 is whole again |
| `z5_labels_test` | 0.63.3: two branches with different master plans: the header shows the first's labels, the second its own row (names, cut at clip 3); cut lines per branch on its height only; scrolled under the header, the header shows the second's labels and its own row is hidden; back up, the first's again; ≡ on a label of the second branch: its clip |
| `z8_merge_import_test` | 0.67: interactive « Merge with plan… » modal (keep/replace takes, thumbnails, double-click zoom, `continue` cascade lock, musical duration validation, subject renaming) and « Import from plan… » in the Launch Panel |
| `z9_shots_dialogues_test` | 0.68: shot & dialogue assistant, interactive draggable shot-boundary timeline, automatic H3 prompt composition, and plan export |
| `z10_multi_interval_test` | 0.69: multi-interval video editing on the zoomable filmstrip, interval split/merge, Auto scene mode, and in-place clip insertion/removal around generated takes |
| `z11_layout_test` | 0.72.1 / 0.73.3: per-column contour layout (`layoutForest`) keeping adjacent alternative takes aligned on the same row without staircase drift |
| `z12_draft_upscale_test` | 0.73: draft-to-target resolution branch upscale (pending amber draft cards, locked target resolution & upscale settings, pass-2-only ComfyUI workflow via `LoadLatent`, `▶▶` chaining, and subsequent normal high-res clips) |
| `n1_subjects_test` | 0.53.8: only the subjects a generation used are frozen (a subject no clip uses stays editable), a generation cancelled frees them |
| `h1_ui_test` | 0.52.2: the note of a subject in a clip keeps the focus and the caret while typing; thumbnails of pictures whole (contain) and shown large when hovered, above the windows |
| (0.50) | the rest: the whole suite runs on the new workflow (native nodes, MultiRef, VHS); `b1_api_test`, `v30_test` and `v37_test` check its nodes (pictures, start video, edited video) |
| `v31_test` | resources: big import piece by piece (progress window, cancel), no duplicate, deletion refused / with warning / direct |
| `v34_test` … `v40_test` | imported videos (light copies), the edited video (cut on the shots, common instruction, going on after the segment), assembling |

`fixtures/` holds the plans, pictures, song and short videos the tests use (the plans `robot_*` are those of
`examples/`).

## README screenshots (`screenshots/`)

```bash
CHROME=/path/to/chrome python tests/screenshots/make_screenshots.py
```

`render_videos.py` makes stand-in takes (the robot of `examples/` moving on the beach or in the
workshop, with Pillow and ffmpeg) into `screenshots/out/videos/`; the fake ComfyUI uses them when `MOCK_VIDEOS`
gives their folder. `make_screenshots.py` then builds a project from `examples/robot_beach.plan.json` (three
branches, the beach subject of « Workshop version » with the workshop picture, takes, an assembled video, two jobs waiting) and writes `docs/screenshots/*.png`.
