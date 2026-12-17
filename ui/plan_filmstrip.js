// ---------------------------------------------------------------------------------------------
// Encore - DaVinci-style continuous source video filmstrip & graphical interval assistant (0.67)
// Direct manipulation on the source video strip:
//   - drag empty space to create an interval (auto-splits into legal H3 clips, live clip count)
//   - drag interval body to move it (all its clips follow without losing prompts)
//   - drag left/right handles to resize an interval (smart recalculation, live clip count)
//   - merge adjacent intervals (touching or bridging a gap) & split an interval in two
//   - delete an interval directly from the strip
// ---------------------------------------------------------------------------------------------
const H3Filmstrip = (() => {
    const _t = (id, v) => (typeof H3I18n !== "undefined" ? H3I18n.t(id, v) : id);
    const FPS = H3.FPS;
    const MIN_SPLIT_SINGLE = 112; // 56 + 56 frames: two independent 17k+5 edited clips (>= 48 each)

    const TRACK_H = 104;          // tall DaVinci-style strip (22px vivid header + 82px crisp frames)
    const MAX_ZOOM = 40;

    // Persistent UI state across redraws of the Plan tab
    const UI = {
        zoom: 1,                  // 1 = fit width, up to 40x
        maxFrames: 243,           // max generated frames per clip when auto-creating/splitting
        autoScenes: false,        // false = instant regular chunks; true = ffmpeg scene_cuts
        showPlayer: false,        // collapsible synced source video preview player
        duration: null,           // cached source video duration (s)
        durationRel: null,
        stripUrl: null,           // cached filmstrip JPEG sprite URL
        stripRel: null,
        stripMeta: null,          // { start, end, step, count, cols, rows, thumb_w, thumb_h }
        stripImg: null,           // loaded HTMLImageElement for full video
        stripLoading: false,
        zoomStrip: null,          // high-res zoomed range sprite { rel, start, end, step, count, cols, rows, thumb_w, thumb_h, img }
        zoomTimer: 0,
        zoomReqId: 0,
        playhead: 0,              // current preview time (s)
        selectedInterval: -1,     // index in editIntervals for toolbar context
        lastSel: -1,              // last selected clip index (to auto-scroll filmstrip when clip selection changes)
        fromStripClick: false,    // true when selection came from clicking directly on the filmstrip
        scrollLeft: 0,
    };

    const h = (tag, attrs = {}, ...kids) => {
        const el = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs)) {
            if (v === null || v === undefined || v === false) continue;
            if (k === "class") el.className = v;
            else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
            else if (k === "value" || k === "checked" || k === "disabled" || k === "hidden" || k === "selected") el[k] = v;
            else el.setAttribute(k, v);
        }
        for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) el.append(kid);
        return el;
    };

    const fmtT = (frames) => {
        const s = Math.max(0, frames / FPS);
        const m = Math.floor(s / 60);
        const rem = s - m * 60;
        return m ? `${m}:${rem < 10 ? "0" : ""}${rem.toFixed(1)}s` : `${rem.toFixed(1)}s`;
    };
    const fmtRange = (a, b) => `${fmtT(a)} → ${fmtT(b)}`;
    const r6 = (sec) => Math.round(sec * 1e6) / 1e6;

    // Preview how many clips H3.editCuts will create for a span of `spanFrames`
    function previewCuts(spanFrames, context, maxFrames) {
        if (spanFrames < H3.EDIT_MIN_FRAMES) return [];
        const made = H3.editCuts(spanFrames, [], context, maxFrames);
        if (made.length) return made;
        // Fallback for spans between 48 and 55 frames (1 clip of 56 if room, else none)
        return [];
    }

    const DEFAULT_EDIT_DESC = "[Shot 1] Everything the edit does not change stays as in <Video 1>.";
    const DEFAULT_EDIT_SOUND = "The sound of <Video 1>, unchanged.";

    // Check if a clip has user-authored prompt text (to confirm before destructive shrinking/deleting)
    function clipHasContent(clip) {
        if (!clip) return false;
        const rawDesc = String(clip.description || "").trim();
        const desc = (rawDesc === DEFAULT_EDIT_DESC ? "" : rawDesc).replace(/\[Shot\s+\d+\]\s*/g, "").trim();
        const rawSound = String(clip.soundscape || "").trim();
        const sound = rawSound === DEFAULT_EDIT_SOUND ? "" : rawSound;
        return !!(desc || (clip.summary || "").trim() || sound
            || (clip.music || "").trim() || (clip.prompt_override || "").trim()
            || (clip.dialogue && clip.dialogue.length));
    }

    // Compute legal clips needed to extend/replace a tail of `deltaFrames` starting after `prevEdited`
    function tailClipsFor(extraFrames, context, maxFrames, startAsContinue) {
        if (extraFrames < 17) return [];
        if (startAsContinue) {
            // Try pure continuation chunks first (each multiple of 17, total generated = chunk + context in [48..maxFrames])
            const maxVis = Math.max(17, Math.floor((maxFrames - context) / 17) * 17);
            const minVis = Math.max(17, Math.ceil((H3.EDIT_MIN_FRAMES - context) / 17) * 17);
            const out = [];
            let rem = extraFrames;
            while (rem >= minVis) {
                let take = Math.min(maxVis, Math.floor(rem / 17) * 17);
                if (take < minVis) break;
                // Balance the last two chunks if remaining would be slightly below minVis
                if (rem - take > 0 && rem - take < minVis && take > minVis) {
                    const half = Math.floor((rem / 2) / 17) * 17;
                    if (half >= minVis && half <= maxVis) take = half;
                }
                out.push({ frames: take, continue: true });
                rem -= take;
            }
            if (out.length) return out;
        }
        return H3.editCuts(extraFrames, [], context, maxFrames);
    }

    // Pure planner for right-edge resize of an interval: returns { clipsDelta, finalCount, ops, newEndFrame }
    // Preserves existing clips & prompts as much as possible.
    function planRightResize(plan, iv, targetEndFrame, maxFrames, isLocked) {
        const ctx = H3.contextOf(plan);
        const origClips = iv.clips.map((idx) => ({ idx, clip: plan.clips[idx - 1], sl: iv.slices[iv.clips.indexOf(idx)] }));
        const minLockedEnd = origClips.reduce((acc, item) => (isLocked(item.idx - 1) ? Math.max(acc, item.sl.vis_end) : acc), iv.start_frame);
        const minEnd = Math.max(iv.start_frame + 56, minLockedEnd);
        const clamped = Math.max(minEnd, targetEndFrame);
        const delta = clamped - iv.end_frame;

        // Case 1: tiny or no change -> keep existing
        if (Math.abs(delta) < 9) {
            return { finalCount: origClips.length, deltaCount: 0, newEnd: iv.end_frame, mode: "noop", cuts: origClips.map((o) => o.sl.vis_end) };
        }

        // Case 2: Growing (delta > 0)
        if (delta > 0) {
            const last = origClips[origClips.length - 1];
            const lastLocked = isLocked(last.idx - 1);
            const lastCont = !!last.clip.continue && last.idx > 1;
            const lastCtx = lastCont ? ctx : 0;
            const maxLastVis = lastCont
                ? Math.floor((Math.min(maxFrames, H3.EDIT_MAX_FRAMES) - lastCtx) / 17) * 17
                : H3.largestRun(Math.min(maxFrames, H3.EDIT_MAX_FRAMES));
            const curVis = last.sl.shown;
            const canExtendLast = !lastLocked && curVis < maxLastVis;

            // Subcase 2a: fits cleanly by extending the last clip alone
            if (canExtendLast) {
                const wantVis = H3.snapVisible(curVis + delta, lastCont);
                if (wantVis <= maxLastVis && wantVis + lastCtx <= H3.EDIT_MAX_FRAMES && wantVis + lastCtx >= H3.EDIT_MIN_FRAMES) {
                    const newEnd = last.sl.vis_start + wantVis;
                    const cuts = origClips.slice(0, -1).map((o) => o.sl.vis_end).concat([newEnd]);
                    return { finalCount: origClips.length, deltaCount: 0, newEnd, mode: "extend-last", lastVis: wantVis, cuts };
                }
            }

            // Subcase 2b: extend last clip to a comfortable size (if unlocked & small) + append new clip(s)
            let baseVis = curVis;
            let baseEnd = iv.end_frame;
            let extra = delta;
            if (canExtendLast && curVis < Math.min(maxLastVis, 141)) {
                // Only stretch last clip if it wouldn't create an awkward tiny stub
                const stretched = maxLastVis;
                const rem = clamped - (last.sl.vis_start + stretched);
                const minNext = Math.max(17, Math.ceil((H3.EDIT_MIN_FRAMES - ctx) / 17) * 17);
                if (rem >= minNext) {
                    baseVis = stretched;
                    baseEnd = last.sl.vis_start + stretched;
                    extra = clamped - baseEnd;
                }
            }
            const appended = tailClipsFor(extra, ctx, maxFrames, true);
            if (!appended.length && canExtendLast) {
                const wantVis = Math.min(maxLastVis, H3.snapVisible(curVis + delta, lastCont));
                const newEnd = last.sl.vis_start + wantVis;
                const cuts = origClips.slice(0, -1).map((o) => o.sl.vis_end).concat([newEnd]);
                return { finalCount: origClips.length, deltaCount: 0, newEnd, mode: "extend-last", lastVis: wantVis, cuts };
            }
            const cuts = origClips.slice(0, -1).map((o) => o.sl.vis_end).concat([baseEnd]);
            let pos = baseEnd;
            for (const a of appended) { pos += a.frames; cuts.push(pos); }
            return {
                finalCount: origClips.length + appended.length,
                deltaCount: appended.length,
                newEnd: pos,
                mode: "append",
                lastVis: baseVis,
                appended,
                cuts,
            };
        }

        // Case 3: Shrinking (delta < 0)
        // Keep all clips that end <= clamped (or are locked), then trim the clip straddling `clamped`
        let keepCount = 0;
        let trimmedVis = null;
        for (let k = 0; k < origClips.length; k++) {
            const item = origClips[k];
            if (isLocked(item.idx - 1) || item.sl.vis_end <= clamped) {
                keepCount = k + 1;
                continue;
            }
            // This unlocked clip extends past `clamped`: can we shrink it so it ends near `clamped`?
            const cont = !!item.clip.continue && item.idx > 1;
            const cCtx = cont ? ctx : 0;
            const minVis = cont ? Math.max(17, Math.ceil((H3.EDIT_MIN_FRAMES - cCtx) / 17) * 17) : 56;
            const room = clamped - item.sl.vis_start;
            if (room >= minVis || keepCount === 0) {
                let want = H3.snapVisible(Math.max(minVis, room), cont);
                while (want > room && want - 17 >= minVis) want -= 17;
                if (want + cCtx >= H3.EDIT_MIN_FRAMES && want + cCtx <= H3.EDIT_MAX_FRAMES) {
                    keepCount = k + 1;
                    trimmedVis = want;
                }
            }
            break;
        }
        keepCount = Math.max(1, keepCount);
        const kept = origClips.slice(0, keepCount);
        const removed = origClips.slice(keepCount);
        const cuts = kept.map((o, i) => (i === kept.length - 1 && trimmedVis !== null ? o.sl.vis_start + trimmedVis : o.sl.vis_end));
        const newEnd = cuts[cuts.length - 1];
        return {
            finalCount: kept.length,
            deltaCount: -removed.length,
            newEnd,
            mode: "shrink",
            keepCount,
            trimmedVis,
            removedIndices: removed.map((r) => r.idx),
            cuts,
        };
    }

    // Pure planner for left-edge resize of an unlocked interval (keeps iv.end_frame fixed)
    function planLeftResize(plan, iv, targetStartFrame, maxFrames) {
        const ctx = H3.contextOf(plan);
        const origClips = iv.clips.map((idx) => ({ idx, clip: plan.clips[idx - 1], sl: iv.slices[iv.clips.indexOf(idx)] }));
        const maxStart = iv.end_frame - 56;
        const clamped = Math.max(0, Math.min(maxStart, targetStartFrame));
        const delta = iv.start_frame - clamped; // >0 means growing left, <0 means shrinking left

        if (Math.abs(delta) < 9) {
            return { finalCount: origClips.length, deltaCount: 0, newStart: iv.start_frame, mode: "noop", cuts: origClips.map((o) => o.sl.vis_end) };
        }

        const first = origClips[0];
        const firstCont = !!first.clip.continue && first.idx > 1;
        const firstCtx = firstCont ? ctx : 0;
        const maxFirstVis = firstCont
            ? Math.floor((Math.min(maxFrames, H3.EDIT_MAX_FRAMES) - firstCtx) / 17) * 17
            : H3.largestRun(Math.min(maxFrames, H3.EDIT_MAX_FRAMES));
        const minFirstVis = firstCont ? Math.max(17, Math.ceil((H3.EDIT_MIN_FRAMES - firstCtx) / 17) * 17) : 56;

        // Growing left (delta > 0)
        if (delta > 0) {
            const wantVis = H3.snapVisible(first.sl.shown + delta, firstCont);
            if (wantVis <= maxFirstVis && wantVis + firstCtx <= H3.EDIT_MAX_FRAMES) {
                const newStart = first.sl.vis_end - wantVis;
                if (newStart >= 0) {
                    return { finalCount: origClips.length, deltaCount: 0, newStart, mode: "extend-first", firstVis: wantVis, cuts: origClips.map((o) => o.sl.vis_end) };
                }
            }
            // Prepend new clip(s) before first
            const prepended = H3.editCuts(delta, [], ctx, maxFrames);
            if (!prepended.length) {
                const capVis = Math.min(maxFirstVis, H3.snapVisible(first.sl.shown + delta, firstCont));
                const newStart = Math.max(0, first.sl.vis_end - capVis);
                return { finalCount: origClips.length, deltaCount: 0, newStart, mode: "extend-first", firstVis: first.sl.vis_end - newStart, cuts: origClips.map((o) => o.sl.vis_end) };
            }
            const covered = prepended.reduce((a, c) => a + c.frames, 0);
            const newStart = first.sl.vis_start - covered;
            const cuts = [];
            let pos = newStart;
            for (const p of prepended) { pos += p.frames; cuts.push(pos); }
            for (const o of origClips) cuts.push(o.sl.vis_end);
            return { finalCount: origClips.length + prepended.length, deltaCount: prepended.length, newStart, mode: "prepend", prepended, cuts };
        }

        // Shrinking left (delta < 0 -> clamped > iv.start_frame)
        let dropCount = 0;
        let trimmedVis = null;
        let newStart = iv.start_frame;
        for (let k = 0; k < origClips.length; k++) {
            const item = origClips[k];
            if (item.sl.vis_end <= clamped && k < origClips.length - 1) {
                dropCount = k + 1;
                continue;
            }
            // Trim this clip's start forward towards `clamped` (becomes first clip of interval -> cut: 17k+5)
            const room = item.sl.vis_end - clamped;
            if (room >= 56 || k === origClips.length - 1) {
                let want = H3.snapVisible(Math.max(56, room), false);
                while (want > item.sl.shown && want - 17 >= 56) want -= 17;
                want = Math.max(56, Math.min(H3.EDIT_MAX_FRAMES, want));
                trimmedVis = want;
                newStart = item.sl.vis_end - want;
            } else {
                dropCount = k + 1;
                const nextItem = origClips[k + 1];
                newStart = nextItem.sl.vis_start;
                trimmedVis = H3.snapVisible(nextItem.sl.shown, false);
                newStart = nextItem.sl.vis_end - trimmedVis;
            }
            break;
        }
        const kept = origClips.slice(dropCount);
        const removed = origClips.slice(0, dropCount);
        return {
            finalCount: kept.length,
            deltaCount: -removed.length,
            newStart,
            mode: "shrink-left",
            dropCount,
            trimmedVis,
            removedIndices: removed.map((r) => r.idx),
            cuts: kept.map((o) => o.sl.vis_end),
        };
    }

    // Ensure the first clip of `interval` explicitly stores `edit_start` so earlier edits don't shift it
    function anchorInterval(plan, iv) {
        if (!iv) return;
        const first = plan.clips[iv.clips[0] - 1];
        if (first && first.edit_start === undefined) {
            first.edit_start = r6(iv.start_frame / FPS);
        }
    }

    // Ensure clip `c` isn't accidentally cut off by legacy plan.edit_video.end
    function ensureNotLegacyCut(plan, clip) {
        if (clip && clip.edit_start === undefined && plan.edit_video && plan.edit_video.end !== undefined && plan.edit_video.end !== null) {
            clip.edit = true;
        }
    }

    // Build one or more edited clips with guaranteed unique names across both existing plan clips and the new batch
    function makeEditClip(plan, spec, indexHint, usedNames) {
        const names = usedNames || new Set((plan.clips || []).map((c) => c.name));
        let k = Math.max(1, indexHint || (plan.clips || []).length + 1);
        let name;
        do { name = `edit_${String(k++).padStart(2, "0")}`; } while (names.has(name));
        names.add(name);
        return {
            name,
            frames: spec.frames,
            continue: !!spec.continue,
            summary: "",
            description: DEFAULT_EDIT_DESC,
            soundscape: DEFAULT_EDIT_SOUND,
        };
    }

    function makeEditClips(plan, specs, startHint) {
        const used = new Set((plan.clips || []).map((c) => c.name));
        return specs.map((spec, k) => makeEditClip(plan, spec, (startHint || 1) + k, used));
    }

    // Clean undefined keys
    function cleanClip(c) { return c; }

    // Fetch video duration + crisp 2D filmstrip sprite asynchronously (cached by rel)
    function ensureMedia(media, onReady) {
        const rel = media && media.startVideoFile ? media.startVideoFile() : null;
        if (!rel) return;
        if (UI.durationRel !== rel) {
            UI.durationRel = rel;
            UI.duration = null;
            if (media.videoDuration) {
                media.videoDuration(rel).then((d) => {
                    if (UI.durationRel === rel && d > 0) { UI.duration = d; onReady(); }
                }).catch(() => {});
            }
        }
        if (UI.stripRel !== rel && !UI.stripLoading && media.filmstrip) {
            UI.stripRel = rel;
            UI.stripUrl = null;
            UI.stripMeta = null;
            UI.stripImg = null;
            UI.zoomStrip = null;
            UI.stripLoading = true;
            media.filmstrip(rel, 80).then((res) => {
                UI.stripLoading = false;
                if (UI.stripRel === rel && res && res.url) {
                    UI.stripUrl = res.url;
                    const dur = res.duration || UI.duration || 1;
                    const cnt = res.count || 80;
                    UI.stripMeta = {
                        start: res.start ?? 0,
                        end: res.end ?? dur,
                        step: res.step || (dur / cnt),
                        count: cnt,
                        cols: res.cols || 10,
                        rows: res.rows || Math.ceil(cnt / 10),
                        thumb_w: res.thumb_w || 198,
                        thumb_h: res.thumb_h || 112,
                    };
                    if (res.duration > 0) UI.duration = res.duration;
                    const img = new Image();
                    img.onload = () => { if (UI.stripRel === rel) { UI.stripImg = img; onReady(); } };
                    img.src = res.url;
                }
            }).catch(() => { UI.stripLoading = false; });
        }
    }

    // -----------------------------------------------------------------------------------------
    // Main renderer: DaVinci-style continuous filmstrip panel above/under the clip timeline
    // ctx: { plan, sel, locked, isLocked, sceneColors, media, select, changed, toast, redraw, setContinue }
    // -----------------------------------------------------------------------------------------
    function render(container, ctx) {
        const p = ctx.plan;
        if (!p || !p.edit_video || !H3.framesLegal(p)) return;
        const ev = H3.editVideo(p);
        if (!ev) return;

        ensureMedia(ctx.media, () => { if (container.isConnected) ctx.redraw(); });

        const slices = H3.editSlices(p);
        const intervals = H3.editIntervals(p);
        const maxEditedFrame = intervals.reduce((m, iv) => Math.max(m, iv.end_frame), ev.end_frame || 0);
        // Never inflate durSec above the real video duration (fixing short-video coordinate shift!)
        const durSec = UI.duration > 0 ? UI.duration : Math.max(maxEditedFrame / FPS, (ev.end_frame || 0) / FPS, 10);
        const totalFrames = Math.max(1, Math.round(durSec * FPS));
        const rel = ctx.media && ctx.media.startVideoFile ? ctx.media.startVideoFile() : null;
        const videoUrl = ctx.media && ctx.media.video ? ctx.media.video() : null;

        // Determine scene colors per clip index (matching plan_ui.js)
        const rows = H3.timeline(p);
        const clipColors = {};
        let sc = -1;
        rows.forEach((r) => { if (!r.continue) sc++; clipColors[r.index] = ctx.sceneColors[sc % ctx.sceneColors.length]; });

        // Find which interval contains the currently selected clip
        const selClipNum = ctx.sel >= 0 ? ctx.sel + 1 : -1;
        let selIvIdx = intervals.findIndex((iv) => iv.clips.includes(selClipNum));
        if (selIvIdx >= 0) UI.selectedInterval = selIvIdx;

        // --- Synced preview video (collapsible) ---
        let previewVideo = null;
        let previewWrap = null;
        const seekPreview = (sec) => {
            UI.playhead = Math.max(0, Math.min(durSec, sec));
            if (previewVideo && Number.isFinite(previewVideo.duration)) {
                try { previewVideo.currentTime = Math.min(previewVideo.duration - 0.02, UI.playhead); } catch (_) { /* ignore */ }
            }
        };

        // --- Toolbar ---
        const maxSel = h("select", {
            class: "fs-max",
            title: _t("plan.fs_max_clip_title"),
            onchange: (e) => { UI.maxFrames = +e.target.value; },
        }, [141, 175, 209, 243, 277, 311, 345].map((f) =>
            h("option", { value: f, selected: f === UI.maxFrames || null }, `${(f / FPS).toFixed(1)}s`)));

        const modeToggle = h("label", { class: "fs-opt", title: _t("plan.fs_auto_scenes_title") },
            h("input", {
                type: "checkbox",
                checked: UI.autoScenes,
                disabled: !(ctx.media && ctx.media.sceneCuts && rel) || null,
                onchange: (e) => { UI.autoScenes = e.target.checked; },
            }),
            _t("plan.fs_auto_scenes"));

        // --- Strip geometry (needed by zoom buttons before rendering) ---
        const baseWidth = Math.max((container.clientWidth || 720) - 28, 360);
        const stripWidth = Math.round(baseWidth * UI.zoom);
        const fx = (frame) => (frame / totalFrames) * stripWidth;
        const xToFrame = (px) => Math.max(0, Math.min(totalFrames, Math.round((px / stripWidth) * totalFrames)));

        const applyZoom = (nextZoom, focusRatio = null, anchorViewportX = 0) => {
            const clamped = Math.max(1, Math.min(MAX_ZOOM, +nextZoom.toFixed(3)));
            const newW = Math.round(baseWidth * clamped);
            UI.zoom = clamped;
            if (focusRatio !== null) {
                UI.scrollLeft = Math.max(0, Math.min(Math.max(0, newW - baseWidth), Math.round(focusRatio * newW - anchorViewportX)));
            } else {
                UI.scrollLeft = Math.max(0, Math.min(Math.max(0, newW - baseWidth), UI.scrollLeft));
            }
            ctx.redraw();
        };

        const zoomToIntervals = () => {
            if (!intervals.length) { applyZoom(1, 0, 0); return; }
            const minF = intervals[0].start_frame;
            const maxF = intervals[intervals.length - 1].end_frame;
            const spanF = Math.max(24, maxF - minF);
            const padF = Math.max(24, Math.round(spanF * 0.12));
            const viewA = Math.max(0, minF - padF);
            const viewB = Math.min(totalFrames, maxF + padF);
            const targetZoom = Math.max(1, Math.min(MAX_ZOOM, totalFrames / Math.max(24, viewB - viewA)));
            const newW = Math.round(baseWidth * targetZoom);
            UI.zoom = +targetZoom.toFixed(3);
            UI.scrollLeft = Math.max(0, Math.round((viewA / totalFrames) * newW));
            ctx.redraw();
        };

        const zoomOut = h("button", { class: "small", title: _t("plan.fs_zoom_out"), onclick: () => applyZoom(UI.zoom / 1.5, (UI.scrollLeft + baseWidth * 0.5) / stripWidth, baseWidth * 0.5) }, "−");
        const zoomFit = h("button", { class: "small", title: _t("plan.fs_zoom_fit"), onclick: () => { UI.zoom = 1; UI.scrollLeft = 0; ctx.redraw(); } }, UI.zoom === 1 ? "100%" : `${Math.round(UI.zoom * 100)}%`);
        const zoomIn = h("button", { class: "small", title: _t("plan.fs_zoom_in"), onclick: () => applyZoom(UI.zoom * 1.5, (UI.scrollLeft + baseWidth * 0.5) / stripWidth, baseWidth * 0.5) }, "+");
        const zoomIvs = h("button", {
            class: "small",
            "data-fs-fit-iv": "1",
            disabled: !intervals.length || null,
            title: _t("plan.fs_zoom_intervals_title"),
            onclick: zoomToIntervals,
        }, _t("plan.fs_zoom_intervals"));

        const playerBtn = videoUrl ? h("button", {
            class: `small${UI.showPlayer ? " on" : ""}`,
            onclick: () => { UI.showPlayer = !UI.showPlayer; ctx.redraw(); },
        }, UI.showPlayer ? _t("plan.fs_hide_preview") : _t("plan.fs_show_preview")) : null;

        const autoBtn = h("button", {
            class: "small fs-auto-btn",
            "data-fs-auto": "1",
            title: _t("plan.fs_auto_btn_title"),
            onclick: () => openAutoModal(ctx, durSec, totalFrames, rel, slices),
        }, "✨ " + _t("plan.fs_auto_btn"));

        const statusEl = h("span", { class: "hint fs-status" });
        const head = h("div", { class: "fs-head" },
            h("span", { class: "fs-title" }, "🎞 ", _t("plan.fs_title"), " ", h("b", {}, ev.ref), " ",
                h("span", { class: "hint" }, `(${intervals.length} ${intervals.length > 1 ? _t("plan.fs_intervals_pl") : _t("plan.fs_interval_sg")} · ${slices.filter(Boolean).length} clips · ${fmtT(totalFrames)})`)),
            h("span", { class: "grow" }),
            autoBtn,
            h("span", { class: "fs-ctrl" }, _t("plan.fs_max_clip"), maxSel),
            modeToggle,
            playerBtn,
            h("span", { class: "fs-zoom" }, zoomOut, zoomFit, zoomIn, zoomIvs),
            statusEl);

        // --- Ruler ---
        const ruler = h("div", { class: "fs-ruler", style: `width:${stripWidth}px` });
        const pps = stripWidth / durSec;
        const step = pps > 120 ? 0.5 : pps > 60 ? 1 : pps > 25 ? 2 : pps > 10 ? 5 : pps > 4 ? 10 : pps > 1.5 ? 30 : 60;
        for (let t = 0; t <= durSec + 0.001; t += step) {
            const label = t >= 60
                ? `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`
                : (step < 1 ? `${t.toFixed(1)}s` : `${Math.round(t)}s`);
            ruler.append(h("div", { class: "fs-tick", style: `left:${(t / durSec) * stripWidth}px` }, label));
        }

        // --- Filmstrip track with crisp true-aspect-ratio <canvas> ---
        const track = h("div", { class: `fs-track${UI.stripImg ? " has-strip" : ""}`, style: `width:${stripWidth}px;height:${TRACK_H}px` });
        const canvas = h("canvas", { class: "fs-canvas" });
        const hoverLine = h("div", { class: "fs-cursor", hidden: true });
        const liveTip = h("div", { class: "fs-tip", hidden: true });
        const rubber = h("div", { class: "fs-rubber", hidden: true });
        track.append(canvas, hoverLine, rubber, liveTip);

        const paintCanvas = (scrollX, viewW) => {
            const vpW = Math.max(100, Math.min(stripWidth, Math.ceil(viewW || baseWidth)));
            const sx = Math.max(0, Math.min(Math.max(0, stripWidth - vpW), Math.floor(scrollX || 0)));
            const dpr = Math.min(window.devicePixelRatio || 1, 2);
            canvas.style.left = `${sx}px`;
            canvas.style.width = `${vpW}px`;
            canvas.style.height = `${TRACK_H}px`;
            if (canvas.width !== Math.round(vpW * dpr) || canvas.height !== Math.round(TRACK_H * dpr)) {
                canvas.width = Math.round(vpW * dpr);
                canvas.height = Math.round(TRACK_H * dpr);
            }
            const g = canvas.getContext("2d");
            if (!g) return;
            g.save();
            g.scale(dpr, dpr);
            g.clearRect(0, 0, vpW, TRACK_H);

            if (UI.stripImg && UI.stripMeta && UI.stripImg.naturalWidth > 0) {
                const baseM = UI.stripMeta;
                const zoomS = UI.zoomStrip && UI.zoomStrip.rel === rel && UI.zoomStrip.img && UI.zoomStrip.img.naturalWidth > 0 ? UI.zoomStrip : null;
                const tw0 = baseM.thumb_w || (UI.stripImg.naturalWidth / baseM.cols);
                const th0 = baseM.thumb_h || (UI.stripImg.naturalHeight / baseM.rows);
                const aspect = tw0 / Math.max(1, th0);
                const tileW = Math.max(32, Math.round(TRACK_H * aspect));
                const s0 = Math.floor(sx / tileW);
                const s1 = Math.ceil((sx + vpW) / tileW);
                g.imageSmoothingEnabled = true;
                g.imageSmoothingQuality = "high";
                for (let s = s0; s <= s1; s++) {
                    const wx = s * tileW;
                    const dx = wx - sx;
                    // Sample at the exact LEFT edge of each tile (DaVinci/NLE alignment — eliminates half-tile shift!)
                    const t = Math.max(0, Math.min(durSec, (wx / stripWidth) * durSec));
                    const useZoom = zoomS && t >= zoomS.start - 0.02 && t <= zoomS.end + 0.02;
                    const srcImg = useZoom ? zoomS.img : UI.stripImg;
                    const m = useZoom ? zoomS : baseM;
                    const tw = m.thumb_w || (srcImg.naturalWidth / m.cols);
                    const th = m.thumb_h || (srcImg.naturalHeight / m.rows);
                    const step = m.step || ((m.end - m.start) / Math.max(1, m.count));
                    const k = Math.max(0, Math.min(m.count - 1, Math.round((t - m.start) / Math.max(1e-6, step))));
                    const col = k % m.cols;
                    const row = Math.floor(k / m.cols);
                    g.drawImage(srcImg, col * tw, row * th, tw, th, dx, 0, tileW, TRACK_H);
                    g.fillStyle = "rgba(0,0,0,0.28)";
                    g.fillRect(dx, 0, 1, TRACK_H);
                }
            }

            // Dim ONLY the unedited spans so edited intervals pop at 100% full video brightness & contrast!
            g.fillStyle = "rgba(6, 8, 12, 0.56)";
            let cur = 0;
            for (const iv of intervals) {
                const a = fx(cur), b = fx(iv.start_frame);
                if (b > a) {
                    const da = Math.max(0, a - sx), db = Math.min(vpW, b - sx);
                    if (db > da) g.fillRect(da, 0, db - da, TRACK_H);
                }
                cur = iv.end_frame;
            }
            if (cur < totalFrames) {
                const a = fx(cur), b = stripWidth;
                const da = Math.max(0, a - sx), db = Math.min(vpW, b - sx);
                if (db > da) g.fillRect(da, 0, db - da, TRACK_H);
            }
            g.restore();
        };

        // Schedule high-precision local zoomed sprite when zoomed in (>= 1.8x) so zoomed frames stay frame-accurate
        const scheduleZoomSprite = (scrollX, viewW) => {
            if (!rel || !ctx.media || !ctx.media.filmstrip || UI.zoom < 1.8 || durSec <= 2) return;
            const vpW = Math.max(100, Math.min(stripWidth, viewW || baseWidth));
            const viewA = Math.max(0, (scrollX / stripWidth) * durSec);
            const viewB = Math.min(durSec, ((scrollX + vpW) / stripWidth) * durSec);
            const viewSpan = Math.max(0.5, viewB - viewA);
            const z = UI.zoomStrip;
            if (z && z.rel === rel && z.start <= viewA + 0.05 && z.end >= viewB - 0.05 && z.step <= viewSpan / 22) return;
            clearTimeout(UI.zoomTimer);
            const reqId = ++UI.zoomReqId;
            UI.zoomTimer = setTimeout(() => {
                const pad = viewSpan * 0.25;
                const reqA = Math.max(0, Math.floor((viewA - pad) * 2) / 2);
                const reqB = Math.min(durSec, Math.ceil((viewB + pad) * 2) / 2);
                if (reqB - reqA < 0.5) return;
                ctx.media.filmstrip(rel, 60, reqA, reqB).then((res) => {
                    if (reqId !== UI.zoomReqId || !res || !res.url) return;
                    const img = new Image();
                    img.onload = () => {
                        if (reqId !== UI.zoomReqId) return;
                        const cnt = res.count || 60;
                        UI.zoomStrip = {
                            rel, img,
                            start: res.start ?? reqA,
                            end: res.end ?? reqB,
                            step: res.step || ((reqB - reqA) / cnt),
                            count: cnt, cols: res.cols || 10, rows: res.rows || Math.ceil(cnt / 10),
                            thumb_w: res.thumb_w || 198, thumb_h: res.thumb_h || 112,
                        };
                        if (canvas.isConnected) paintCanvas(wrap.scrollLeft, wrap.clientWidth || baseWidth);
                    };
                    img.src = res.url;
                }).catch(() => {});
            }, 220);
        };

        const showTip = (px, htmlText) => {
            liveTip.hidden = false;
            liveTip.textContent = htmlText;
            const left = Math.max(4, Math.min(stripWidth - 220, px));
            liveTip.style.left = `${left}px`;
        };
        const hideTip = () => { liveTip.hidden = true; };

        // --- Helper: find chronological insertion index for a new interval at [startF, endF] ---
        function findInsertIndex(startF) {
            // Place right after the last edited clip ending <= startF
            let afterIdx = 0;
            for (const iv of intervals) {
                if (iv.end_frame <= startF) afterIdx = iv.clips[iv.clips.length - 1];
            }
            return afterIdx;
        }

        // --- Helper: find next interval after a given frame ---
        function findNextInterval(frame) {
            return intervals.find((iv) => iv.start_frame >= frame) || null;
        }
        function findPrevInterval(frame) {
            let found = null;
            for (const iv of intervals) if (iv.end_frame <= frame) found = iv;
            return found;
        }

        // --- Action: Split an interval into two ---
        async function splitInterval(iv, atClipLocalIdx = null) {
            const ivLocked = iv.clips.some((idx) => ctx.isLocked(idx - 1));
            if (ivLocked) { ctx.toast(_t("plan.fs_locked_cannot")); return; }

            // Multi-clip interval: split at boundary `atClipLocalIdx` (default middle)
            if (iv.clips.length >= 2) {
                const splitAt = atClipLocalIdx !== null ? atClipLocalIdx : Math.ceil(iv.clips.length / 2);
                const secondClipIdx = iv.clips[splitAt];
                const secondSlice = iv.slices[splitAt];
                const secondClip = p.clips[secondClipIdx - 1];
                secondClip.edit_start = r6(secondSlice.vis_start / FPS);
                if (secondClip.continue) ctx.setContinue(secondClip, false, secondClipIdx);
                ctx.select(secondClipIdx - 1);
                ctx.changed(true);
                ctx.toast(_t("plan.fs_split_done"));
                return;
            }

            // Single-clip interval: split into two legal 17k+5 clips (>= 56 frames each)
            const idx = iv.clips[0];
            const sl = iv.slices[0];
            const clip = p.clips[idx - 1];
            if (sl.shown < MIN_SPLIT_SINGLE) {
                ctx.toast(_t("plan.fs_split_too_short"));
                return;
            }
            const targetMid = (UI.playhead * FPS > sl.vis_start + 56 && UI.playhead * FPS < sl.vis_end - 56)
                ? Math.round(UI.playhead * FPS - sl.vis_start)
                : Math.floor(sl.shown / 2);
            let f1 = H3.snapVisible(targetMid, false);
            f1 = Math.max(56, Math.min(sl.shown - 56, f1));
            let f2 = H3.largestRun(sl.shown - f1);
            if (f2 < 56) { f2 = 56; f1 = H3.largestRun(sl.shown - f2); }
            if (f1 < 56 || f2 < 56) { ctx.toast(_t("plan.fs_split_too_short")); return; }

            // Anchor any following interval before modifying
            const nextIv = intervals[intervals.indexOf(iv) + 1];
            anchorInterval(p, nextIv);

            clip.frames = f1;
            if (clip.continue) ctx.setContinue(clip, false, idx);
            ensureNotLegacyCut(p, clip);
            const second = cleanClip(makeEditClip(p, { frames: f2, continue: false }, idx + 1));
            second.edit_start = r6((sl.vis_start + f1) / FPS);
            if (idx < ctx.locked && ctx.media && ctx.media.insertBranchClips) {
                ctx.changed(true);
                try {
                    await ctx.media.insertBranchClips(idx, [second]);
                    ctx.select(idx);
                    ctx.toast(_t("plan.fs_split_done"));
                } catch (err) { H3Dialog.alert(err.message || String(err)); }
                return;
            }
            p.clips.splice(idx, 0, second);
            ctx.select(idx);
            ctx.changed(true);
            ctx.toast(_t("plan.fs_split_done"));
        }

        // --- Action: Merge interval `ivA` with following consecutive interval `ivB` ---
        function canMerge(ivA, ivB) {
            if (!ivA || !ivB) return false;
            const lastA = ivA.clips[ivA.clips.length - 1];
            const firstB = ivB.clips[0];
            if (firstB !== lastA + 1) return false; // an unedited clip sits between them
            if (ctx.isLocked(firstB - 1)) return false;
            return true;
        }
        async function mergeIntervals(ivA, ivB) {
            if (!canMerge(ivA, ivB)) return;
            const gap = ivB.start_frame - ivA.end_frame;
            const firstBIdx = ivB.clips[0];
            const firstB = p.clips[firstBIdx - 1];
            const lastAIdx = ivA.clips[ivA.clips.length - 1];
            const lastA = p.clips[lastAIdx - 1];
            const nextAfterB = intervals[intervals.indexOf(ivB) + 1];
            anchorInterval(p, nextAfterB);

            if (gap <= 0) {
                // Already touching: simply drop the explicit edit_start seam on B's first clip
                delete firstB.edit_start;
                ensureNotLegacyCut(p, firstB);
                ctx.select(lastAIdx - 1);
                ctx.changed(true);
                ctx.toast(_t("plan.fs_merged"));
                return;
            }

            // Bridge the gap between A and B without losing any prompt in A or B
            const cCtx = H3.contextOf(p);
            const lastALocked = ctx.isLocked(lastAIdx - 1);
            const lastACont = !!lastA.continue && lastAIdx > 1;
            const lastACtx = lastACont ? cCtx : 0;
            const maxLastVis = lastACont
                ? Math.floor((Math.min(UI.maxFrames, H3.EDIT_MAX_FRAMES) - lastACtx) / 17) * 17
                : H3.largestRun(Math.min(UI.maxFrames, H3.EDIT_MAX_FRAMES));
            const curVisA = ivA.slices[ivA.slices.length - 1].shown;

            // Try extending A's last clip if gap fits inside one clip
            if (!lastALocked && curVisA + gap <= maxLastVis) {
                const want = H3.snapVisible(curVisA + gap, lastACont);
                if (want + lastACtx <= H3.EDIT_MAX_FRAMES) {
                    lastA.frames = want;
                    ensureNotLegacyCut(p, lastA);
                    delete firstB.edit_start;
                    ensureNotLegacyCut(p, firstB);
                    ctx.select(lastAIdx - 1);
                    ctx.changed(true);
                    ctx.toast(_t("plan.fs_merged"));
                    return;
                }
            }

            // Otherwise insert bridge clip(s) covering `gap`
            let bridge = tailClipsFor(gap, cCtx, UI.maxFrames, true);
            if (!bridge.length) bridge = [{ frames: 56, continue: false }];
            const made = makeEditClips(p, bridge, lastAIdx + 1);
            if (lastAIdx < ctx.locked && ctx.media && ctx.media.insertBranchClips) {
                try {
                    await ctx.media.insertBranchClips(lastAIdx, made);
                    const movedB = window.H3Editor && H3Editor.state.plan.clips[lastAIdx + made.length];
                    if (movedB) { delete movedB.edit_start; ensureNotLegacyCut(H3Editor.state.plan, movedB); ctx.changed(true); }
                    ctx.select(lastAIdx);
                    ctx.toast(_t("plan.fs_merged"));
                } catch (err) { H3Dialog.alert(err.message || String(err)); }
                return;
            }
            p.clips.splice(lastAIdx, 0, ...made);
            delete firstB.edit_start;
            ensureNotLegacyCut(p, firstB);
            ctx.select(lastAIdx);
            ctx.changed(true);
            ctx.toast(_t("plan.fs_merged"));
        }

        // --- Action: Delete an interval ---
        async function deleteInterval(iv) {
            if (iv.clips.some((idx) => ctx.isLocked(idx - 1))) { ctx.toast(_t("plan.fs_locked_cannot")); return; }
            const hasText = iv.clips.some((idx) => clipHasContent(p.clips[idx - 1]));
            if (hasText && !(await H3Dialog.confirm(_t("plan.fs_delete_confirm", { count: iv.clips.length })))) return;

            const nextIv = intervals[intervals.indexOf(iv) + 1];
            anchorInterval(p, nextIv);

            const startIdx = iv.clips[0] - 1;
            const count = iv.clips.length;
            if (startIdx < ctx.locked && ctx.media && ctx.media.removeBranchClips) {
                try {
                    const res = await ctx.media.removeBranchClips(startIdx, count);
                    ctx.select(Math.min(startIdx, (window.H3Editor ? H3Editor.state.plan.clips.length : 1) - 1));
                    ctx.toast(res.shifted > 0
                        ? _t("plan.fs_removed_shifted", { count: res.removed, shifted: res.shifted })
                        : _t("plan.fs_deleted"));
                } catch (err) { H3Dialog.alert(err.message || String(err)); }
                return;
            }
            if (p.clips.length <= count) {
                // Keep 1 unedited placeholder clip so the plan always remains valid
                const placeholder = { name: "clip_001", frames: 124, continue: false, summary: "", description: "[Shot 1] ", soundscape: "", edit: false };
                p.clips = [placeholder];
                ctx.select(0);
            } else {
                p.clips.splice(startIdx, count);
                ctx.select(Math.min(startIdx, p.clips.length - 1));
            }
            ctx.changed(true);
            ctx.toast(_t("plan.fs_deleted"));
        }

        // --- Action: Apply a right-edge resize plan ---
        async function applyRightResize(iv, res) {
            if (res.mode === "noop") return;
            if (res.mode === "shrink" && res.removedIndices.length) {
                const hasText = res.removedIndices.some((idx) => clipHasContent(p.clips[idx - 1]));
                if (hasText && !(await H3Dialog.confirm(_t("plan.fs_shrink_confirm", { count: res.removedIndices.length })))) return;
            }
            const nextIv = intervals[intervals.indexOf(iv) + 1];
            anchorInterval(p, nextIv);
            const firstClip = p.clips[iv.clips[0] - 1];
            ensureNotLegacyCut(p, firstClip);

            const lastIdx = iv.clips[iv.clips.length - 1];
            if (res.mode === "extend-last") {
                p.clips[lastIdx - 1].frames = res.lastVis;
                ensureNotLegacyCut(p, p.clips[lastIdx - 1]);
            } else if (res.mode === "append") {
                if (res.lastVis && res.lastVis !== p.clips[lastIdx - 1].frames) {
                    p.clips[lastIdx - 1].frames = res.lastVis;
                }
                const made = makeEditClips(p, res.appended, lastIdx + 1);
                if (lastIdx < ctx.locked && ctx.media && ctx.media.insertBranchClips) {
                    ctx.changed(true);
                    try {
                        await ctx.media.insertBranchClips(lastIdx, made);
                        ctx.select(lastIdx + made.length - 1);
                    } catch (err) { H3Dialog.alert(err.message || String(err)); }
                    return;
                }
                p.clips.splice(lastIdx, 0, ...made);
                ctx.select(lastIdx + made.length - 1);
            } else if (res.mode === "shrink") {
                const keepLastIdx = iv.clips[res.keepCount - 1];
                if (res.trimmedVis !== null) p.clips[keepLastIdx - 1].frames = res.trimmedVis;
                if (res.removedIndices.length) {
                    const rmStart = res.removedIndices[0] - 1;
                    if (rmStart < ctx.locked && ctx.media && ctx.media.removeBranchClips) {
                        ctx.changed(true);
                        try {
                            await ctx.media.removeBranchClips(rmStart, res.removedIndices.length);
                            ctx.select(Math.min(keepLastIdx - 1, (window.H3Editor ? H3Editor.state.plan.clips.length : 1) - 1));
                        } catch (err) { H3Dialog.alert(err.message || String(err)); }
                        return;
                    }
                    p.clips.splice(rmStart, res.removedIndices.length);
                    if (ctx.sel >= p.clips.length) ctx.select(p.clips.length - 1);
                }
            }
            ctx.changed(true);
        }

        // --- Action: Apply a left-edge resize plan ---
        async function applyLeftResize(iv, res) {
            if (res.mode === "noop") return;
            if (res.mode === "shrink-left" && res.removedIndices.length) {
                const hasText = res.removedIndices.some((idx) => clipHasContent(p.clips[idx - 1]));
                if (hasText && !(await H3Dialog.confirm(_t("plan.fs_shrink_confirm", { count: res.removedIndices.length })))) return;
            }
            const nextIv = intervals[intervals.indexOf(iv) + 1];
            anchorInterval(p, nextIv);

            const firstIdx = iv.clips[0];
            const firstClip = p.clips[firstIdx - 1];
            if (res.mode === "extend-first") {
                firstClip.frames = res.firstVis;
                firstClip.edit_start = r6(res.newStart / FPS);
            } else if (res.mode === "prepend") {
                const made = makeEditClips(p, res.prepended, firstIdx);
                made[0].edit_start = r6(res.newStart / FPS);
                made[0].continue = false;
                if (firstIdx - 1 < ctx.locked && ctx.media && ctx.media.insertBranchClips) {
                    try {
                        await ctx.media.insertBranchClips(firstIdx - 1, made);
                        const movedFirst = window.H3Editor && H3Editor.state.plan.clips[firstIdx - 1 + made.length];
                        if (movedFirst) { delete movedFirst.edit_start; ensureNotLegacyCut(H3Editor.state.plan, movedFirst); ctx.changed(true); }
                        ctx.select(firstIdx - 1);
                    } catch (err) { H3Dialog.alert(err.message || String(err)); }
                    return;
                }
                delete firstClip.edit_start;
                ensureNotLegacyCut(p, firstClip);
                p.clips.splice(firstIdx - 1, 0, ...made);
                ctx.select(firstIdx - 1);
            } else if (res.mode === "shrink-left") {
                if (res.dropCount > 0 && firstIdx - 1 < ctx.locked && ctx.media && ctx.media.removeBranchClips) {
                    const kept = p.clips[firstIdx - 1 + res.dropCount];
                    if (kept) {
                        if (res.trimmedVis !== null) kept.frames = res.trimmedVis;
                        if (kept.continue) ctx.setContinue(kept, false, firstIdx + res.dropCount);
                        kept.edit_start = r6(res.newStart / FPS);
                        ctx.changed(true);
                    }
                    try {
                        await ctx.media.removeBranchClips(firstIdx - 1, res.dropCount);
                        ctx.select(firstIdx - 1);
                    } catch (err) { H3Dialog.alert(err.message || String(err)); }
                    return;
                }
                if (res.dropCount > 0) {
                    p.clips.splice(firstIdx - 1, res.dropCount);
                }
                const newFirst = p.clips[firstIdx - 1];
                if (res.trimmedVis !== null) newFirst.frames = res.trimmedVis;
                if (newFirst.continue) ctx.setContinue(newFirst, false, firstIdx);
                newFirst.edit_start = r6(res.newStart / FPS);
                ctx.select(firstIdx - 1);
            }
            ctx.changed(true);
        }

        // --- Render existing intervals as colored overlays on the filmstrip ---
        intervals.forEach((iv, ivIdx) => {
            const left = fx(iv.start_frame);
            const width = Math.max(fx(iv.end_frame) - left, 8);
            const color = clipColors[iv.clips[0]] || "#3a6ea5";
            const isSelIv = ivIdx === selIvIdx;
            const ivLocked = iv.clips.some((idx) => ctx.isLocked(idx - 1));
            const allLocked = iv.clips.every((idx) => ctx.isLocked(idx - 1));
            const firstIdx = iv.clips[0];
            const lastIdx = iv.clips[iv.clips.length - 1];
            const clipRangeLabel = iv.clips.length === 1 ? `#${firstIdx}` : `#${firstIdx}–${lastIdx}`;

            const block = h("div", {
                class: `fs-iv${isSelIv ? " sel" : ""}${ivLocked ? " locked" : ""}`,
                "data-iv": String(ivIdx),
                style: `left:${left}px;width:${width}px;--iv-color:${color}`,
                title: `${clipRangeLabel} · ${fmtRange(iv.start_frame, iv.end_frame)} (${iv.clips.length} ${iv.clips.length > 1 ? "clips" : "clip"})`,
            });

            // Internal clip segments + clickable split seams
            iv.slices.forEach((sl, k) => {
                const segL = ((sl.vis_start - iv.start_frame) / (iv.end_frame - iv.start_frame)) * 100;
                const segW = (sl.shown / (iv.end_frame - iv.start_frame)) * 100;
                const isClipSel = sl.index === selClipNum;
                const clipLocked = ctx.isLocked(sl.index - 1);
                const seg = h("div", {
                    class: `fs-seg${isClipSel ? " sel" : ""}${clipLocked ? " locked" : ""}`,
                    "data-clip": String(sl.index),
                    style: `left:${segL}%;width:${segW}%`,
                }, h("span", { class: "fs-seg-lbl" }, (clipLocked ? "🔒" : "") + `#${sl.index}`));
                block.append(seg);

                // Internal divider with hover scissor to split right at this clip boundary
                if (k > 0 && !ivLocked) {
                    const cutBtn = h("button", {
                        class: "fs-cut-seam",
                        style: `left:${segL}%`,
                        title: _t("plan.fs_split_here", { n: sl.index }),
                        onpointerdown: (e) => e.stopPropagation(),
                        onclick: (e) => { e.stopPropagation(); splitInterval(iv, k); },
                    }, "✂");
                    block.append(cutBtn);
                }
            });

            // Floating mini-actions on interval (Split + Delete)
            const actions = h("div", { class: "fs-iv-acts", onpointerdown: (e) => e.stopPropagation() });
            if (!ivLocked) {
                const canSplit = iv.clips.length >= 2 || iv.slices[0].shown >= MIN_SPLIT_SINGLE;
                actions.append(h("button", {
                    class: "fs-act-btn",
                    disabled: !canSplit || null,
                    title: canSplit ? _t("plan.fs_split_btn_title") : _t("plan.fs_split_too_short"),
                    onclick: (e) => { e.stopPropagation(); splitInterval(iv); },
                }, "✂"));
                actions.append(h("button", {
                    class: "fs-act-btn danger",
                    title: _t("plan.fs_delete_btn_title"),
                    onclick: (e) => { e.stopPropagation(); deleteInterval(iv); },
                }, "✕"));
            }
            block.append(h("div", { class: "fs-iv-bar" },
                h("span", { class: "fs-iv-badge" }, `${clipRangeLabel} · ${iv.clips.length} ${iv.clips.length > 1 ? "clips" : "clip"}`),
                actions));

            // Left & Right resize handles
            const leftHandle = !ivLocked ? h("div", {
                class: "fs-handle fs-handle-l",
                "data-iv-handle": `l-${ivIdx}`,
                title: _t("plan.fs_resize_left_title"),
            }) : null;
            const rightHandle = !allLocked ? h("div", {
                class: "fs-handle fs-handle-r",
                "data-iv-handle": `r-${ivIdx}`,
                title: _t("plan.fs_resize_right_title"),
            }) : null;
            if (leftHandle) block.append(leftHandle);
            if (rightHandle) block.append(rightHandle);

            // --- Dragging LEFT handle ---
            if (leftHandle) {
                leftHandle.addEventListener("pointerdown", (e) => {
                    e.preventDefault(); e.stopPropagation();
                    if (leftHandle.setPointerCapture) try { leftHandle.setPointerCapture(e.pointerId); } catch (_) { /* synthetic */ }
                    const prevIv = ivIdx > 0 ? intervals[ivIdx - 1] : null;
                    const minF = prevIv ? prevIv.end_frame : 0;
                    const maxF = iv.end_frame - 56;
                    const startX = e.clientX;
                    let latest = null;
                    block.classList.add("dragging");

                    const onMove = (ev) => {
                        const df = Math.round(((ev.clientX - startX) / stripWidth) * totalFrames);
                        const candStart = Math.max(minF, Math.min(maxF, iv.start_frame + df));
                        latest = planLeftResize(p, iv, candStart, UI.maxFrames);
                        const drawStart = latest.newStart;
                        const newL = fx(drawStart);
                        const newW = Math.max(fx(iv.end_frame) - newL, 8);
                        block.style.left = `${newL}px`;
                        block.style.width = `${newW}px`;
                        const dTxt = latest.deltaCount > 0 ? ` (+${latest.deltaCount})` : latest.deltaCount < 0 ? ` (${latest.deltaCount})` : "";
                        showTip(newL, `${fmtRange(drawStart, iv.end_frame)} (${((iv.end_frame - drawStart) / FPS).toFixed(1)}s) · ${latest.finalCount} ${latest.finalCount > 1 ? "clips" : "clip"}${dTxt}`);
                        seekPreview(drawStart / FPS);
                    };
                    const onUp = () => {
                        block.classList.remove("dragging");
                        hideTip();
                        window.removeEventListener("pointermove", onMove);
                        window.removeEventListener("pointerup", onUp);
                        if (latest && latest.mode !== "noop") applyLeftResize(iv, latest);
                    };
                    window.addEventListener("pointermove", onMove);
                    window.addEventListener("pointerup", onUp);
                });
            }

            // --- Dragging RIGHT handle ---
            if (rightHandle) {
                rightHandle.addEventListener("pointerdown", (e) => {
                    e.preventDefault(); e.stopPropagation();
                    if (rightHandle.setPointerCapture) try { rightHandle.setPointerCapture(e.pointerId); } catch (_) { /* synthetic */ }
                    const nextIv = ivIdx + 1 < intervals.length ? intervals[ivIdx + 1] : null;
                    const maxF = nextIv ? nextIv.start_frame : totalFrames;
                    const startX = e.clientX;
                    let latest = null;
                    block.classList.add("dragging");

                    const onMove = (ev) => {
                        const df = Math.round(((ev.clientX - startX) / stripWidth) * totalFrames);
                        const candEnd = Math.max(iv.start_frame + 56, Math.min(maxF, iv.end_frame + df));
                        latest = planRightResize(p, iv, candEnd, UI.maxFrames, ctx.isLocked);
                        const newW = Math.max(fx(latest.newEnd) - left, 8);
                        block.style.width = `${newW}px`;
                        const dTxt = latest.deltaCount > 0 ? ` (+${latest.deltaCount})` : latest.deltaCount < 0 ? ` (${latest.deltaCount})` : "";
                        showTip(left + newW - 60, `${fmtRange(iv.start_frame, latest.newEnd)} (${((latest.newEnd - iv.start_frame) / FPS).toFixed(1)}s) · ${latest.finalCount} ${latest.finalCount > 1 ? "clips" : "clip"}${dTxt}`);
                        seekPreview(latest.newEnd / FPS);
                    };
                    const onUp = () => {
                        block.classList.remove("dragging");
                        hideTip();
                        window.removeEventListener("pointermove", onMove);
                        window.removeEventListener("pointerup", onUp);
                        if (latest && latest.mode !== "noop") applyRightResize(iv, latest);
                    };
                    window.addEventListener("pointermove", onMove);
                    window.addEventListener("pointerup", onUp);
                });
            }

            // --- Clicking or Dragging interval BODY (select clip OR move whole interval) ---
            block.addEventListener("pointerdown", (e) => {
                if (e.target.closest(".fs-handle, .fs-iv-acts, .fs-cut-seam")) return;
                e.preventDefault(); e.stopPropagation();
                const segEl = e.target.closest(".fs-seg");
                const clickedClipIdx = segEl ? Number(segEl.dataset.clip) : iv.clips[0];

                    if (ivLocked) {
                        UI.fromStripClick = true;
                        ctx.select(clickedClipIdx - 1);
                        seekPreview(iv.start_frame / FPS);
                        return;
                    }

                const prevIv = ivIdx > 0 ? intervals[ivIdx - 1] : null;
                const nextIv = ivIdx + 1 < intervals.length ? intervals[ivIdx + 1] : null;
                const durF = iv.end_frame - iv.start_frame;
                const minStart = prevIv ? prevIv.end_frame : 0;
                const maxStart = (nextIv ? nextIv.start_frame : totalFrames) - durF;
                const startX = e.clientX;
                let moved = false;
                let curStart = iv.start_frame;

                const onMove = (ev) => {
                    if (!moved && Math.abs(ev.clientX - startX) < 5) return;
                    moved = true;
                    block.classList.add("dragging");
                    const df = Math.round(((ev.clientX - startX) / stripWidth) * totalFrames);
                    curStart = Math.max(minStart, Math.min(maxStart, iv.start_frame + df));
                    const newL = fx(curStart);
                    block.style.left = `${newL}px`;
                    showTip(newL, `${fmtRange(curStart, curStart + durF)} · ${iv.clips.length} ${iv.clips.length > 1 ? "clips" : "clip"}`);
                    seekPreview(curStart / FPS);
                };
                const onUp = () => {
                    block.classList.remove("dragging");
                    hideTip();
                    window.removeEventListener("pointermove", onMove);
                    window.removeEventListener("pointerup", onUp);
                    if (!moved) {
                        UI.fromStripClick = true;
                        ctx.select(clickedClipIdx - 1);
                        const sl = iv.slices.find((s) => s.index === clickedClipIdx) || iv.slices[0];
                        seekPreview(sl.vis_start / FPS);
                        return;
                    }
                    if (curStart !== iv.start_frame) {
                        anchorInterval(p, nextIv);
                        const firstClip = p.clips[iv.clips[0] - 1];
                        firstClip.edit_start = r6(curStart / FPS);
                        // Auto-set continue = false on non-contiguous jump (user remains free to re-check it)
                        if (iv.clips[0] > 1 && (!prevIv || curStart !== prevIv.end_frame) && firstClip.continue) {
                            ctx.setContinue(firstClip, false, iv.clips[0]);
                        }
                        ctx.select(iv.clips[0] - 1);
                        ctx.changed(true);
                    }
                };
                window.addEventListener("pointermove", onMove);
                window.addEventListener("pointerup", onUp);
            });

            track.append(block);

            // --- Merge button between consecutive intervals ---
            const nextIv = intervals[ivIdx + 1];
            if (nextIv && canMerge(iv, nextIv)) {
                const gapL = fx(iv.end_frame);
                const gapR = fx(nextIv.start_frame);
                const midX = (gapL + gapR) / 2;
                const mergeBtn = h("button", {
                    class: "fs-merge-btn",
                    "data-merge": `${ivIdx}-${ivIdx + 1}`,
                    style: `left:${midX}px`,
                    title: _t("plan.fs_merge_title", { a: `#${iv.clips[0]}`, b: `#${nextIv.clips[0]}` }),
                    onpointerdown: (e) => e.stopPropagation(),
                    onclick: (e) => { e.stopPropagation(); mergeIntervals(iv, nextIv); },
                }, "🔗");
                track.append(mergeBtn);
            }
        });

        // --- Dragging on EMPTY track space to CREATE a new interval (with live clip count!) ---
        track.addEventListener("pointermove", (e) => {
            if (rubber.hidden === false) return;
            const rect = track.getBoundingClientRect();
            const px = Math.max(0, Math.min(stripWidth, e.clientX - rect.left));
            hoverLine.hidden = false;
            hoverLine.style.left = `${px}px`;
            if (!e.target.closest(".fs-iv, .fs-merge-btn")) {
                const f = xToFrame(px);
                statusEl.textContent = `${fmtT(f)} · ${_t("plan.fs_drag_to_create")}`;
                if (UI.showPlayer) seekPreview(f / FPS);
            } else {
                statusEl.textContent = "";
            }
        });
        track.addEventListener("pointerleave", () => { hoverLine.hidden = true; statusEl.textContent = ""; });

        track.addEventListener("pointerdown", (e) => {
            if (e.target.closest(".fs-iv, .fs-merge-btn")) return;
            e.preventDefault();
            const rect = track.getBoundingClientRect();
            const anchorPx = Math.max(0, Math.min(stripWidth, e.clientX - rect.left));
            const anchorF = xToFrame(anchorPx);

            // Clamp creation strictly to the empty gap containing anchorF
            const prevIv = findPrevInterval(anchorF);
            const nextIv = findNextInterval(anchorF);
            const gapMin = prevIv ? prevIv.end_frame : 0;
            const gapMax = nextIv ? nextIv.start_frame : totalFrames;
            if (gapMax - gapMin < H3.EDIT_MIN_FRAMES) {
                ctx.toast(_t("plan.fs_gap_too_small"));
                return;
            }
            const insertAt = findInsertIndex(anchorF);
            const needsShift = insertAt < ctx.locked;
            if (needsShift && !(ctx.media && ctx.media.insertBranchClips)) {
                ctx.toast(_t("plan.fs_locked_before"));
                return;
            }

            let curA = anchorF, curB = anchorF;
            let dragged = false;
            const cCtx = H3.contextOf(p);

            const drawRubber = (a, b) => {
                const span = b - a;
                const made = previewCuts(span, cCtx, UI.maxFrames);
                const covered = made.length ? made.reduce((sum, m) => sum + m.frames, 0) : span;
                const shownEnd = made.length ? a + covered : b;
                const l = fx(a), w = Math.max(fx(shownEnd) - l, 2);
                rubber.hidden = false;
                rubber.style.left = `${l}px`;
                rubber.style.width = `${w}px`;
                // Render live internal clip dividers + prominent live clip count inside rubber-band
                const kids = [];
                let acc = 0;
                for (let k = 0; k < made.length; k++) {
                    acc += made[k].frames;
                    if (k < made.length - 1 && covered > 0) {
                        kids.push(h("div", { class: "fs-rub-cut", style: `left:${(acc / covered) * 100}%` }));
                    }
                }
                const countTxt = made.length
                    ? (UI.autoScenes ? `~${made.length} ${made.length > 1 ? "clips" : "clip"} (auto)` : `${made.length} ${made.length > 1 ? "clips" : "clip"}`)
                    : _t("plan.fs_too_short_badge");
                kids.push(h("div", { class: "fs-rub-count" }, countTxt));
                rubber.replaceChildren(...kids);
                showTip(l, `${fmtRange(a, shownEnd)} (${(covered / FPS).toFixed(1)}s) · ${countTxt}`);
            };

            const onMove = (ev) => {
                const px = Math.max(0, Math.min(stripWidth, ev.clientX - rect.left));
                if (!dragged && Math.abs(px - anchorPx) < 5) return;
                dragged = true;
                const f = Math.max(gapMin, Math.min(gapMax, xToFrame(px)));
                curA = Math.min(anchorF, f);
                curB = Math.max(anchorF, f);
                drawRubber(curA, curB);
                seekPreview(f / FPS);
            };
            const onUp = async () => {
                window.removeEventListener("pointermove", onMove);
                window.removeEventListener("pointerup", onUp);
                rubber.hidden = true;
                hideTip();
                if (!dragged) {
                    seekPreview(anchorF / FPS);
                    return;
                }
                const span = curB - curA;
                if (span < 56) {
                    ctx.toast(_t("plan.fs_min_2s"));
                    return;
                }
                let cuts = [];
                if (UI.autoScenes && ctx.media && ctx.media.sceneCuts && rel) {
                    statusEl.textContent = _t("plan.edit_video_finding_shots");
                    try {
                        const rawCuts = await ctx.media.sceneCuts(rel, curA, curB);
                        cuts = rawCuts.map((c) => c - curA);
                    } catch (err) {
                        statusEl.textContent = "";
                        ctx.toast(err.message);
                        return;
                    }
                    statusEl.textContent = "";
                }
                const made = H3.editCuts(span, cuts, cCtx, UI.maxFrames);
                if (!made.length) {
                    ctx.toast(_t("plan.fs_min_2s"));
                    return;
                }
                const created = makeEditClips(p, made, insertAt + 1);
                created[0].edit_start = r6(curA / FPS);
                created[0].continue = false;
                if (needsShift) {
                    try {
                        const res = await ctx.media.insertBranchClips(insertAt, created);
                        ctx.select(insertAt);
                        ctx.toast(res.shifted > 0
                            ? _t("plan.fs_inserted_shifted", { count: res.inserted, shifted: res.shifted })
                            : _t("plan.fs_created", { count: created.length, v0: fmtRange(curA, curA + made.reduce((a, m) => a + m.frames, 0)) }));
                    } catch (err) {
                        H3Dialog.alert(err.message || String(err));
                    }
                    return;
                }
                // Anchor the next interval so inserting before it never shifts it
                anchorInterval(p, nextIv);
                // If plan had a single untouched unedited placeholder, replace it cleanly
                if (p.clips.length === 1 && p.clips[0].edit === false && !clipHasContent(p.clips[0]) && ctx.locked === 0) {
                    p.clips = created;
                    ctx.select(0);
                } else {
                    p.clips.splice(insertAt, 0, ...created);
                    ctx.select(insertAt);
                }
                ctx.changed(true);
                ctx.toast(_t("plan.fs_created", { count: created.length, v0: fmtRange(curA, curA + made.reduce((a, m) => a + m.frames, 0)) }));
            };
            window.addEventListener("pointermove", onMove);
            window.addEventListener("pointerup", onUp);
        });

        const wrap = h("div", { class: "fs-wrap" }, ruler, track);
        let paintRaf = 0;
        const schedulePaint = () => {
            if (paintRaf) return;
            paintRaf = requestAnimationFrame(() => {
                paintRaf = 0;
                paintCanvas(wrap.scrollLeft, wrap.clientWidth || baseWidth);
            });
        };
        wrap.addEventListener("scroll", () => {
            UI.scrollLeft = wrap.scrollLeft;
            schedulePaint();
            scheduleZoomSprite(wrap.scrollLeft, wrap.clientWidth || baseWidth);
        });
        // Shift + mouse wheel: smooth zoom anchored under the mouse cursor
        wrap.addEventListener("wheel", (e) => {
            if (!e.shiftKey) return;
            e.preventDefault();
            const rect = wrap.getBoundingClientRect();
            const mouseX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
            const ratio = (wrap.scrollLeft + mouseX) / stripWidth;
            const factor = e.deltaY < 0 ? 1.3 : 1 / 1.3;
            applyZoom(UI.zoom * factor, ratio, mouseX);
        }, { passive: false });

        const box = h("div", { class: "fs-box", id: "sourceFilmstrip" }, head, wrap);

        // Collapsible live source video preview player
        if (UI.showPlayer && videoUrl) {
            const playable = ctx.media.playableVideo ? ctx.media.playableVideo(rel, "fs-player") : null;
            previewVideo = playable ? playable.video : h("video", { controls: true, preload: "metadata", src: videoUrl, class: "fs-player" });
            previewWrap = h("div", { class: "fs-preview-row" }, playable ? playable.wrap : previewVideo);
            previewVideo.addEventListener("loadedmetadata", () => {
                if (Number.isFinite(previewVideo.duration) && previewVideo.duration > 0 && !UI.duration) {
                    UI.duration = previewVideo.duration;
                    ctx.redraw();
                }
                if (UI.playhead > 0) seekPreview(UI.playhead);
            });
            box.append(previewWrap);
        }

        // Legend / hint row
        box.append(h("div", { class: "fs-legend" },
            h("span", {}, _t("plan.fs_legend_drag")),
            h("span", {}, _t("plan.fs_legend_move")),
            h("span", {}, "✂ " + _t("plan.fs_legend_split")),
            h("span", {}, "🔗 " + _t("plan.fs_legend_merge")),
            h("span", {}, _t("plan.fs_legend_zoom"))));

        container.append(box);
        const vpW = wrap.clientWidth || baseWidth;
        const selChanged = ctx.sel !== UI.lastSel;
        UI.lastSel = ctx.sel;
        const fromStrip = UI.fromStripClick;
        UI.fromStripClick = false;
        if (selChanged && !fromStrip && ctx.sel >= 0 && slices[ctx.sel]) {
            const sl = slices[ctx.sel];
            const segMid = (fx(sl.vis_start) + fx(sl.vis_end)) * 0.5;
            if (stripWidth > vpW) {
                UI.scrollLeft = Math.max(0, Math.min(stripWidth - vpW, Math.round(segMid - vpW * 0.5)));
            }
            if (UI.showPlayer) seekPreview(sl.vis_start / FPS);
        }
        if (UI.scrollLeft) wrap.scrollLeft = UI.scrollLeft;
        paintCanvas(wrap.scrollLeft, vpW);
        scheduleZoomSprite(wrap.scrollLeft, vpW);
    }

    // -----------------------------------------------------------------------------------------
    // 0.67.3 / 0.69.4: Auto-calibrated macro-scene interval generator (middle excerpt of each scene)
    // -----------------------------------------------------------------------------------------
    function clipStepSizes(targetVis, context) {
        const clamped = Math.max(56, Math.min(345, targetVis || 124));
        const f1 = Math.max(56, Math.min(345, H3.snapVisible(clamped, false)));
        const minContVis = Math.max(17, Math.ceil((H3.EDIT_MIN_FRAMES - context) / 17) * 17);
        const maxContVis = Math.max(minContVis, Math.floor((H3.EDIT_MAX_FRAMES - context) / 17) * 17);
        const fk = Math.max(minContVis, Math.min(maxContVis, H3.snapVisible(clamped, true)));
        return { f1, fk };
    }

    function planSceneWithCount(scene, count, f1, fk, context, totalFrames, minAllowedFrame = 0) {
        const sA = Math.max(minAllowedFrame, Math.round(scene.start * FPS));
        const sB = Math.min(totalFrames, Math.round(scene.end * FPS));
        const sceneLen = sB - sA;
        if (sceneLen < 56 || count <= 0) return null;

        let specs = [];
        const wantTotal = f1 + (count - 1) * fk;
        if (wantTotal <= sceneLen) {
            specs = [{ frames: f1, continue: false }];
            for (let k = 1; k < count; k++) specs.push({ frames: fk, continue: true });
        } else if (sceneLen >= f1) {
            const fitCont = Math.min(count - 1, Math.floor((sceneLen - f1) / fk));
            specs = [{ frames: f1, continue: false }];
            for (let k = 0; k < fitCont; k++) specs.push({ frames: fk, continue: true });
        } else {
            specs = H3.editCuts(sceneLen, [], context, Math.min(H3.EDIT_MAX_FRAMES, f1));
            if (specs.length > count) specs = specs.slice(0, count);
        }
        if (!specs.length) return null;

        const covered = specs.reduce((a, s) => a + s.frames, 0);
        const mid = Math.round((sA + sB) / 2);
        let ivStart = Math.max(sA, Math.min(sB - covered, mid - Math.floor(covered / 2)));
        if (ivStart + covered > totalFrames) ivStart = Math.max(sA, totalFrames - covered);
        if (ivStart < minAllowedFrame || ivStart + covered > totalFrames) return null;
        return { startFrame: ivStart, endFrame: ivStart + covered, specs };
    }

    function planAutoSceneInterval(scene, opts, context, totalFrames, minAllowedFrame = 0) {
        const sA = Math.max(minAllowedFrame, Math.round(scene.start * FPS));
        const sB = Math.min(totalFrames, Math.round(scene.end * FPS));
        const sceneLen = sB - sA;
        if (sceneLen < 56) return null;

        if (opts.sizing === "clips") {
            const count = Math.max(1, Math.min(12, Math.round(opts.clipsPerScene || 2)));
            const { f1, fk } = clipStepSizes(opts.clipFrames || 124, context);
            return planSceneWithCount(scene, count, f1, fk, context, totalFrames, minAllowedFrame);
        }
        const wantFrames = Math.min(sceneLen, Math.max(56, Math.round((opts.extractSec || 15) * FPS)));
        const maxGen = Math.max(90, Math.min(H3.EDIT_MAX_FRAMES, opts.maxClipFrames || 158));
        const specs = H3.editCuts(wantFrames, [], context, maxGen);
        if (!specs.length) return null;

        const covered = specs.reduce((a, s) => a + s.frames, 0);
        const mid = Math.round((sA + sB) / 2);
        let ivStart = Math.max(sA, Math.min(sB - covered, mid - Math.floor(covered / 2)));
        if (ivStart + covered > totalFrames) ivStart = Math.max(sA, totalFrames - covered);
        if (ivStart < minAllowedFrame || ivStart + covered > totalFrames) return null;
        return { startFrame: ivStart, endFrame: ivStart + covered, specs };
    }

    // 0.69.4: Allocate clips across enabled scenes to hit a desired final assembled duration (end-to-end)
    function planAutoTotalDuration(scenes, enabled, opts, context, totalFrames, lockedEndFrame, lockedFrames, maxNewClips) {
        const { f1, fk } = clipStepSizes(opts.clipFrames || 124, context);
        const targetTotalFrames = Math.max(56, Math.round((opts.targetTotalSec || 30) * FPS));
        const budgetFrames = Math.max(0, targetTotalFrames - lockedFrames);

        const meta = scenes.map((sc, i) => {
            const blockedByLock = Math.round(sc.end * FPS) <= lockedEndFrame + 56;
            const sA = Math.max(lockedEndFrame, Math.round(sc.start * FPS));
            const sB = Math.min(totalFrames, Math.round(sc.end * FPS));
            const len = Math.max(0, sB - sA);
            const firstLen = len >= f1 ? f1 : (len >= 56 ? H3.largestRun(len) : 0);
            const maxClips = firstLen >= 56 ? (len >= f1 ? 1 + Math.floor((len - f1) / fk) : 1) : 0;
            return { idx: i, scene: sc, blockedByLock, on: !!(enabled[i] && !blockedByLock), len, firstLen, maxClips };
        });

        const eligible = meta.filter((m) => m.on && m.maxClips > 0);
        const counts = new Map();
        const skippedForTarget = new Set();

        if (budgetFrames >= 56 && eligible.length && maxNewClips > 0) {
            const minSumAll = eligible.reduce((a, m) => a + m.firstLen, 0);
            if (minSumAll > budgetFrames + f1 * 0.5 || eligible.length > maxNewClips) {
                // Fewer clips needed than checked scenes: pick K evenly spaced scenes (1 clip each)
                const k = Math.max(1, Math.min(eligible.length, maxNewClips, Math.round(budgetFrames / f1) || 1));
                const chosen = new Set();
                if (k === 1) {
                    chosen.add(Math.floor(eligible.length / 2));
                } else {
                    for (let t = 0; t < k; t++) chosen.add(Math.round((t * (eligible.length - 1)) / (k - 1)));
                }
                eligible.forEach((m, j) => {
                    if (chosen.has(j)) counts.set(m.idx, 1);
                    else skippedForTarget.add(m.idx);
                });
            } else {
                // At least 1 clip per checked scene, then add clips evenly (preferring longer scenes) until closest to target
                let usedFrames = 0, usedClips = 0;
                for (const m of eligible) {
                    counts.set(m.idx, 1);
                    usedFrames += m.firstLen;
                    usedClips += 1;
                }
                const midIdx = (eligible.length - 1) / 2;
                while (usedClips < maxNewClips) {
                    const rem = budgetFrames - usedFrames;
                    if (rem < fk * 0.5) break;
                    let best = null, bestJ = -1;
                    for (let j = 0; j < eligible.length; j++) {
                        const m = eligible[j];
                        const c = counts.get(m.idx) || 0;
                        if (c >= m.maxClips) continue;
                        if (!best) { best = m; bestJ = j; continue; }
                        const bc = counts.get(best.idx) || 0;
                        if (c < bc || (c === bc && (m.len > best.len || (m.len === best.len && Math.abs(j - midIdx) < Math.abs(bestJ - midIdx))))) {
                            best = m; bestJ = j;
                        }
                    }
                    if (!best) break;
                    counts.set(best.idx, (counts.get(best.idx) || 0) + 1);
                    usedClips += 1;
                    usedFrames += fk;
                }
            }
        } else if (budgetFrames < 56 && lockedFrames > 0) {
            for (const m of eligible) skippedForTarget.add(m.idx);
        }

        let cursor = lockedEndFrame;
        return meta.map((m) => {
            if (!m.on) return { scene: m.scene, enabled: false, blockedByLock: m.blockedByLock, plan: null, skippedForTarget: false };
            const count = counts.get(m.idx) || 0;
            if (!count) return { scene: m.scene, enabled: false, blockedByLock: false, plan: null, skippedForTarget: skippedForTarget.has(m.idx) };
            const planned = planSceneWithCount(m.scene, count, f1, fk, context, totalFrames, cursor);
            if (planned) cursor = planned.endFrame;
            return { scene: m.scene, enabled: !!planned, blockedByLock: false, plan: planned, skippedForTarget: false };
        });
    }

    function evenScenesFor(durSec, count) {
        const n = Math.max(1, Math.min(16, Math.round(count || 4)));
        const step = durSec / n;
        const out = [];
        for (let i = 0; i < n; i++) {
            const a = i * step, b = (i + 1) * step;
            out.push({ start: +a.toFixed(3), end: +b.toFixed(3), duration: +(b - a).toFixed(3), mid: +((a + b) / 2).toFixed(3), score: 0 });
        }
        return out;
    }

    function drawThumbAt(canvasEl, timeSec, durSec) {
        if (!UI.stripImg || !UI.stripMeta || !UI.stripImg.naturalWidth || !(durSec > 0)) return;
        const g = canvasEl.getContext("2d");
        if (!g) return;
        const m = UI.stripMeta;
        const tw = m.thumb_w || (UI.stripImg.naturalWidth / m.cols);
        const th = m.thumb_h || (UI.stripImg.naturalHeight / m.rows);
        const step = m.step || (durSec / Math.max(1, m.count));
        const k = Math.max(0, Math.min(m.count - 1, Math.round((timeSec - (m.start || 0)) / Math.max(1e-6, step))));
        g.drawImage(UI.stripImg, (k % m.cols) * tw, Math.floor(k / m.cols) * th, tw, th, 0, 0, canvasEl.width, canvasEl.height);
    }

    function openAutoModal(ctx, durSec, totalFrames, rel, slices) {
        const p = ctx.plan;
        const cCtx = H3.contextOf(p);
        const canDetect = !!(ctx.media && ctx.media.detectScenes && rel);
        const autoMax = Math.max(2, Math.min(14, Math.round(Math.pow(Math.max(1, durSec) / 12, 0.55)) + 1));

        // Locked floor: scenes before/overlapping already-generated takes cannot be replaced
        let lockedEndFrame = 0, lockedFrames = 0;
        for (let i = 0; i < ctx.locked; i++) {
            if (slices[i]) {
                lockedEndFrame = Math.max(lockedEndFrame, slices[i].vis_end);
                lockedFrames += Math.max(0, slices[i].vis_end - slices[i].vis_start);
            } else if (p.clips[i]) {
                lockedFrames += Number(p.clips[i].frames || 0);
            }
        }

        const defaultTargetSec = Math.max(5, Math.min(Math.floor(durSec) || 60, Math.min(60, Math.round((durSec * 0.5) / 5) * 5 || Math.round(durSec))));

        const state = {
            strategy: canDetect ? "detect" : "even", // "detect" | "even"
            sensitivity: 0.5,
            maxScenes: autoMax,
            evenCount: Math.min(autoMax, 5),
            sizing: "total",                          // "total" | "clips" | "duration"
            targetTotalSec: defaultTargetSec,
            clipsPerScene: 2,
            clipFrames: 124,                          // ~5.2 s (default around 5 s)
            extractSec: 15,
            maxClipFrames: 158,                       // ~5.0 s continued / ~6.6 s first
            alignShots: false,
            loading: false,
            error: "",
            scenes: [],                               // detected or even scenes
            enabled: [],                              // boolean per scene
            autoInfo: null,
        };

        const body = h("div", { class: "fs-auto-modal" });
        const close = () => overlay.remove();
        const overlay = h("div", { class: "tk-modal", style: "z-index:120", onclick: (e) => { if (e.target === overlay) close(); } },
            h("div", { class: "tk-box tk-form wide" },
                h("div", { class: "tk-box-head" },
                    h("b", {}, "✨ " + _t("plan.fs_auto_title")),
                    h("span", { style: "flex:1" }),
                    h("button", { onclick: close }, _t("plan.close"))),
                body));
        document.body.append(overlay);

        const listBox = h("div", { class: "fs-auto-list" });
        const summaryBox = h("div", { class: "fs-auto-summary" });
        const applyBtn = h("button", { class: "primary fs-auto-apply" }, _t("plan.fs_auto_apply"));

        function computePlans() {
            if (state.sizing === "total") {
                return planAutoTotalDuration(state.scenes, state.enabled, state, cCtx, totalFrames, lockedEndFrame, lockedFrames, Math.max(0, H3.MAX_CLIPS - ctx.locked));
            }
            let cursor = lockedEndFrame;
            return state.scenes.map((sc, i) => {
                const blockedByLock = Math.round(sc.end * FPS) <= lockedEndFrame + 56;
                const on = state.enabled[i] && !blockedByLock;
                if (!on) return { scene: sc, enabled: false, blockedByLock, plan: null, skippedForTarget: false };
                const planned = planAutoSceneInterval(sc, state, cCtx, totalFrames, cursor);
                if (planned) cursor = planned.endFrame;
                return { scene: sc, enabled: !!planned, blockedByLock, plan: planned, skippedForTarget: false };
            });
        }

        function renderPreview() {
            listBox.innerHTML = "";
            if (state.loading) {
                listBox.append(h("div", { class: "hint", style: "padding:14px;text-align:center" }, _t("plan.fs_auto_analyzing")));
                summaryBox.textContent = "";
                applyBtn.disabled = true;
                return;
            }
            if (state.error) {
                listBox.append(h("div", { class: "error", style: "padding:8px" }, state.error));
            }
            const items = computePlans();
            let totalNewClips = 0, totalNewFrames = 0, activeScenes = 0;

            items.forEach((it, i) => {
                const sc = it.scene;
                const thumb = h("canvas", { class: "fs-auto-thumb", width: "72", height: "40" });
                drawThumbAt(thumb, sc.mid, durSec);
                const cb = h("input", {
                    type: "checkbox",
                    checked: state.enabled[i] && !it.blockedByLock,
                    disabled: it.blockedByLock || null,
                    onchange: (e) => { state.enabled[i] = e.target.checked; renderPreview(); },
                });
                let detail;
                if (it.blockedByLock) {
                    detail = h("span", { class: "hint" }, "🔒 " + _t("plan.fs_auto_before_locked"));
                } else if (it.plan) {
                    activeScenes++;
                    totalNewClips += it.plan.specs.length;
                    totalNewFrames += (it.plan.endFrame - it.plan.startFrame);
                    detail = h("span", { class: "fs-auto-pick" },
                        `🎞 ${fmtRange(it.plan.startFrame, it.plan.endFrame)} · `,
                        h("b", {}, `${it.plan.specs.length} ${it.plan.specs.length > 1 ? "clips" : "clip"}`));
                } else if (it.skippedForTarget) {
                    detail = h("span", { class: "hint" }, _t("plan.fs_auto_skipped_target"));
                } else {
                    detail = h("span", { class: "hint" }, _t("plan.fs_auto_skipped"));
                }
                listBox.append(h("label", { class: `fs-auto-row${it.plan ? "" : " off"}` },
                    cb, thumb,
                    h("div", { class: "fs-auto-info" },
                        h("div", {}, h("b", {}, _t("plan.fs_auto_scene_n", { n: i + 1 })),
                            h("span", { class: "hint" }, ` (${fmtT(Math.round(sc.start * FPS))} → ${fmtT(Math.round(sc.end * FPS))} · ${Math.round(sc.duration)}s)`)),
                        detail)));
            });

            const grandTotal = ctx.locked + totalNewClips;
            const tooMany = grandTotal > H3.MAX_CLIPS;
            summaryBox.className = "fs-auto-summary" + (tooMany ? " bad" : "");
            if (tooMany) {
                summaryBox.textContent = _t("plan.fs_auto_too_many", { count: grandTotal, max: H3.MAX_CLIPS });
            } else if (state.sizing === "total") {
                const targetF = Math.max(56, Math.round((state.targetTotalSec || 30) * FPS));
                if (activeScenes === 0 && lockedFrames >= targetF - 55) {
                    summaryBox.textContent = _t("plan.fs_auto_target_already_reached", { dur: fmtT(lockedFrames) });
                } else {
                    summaryBox.textContent = _t("plan.fs_auto_summary_target", {
                        scenes: activeScenes,
                        clips: totalNewClips,
                        dur: fmtT(lockedFrames + totalNewFrames),
                        target: fmtT(targetF),
                    });
                }
            } else {
                summaryBox.textContent = _t("plan.fs_auto_summary", { scenes: activeScenes, clips: totalNewClips, dur: fmtT(totalNewFrames) });
            }
            applyBtn.disabled = state.loading || activeScenes === 0 || tooMany;
        }

        async function loadScenes() {
            state.error = "";
            if (state.strategy === "even") {
                state.scenes = evenScenesFor(durSec, state.evenCount);
                state.enabled = state.scenes.map(() => true);
                renderPreview();
                return;
            }
            state.loading = true;
            renderPreview();
            try {
                const res = await ctx.media.detectScenes(rel, { maxScenes: state.maxScenes, sensitivity: state.sensitivity });
                state.scenes = (res && res.scenes) || [];
                state.autoInfo = res && res.params ? res.params : null;
                state.enabled = state.scenes.map(() => true);
            } catch (err) {
                state.error = err.message || String(err);
                state.scenes = [];
                state.enabled = [];
            } finally {
                state.loading = false;
                renderPreview();
            }
        }

        // --- Controls ---
        const detectWrap = h("div", { class: "tk-inline fs-auto-sub" });
        const evenWrap = h("div", { class: "tk-inline fs-auto-sub" });

        const sensSel = h("select", {
            onchange: (e) => { state.sensitivity = +e.target.value; loadScenes(); },
        }, [
            [0.25, _t("plan.fs_auto_sens_low")],
            [0.5, _t("plan.fs_auto_sens_med")],
            [0.75, _t("plan.fs_auto_sens_high")],
        ].map(([v, lbl]) => h("option", { value: v, selected: v === state.sensitivity || null }, lbl)));

        const maxScIn = h("input", {
            type: "number", min: 2, max: 16, value: state.maxScenes, style: "width:62px",
            onchange: (e) => { state.maxScenes = Math.max(2, Math.min(16, +e.target.value || autoMax)); e.target.value = state.maxScenes; loadScenes(); },
        });
        detectWrap.append(
            h("span", {}, _t("plan.fs_auto_sensitivity")), sensSel,
            h("span", {}, _t("plan.fs_auto_max_scenes")), maxScIn,
            h("span", { class: "hint" }, _t("plan.fs_auto_calibrated", { v0: fmtT(totalFrames), n: autoMax })));

        const evenIn = h("input", {
            type: "number", min: 1, max: 16, value: state.evenCount, style: "width:62px",
            onchange: (e) => { state.evenCount = Math.max(1, Math.min(16, +e.target.value || 4)); e.target.value = state.evenCount; loadScenes(); },
        });
        evenWrap.append(h("span", {}, _t("plan.fs_auto_even_count")), evenIn);

        const syncStrategyVis = () => {
            detectWrap.hidden = state.strategy !== "detect";
            evenWrap.hidden = state.strategy !== "even";
        };
        syncStrategyVis();

        const stratRow = h("div", { class: "tk-inline fs-auto-row-ctrl" },
            h("label", { class: "tk-inline" }, h("input", {
                type: "radio", name: "fs_strat", checked: state.strategy === "detect", disabled: !canDetect || null,
                onchange: () => { state.strategy = "detect"; syncStrategyVis(); loadScenes(); },
            }), _t("plan.fs_auto_mode_detect")),
            h("label", { class: "tk-inline" }, h("input", {
                type: "radio", name: "fs_strat", checked: state.strategy === "even",
                onchange: () => { state.strategy = "even"; syncStrategyVis(); loadScenes(); },
            }), _t("plan.fs_auto_mode_even")));

        // Sizing controls: target final duration (default), by clip count per scene, or by excerpt duration per scene
        const clipLenOptions = [73, 90, 107, 124, 141, 158, 192, 226, 260];
        const maxTotalSec = Math.max(10, Math.min(1800, Math.ceil(durSec)));
        const totalSecIn = h("input", {
            type: "number", "data-fs-total-sec": "1", min: 3, max: maxTotalSec, step: 1, value: state.targetTotalSec, style: "width:70px",
            oninput: (e) => { const v = Number(e.target.value); if (Number.isFinite(v) && v >= 3) { state.targetTotalSec = Math.min(maxTotalSec, v); renderPreview(); } },
            onchange: (e) => { state.targetTotalSec = Math.max(3, Math.min(maxTotalSec, Number(e.target.value) || defaultTargetSec)); e.target.value = state.targetTotalSec; renderPreview(); },
        });
        const totalClipLenSel = h("select", {
            "data-fs-total-len": "1",
            onchange: (e) => { state.clipFrames = +e.target.value; clipLenSel.value = String(state.clipFrames); renderPreview(); },
        }, clipLenOptions.map((f) =>
            h("option", { value: f, selected: f === state.clipFrames || null }, `${(f / FPS).toFixed(1)}s`)));

        const clipsCountIn = h("input", {
            type: "number", min: 1, max: 12, value: state.clipsPerScene, style: "width:56px",
            onchange: (e) => { state.clipsPerScene = Math.max(1, Math.min(12, +e.target.value || 2)); e.target.value = state.clipsPerScene; renderPreview(); },
        });
        const clipLenSel = h("select", {
            onchange: (e) => { state.clipFrames = +e.target.value; totalClipLenSel.value = String(state.clipFrames); renderPreview(); },
        }, clipLenOptions.map((f) =>
            h("option", { value: f, selected: f === state.clipFrames || null }, `${(f / FPS).toFixed(1)}s`)));

        const durSecIn = h("input", {
            type: "number", min: 4, max: 60, value: state.extractSec, style: "width:64px",
            onchange: (e) => { state.extractSec = Math.max(4, Math.min(60, +e.target.value || 15)); e.target.value = state.extractSec; renderPreview(); },
        });
        const durMaxSel = h("select", {
            onchange: (e) => { state.maxClipFrames = +e.target.value; renderPreview(); },
        }, [124, 141, 158, 175, 209, 243, 277, 311, 345].map((f) =>
            h("option", { value: f, selected: f === state.maxClipFrames || null }, `${(f / FPS).toFixed(1)}s`)));

        const totalWrap = h("div", { class: "tk-inline fs-auto-sub" },
            h("span", {}, _t("plan.fs_auto_total_label")), totalSecIn,
            h("span", {}, _t("plan.fs_auto_clip_len")), totalClipLenSel);
        const clipsWrap = h("div", { class: "tk-inline fs-auto-sub" },
            clipsCountIn, h("span", {}, _t("plan.fs_auto_clips_of")), clipLenSel);
        const durWrap = h("div", { class: "tk-inline fs-auto-sub" },
            durSecIn, h("span", {}, "s · " + _t("plan.fs_max_clip")), durMaxSel);

        const syncSizingVis = () => {
            totalWrap.hidden = state.sizing !== "total";
            clipsWrap.hidden = state.sizing !== "clips";
            durWrap.hidden = state.sizing !== "duration";
        };
        syncSizingVis();

        const sizeRow = h("div", { class: "tk-inline fs-auto-row-ctrl" },
            h("label", { class: "tk-inline" }, h("input", {
                type: "radio", name: "fs_size", value: "total", checked: state.sizing === "total",
                onchange: () => { state.sizing = "total"; syncSizingVis(); renderPreview(); },
            }), _t("plan.fs_auto_by_total")),
            h("label", { class: "tk-inline" }, h("input", {
                type: "radio", name: "fs_size", value: "clips", checked: state.sizing === "clips",
                onchange: () => { state.sizing = "clips"; syncSizingVis(); renderPreview(); },
            }), _t("plan.fs_auto_by_clips")),
            h("label", { class: "tk-inline" }, h("input", {
                type: "radio", name: "fs_size", value: "duration", checked: state.sizing === "duration",
                onchange: () => { state.sizing = "duration"; syncSizingVis(); renderPreview(); },
            }), _t("plan.fs_auto_by_duration")));

        const alignCb = h("label", { class: "tk-inline fs-auto-sub" },
            h("input", {
                type: "checkbox", checked: state.alignShots,
                disabled: !(ctx.media && ctx.media.sceneCuts && rel) || null,
                onchange: (e) => { state.alignShots = e.target.checked; },
            }),
            _t("plan.fs_auto_align_shots"));

        applyBtn.onclick = async () => {
            const items = computePlans().filter((it) => it.plan);
            if (!items.length) return;
            const unlockedClips = p.clips.slice(ctx.locked);
            const hasText = unlockedClips.some(clipHasContent);
            if (hasText && !(await H3Dialog.confirm(_t("plan.fs_auto_replace_confirm", { count: unlockedClips.length })))) return;

            applyBtn.disabled = true;
            const kept = p.clips.slice(0, ctx.locked);
            const usedNames = new Set(kept.map((c) => c.name));
            const added = [];
            try {
                for (const it of items) {
                    let specs = it.plan.specs;
                    if (state.alignShots && ctx.media && ctx.media.sceneCuts && rel) {
                        summaryBox.textContent = _t("plan.edit_video_finding_shots");
                        const cuts = await ctx.media.sceneCuts(rel, it.plan.startFrame, it.plan.endFrame);
                        const relCuts = cuts.map((c) => c - it.plan.startFrame);
                        const maxF = state.sizing === "duration" ? state.maxClipFrames : Math.min(H3.EDIT_MAX_FRAMES, state.clipFrames + cCtx);
                        const aligned = H3.editCuts(it.plan.endFrame - it.plan.startFrame, relCuts, cCtx, maxF);
                        if (aligned.length) specs = aligned;
                    }
                    const batch = specs.map((spec, k) => makeEditClip(p, spec, kept.length + added.length + k + 1, usedNames));
                    batch[0].edit_start = r6(it.plan.startFrame / FPS);
                    batch[0].continue = false;
                    added.push(...batch);
                }
            } catch (err) {
                applyBtn.disabled = false;
                H3Dialog.alert(err.message || String(err));
                return;
            }
            if (kept.length + added.length > H3.MAX_CLIPS) {
                applyBtn.disabled = false;
                H3Dialog.alert(_t("plan.fs_auto_too_many", { count: kept.length + added.length, max: H3.MAX_CLIPS }));
                return;
            }
            p.clips = kept.concat(added);
            ctx.select(kept.length);
            close();
            ctx.changed(true);
            ctx.toast(_t("plan.fs_auto_done", { scenes: items.length, clips: added.length }));
        };

        const footer = h("div", { class: "fs-auto-foot" },
            summaryBox,
            h("span", { style: "flex:1" }),
            h("button", { onclick: close }, _t("plan.cancel")),
            applyBtn);

        body.append(
            h("div", { class: "fs-auto-sec" }, h("div", { class: "fs-auto-lbl" }, _t("plan.fs_auto_scenes_sec")), stratRow, detectWrap, evenWrap),
            h("div", { class: "fs-auto-sec" }, h("div", { class: "fs-auto-lbl" }, _t("plan.fs_auto_excerpt_sec")), sizeRow, totalWrap, clipsWrap, durWrap, alignCb),
            h("div", { class: "fs-auto-sec" }, h("div", { class: "fs-auto-lbl" }, _t("plan.fs_auto_preview_sec")), listBox),
            footer);

        loadScenes();
    }

    // -----------------------------------------------------------------------------------------
    // Per-clip "Intervalle vidéo source" card in the clip editor (replaces/complements Settings)
    // -----------------------------------------------------------------------------------------
    function renderClipCard(c, n, ctx) {
        const p = ctx.plan;
        if (!p || !p.edit_video) return null;
        const legal = H3.framesLegal(p);
        const slices = legal ? H3.editSlices(p) : [];
        const sl = legal ? slices[n - 1] : null;
        const isEdited = !!sl;
        const isPureGen = c.edit === false || (!isEdited && legal);
        const locked = ctx.isLocked(n - 1);

        const card = h("div", { class: "card ev-clip-card", id: "editVideoCard" });

        // Mode toggle: Edits source video vs Pure generated clip (no <Video 1>)
        const modeBar = h("div", { class: "ev-mode-row" },
            h("label", { class: `ev-pill${!isPureGen ? " on" : ""}` },
                h("input", {
                    type: "radio", name: `evmode_${n}`, checked: !isPureGen, disabled: locked || null,
                    onchange: () => {
                        delete c.edit;
                        if (p.edit_video && p.edit_video.end !== undefined && p.edit_video.end !== null) c.edit = true;
                        ctx.changed(true);
                    },
                }),
                "🎞 " + _t("plan.ev_clip_edits")),
            h("label", { class: `ev-pill${isPureGen ? " on" : ""}` },
                h("input", {
                    type: "radio", name: `evmode_${n}`, checked: isPureGen, disabled: locked || null,
                    onchange: () => {
                        c.edit = false;
                        delete c.edit_start;
                        if (/<Video \d+>/.test(c.description || "")) c.description = "[Shot 1] ";
                        if (/<Video \d+>/.test(c.soundscape || "")) c.soundscape = "";
                        if (/<Video \d+>/.test(c.summary || "")) c.summary = "";
                        ctx.changed(true);
                    },
                }),
                "✨ " + _t("plan.ev_clip_generated")));

        card.append(h("h2", {}, h("span", { class: "grow" }, _t("plan.ev_clip_title")), modeBar));

        if (isPureGen) {
            card.append(h("div", { class: "hint" }, _t("plan.ev_clip_generated_hint")));
            return card;
        }
        if (!legal || !sl) {
            card.append(h("div", { class: "hint" }, _t("plan.timing_unavailable_while_a_length_is")));
            return card;
        }

        // Source range readout + start time input + "Suite du clip précédent" reset button
        const hasExplicit = typeof c.edit_start === "number" && Number.isFinite(c.edit_start);
        const prevEdited = slices.slice(0, n - 1).filter(Boolean).pop() || null;
        const isJump = prevEdited ? sl.vis_start !== prevEdited.vis_end : false;

        const startInput = h("input", {
            type: "number", step: (1 / FPS).toFixed(4), min: 0,
            value: Number((sl.vis_start / FPS).toFixed(3)),
            disabled: locked || null,
            style: "width:96px",
            onchange: (e) => {
                const v = Math.max(0, Math.round((+e.target.value || 0) * FPS) / FPS);
                const newF = Math.round(v * FPS);
                c.edit_start = r6(v);
                // Auto-switch continue to false on jump (user stays free to re-check continue = true!)
                if (n > 1 && prevEdited && newF !== prevEdited.vis_end && c.continue) {
                    ctx.setContinue(c, false, n);
                }
                ctx.changed(true);
            },
        });

        const followBtn = hasExplicit ? h("button", {
            class: "small",
            disabled: locked || null,
            title: _t("plan.ev_follow_prev_title"),
            onclick: () => {
                delete c.edit_start;
                if (p.edit_video && p.edit_video.end !== undefined && p.edit_video.end !== null) c.edit = true;
                ctx.changed(true);
            },
        }, _t("plan.ev_follow_prev")) : null;

        const badge = h("span", { class: `ev-status-tag${isJump ? " jump" : ""}` },
            isJump ? _t("plan.ev_tag_jump") : (n === 1 || !prevEdited ? _t("plan.ev_tag_start") : _t("plan.ev_tag_follows")));

        card.append(h("div", { class: "tk-inline ev-clip-row" },
            h("span", {}, _t("plan.ev_start_label")),
            startInput,
            h("span", {}, "→ ", h("b", {}, fmtT(sl.vis_end)), ` (${(sl.shown / FPS).toFixed(2)}s)`),
            badge,
            followBtn));

        // Non-blocking hint if user manually re-enabled continue = true across a non-contiguous jump
        if (isJump && c.continue) {
            card.append(h("div", { class: "hint ev-jump-cont-note" }, _t("plan.ev_jump_continue_hint")));
        }
        return card;
    }

    return { render, renderClipCard, previewCuts, planRightResize, planLeftResize, makeEditClips, planAutoSceneInterval, UI };
})();
if (typeof module !== "undefined") module.exports = H3Filmstrip;
