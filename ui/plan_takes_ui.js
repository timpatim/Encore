// ---------------------------------------------------------------------------------------------
// Encore - "Takes" tab: the takes of every clip, one band per branch, as a dependency graph.
// Encore's server holds the takes and drives ComfyUI: this tab only asks it (see useStudio).
// ---------------------------------------------------------------------------------------------
(() => {
    const COLW = 196, CARD_H = 158, TOP = 54, LEFT = 16, LABELS_H = 46;
    const T = {
        takes: {}, fileSelection: {}, pick: {}, fingerprints: null, resolved: null, soundOnHover: false, loading: false,
        server: null, settings: null, jobs: [], previewInfo: {}, planFile: null, socketOpen: false, error: null,
        studio: null, seenDone: new Set(),          // studio: Encore's API, given by useStudio()
    };
    const ed = () => window.H3Editor;
    // the plan of the selected twig (Encore), else the plan in the editor
    const plan = () => (T.studio && T.studio.twig && T.studio.twig() && T.studio.twig().plan) || ed().state.plan;
    const $ = (id) => document.getElementById(id);
    function h(tag, attrs = {}, ...kids) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === undefined || v === null || v === false) continue;
            if (k === "class") node.className = v;
            else if (k === "style") node.style.cssText = v;
            else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) node.append(kid instanceof Node ? kid : String(kid));
        return node;
    }
    const toast = (t) => ed().toast(t);
    function when(seconds) {
        if (!seconds) return "";
        const d = new Date(seconds * 1000), p = (n) => String(n).padStart(2, "0");
        return `${p(d.getDate())}/${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`;
    }
    const rescan = () => serverScan();


    async function recompute() {
        T.fingerprints = plan() ? {} : null;     // (no fingerprints any more: kept as "the takes can be shown")
        T.resolved = plan() ? resolveWith(T.pick) : null;
        renderTakes();
    }

    // the take before a take in time: the one it continues, or the one it was timed after (new scene)
    // 0.54.2: a take whose take before was deleted (a new scene: the takes that continue one go with it) has none
    function predOf(r) {
        const p = (r && ((r.studio && r.studio.predecessor) || r.parent)) || null;
        return p && knownIds().has(p) ? p : null;
    }
    function knownIds() {
        const jobs = T.jobs || [];
        if (T.idsOf !== T.takes || T.idsJobs !== jobs || T.idsJobsLen !== jobs.length) {
            const ids = new Set();
            for (const list of Object.values(T.takes || {})) for (const r of list) ids.add(r.id);
            for (const j of jobs) if (j.take_id) ids.add(j.take_id);
            Object.assign(T, { ids, idsOf: T.takes, idsJobs: jobs, idsJobsLen: jobs.length });
        }
        return T.ids;
    }
    // a take can come right after prevId: made after it, or a new scene (✂) that starts there at the same moment
    // (the server lists them: T.fits)
    // 0.49: the take of a branch's master line for a clip (generations waiting included), the oldest one
    function lineTakeOf(branch, index) {
        const own = (T.takes[index] || []).filter((x) => branchOfRecord(x) === branch && x.studio && x.studio.line)
            .sort((a, b) => (a.saved_at || 0) - (b.saved_at || 0));
        if (own.length) return own[0].id;
        const j = T.jobs.find((x) => x.kind === "clip" && Number(x.clip) === Number(index) && (x.branch || defBranch()) === branch && x.record
            && x.record.studio && x.record.studio.line && ["queued", "running"].includes(x.status));
        return j ? j.take_id : null;
    }
    function inBranch(r, branch) { return !!r && branchOfRecord(r) === branch; }
    function linkOk(r, prevId) { return !!r && (predOf(r) === prevId || ((T.fits || {})[r.id] || []).includes(prevId)); }
    // the take before a take in the twig shown: a new scene hangs on the take selected before it when it fits there
    function effPred(r, index) {
        const sel = T.resolved && T.resolved[index - 1] && T.resolved[index - 1].chosen;
        return sel && sel !== predOf(r) && linkOk(r, sel) ? sel : predOf(r);
    }
    // chantier A: a take never becomes invalid. The selection is a twig (a chain of predecessors from clip 1) in
    // one branch; a take is "ok" when it follows the take chosen for the clip before, "other" otherwise.
    function twigResolve(sel, branch) {
        const bySaved = (a, b) => (a.saved_at || 0) - (b.saved_at || 0);
        let active = branch || null;
        if (!active && sel && sel[1]) active = branchOfRecord(recordOf(1, sel[1]));
        if (!active) {
            const c1 = [...(T.takes[1] || [])].sort(bySaved).pop();
            const any = Object.values(T.takes || {}).flat()[0];
            active = c1 ? branchOfRecord(c1) : any ? branchOfRecord(any) : defBranch();
        }
        const out = { branch: active };
        const last = Math.max(0, (plan()?.clips || []).length, ...Object.keys(T.takes || {}).map(Number));
        let prev = null, broken = false;
        for (let i = 1; i <= last; i++) {
            const states = {};
            for (const r of [...(T.takes[i] || [])].sort(bySaved)) {
                if (!inBranch(r, active)) states[r.id] = ["other", _t("takes.other_branch")];
                else if (i > 1 && !linkOk(r, prev)) states[r.id] = ["other", _t("takes.built_on_another_take_of_the")];
                else states[r.id] = ["ok", ""];
            }
            // a generation still waiting can be in the selection too (its take id is known at launch)
            for (const j of T.jobs) {
                if (j.kind !== "clip" || Number(j.clip) !== i || !j.record || !["queued", "running"].includes(j.status)) continue;
                states[j.take_id] = inBranch(j.record, active) && (i === 1 || linkOk(j.record, prev)) ? ["ok", ""] : ["other", ""];
            }
            const want = sel && sel[i];
            // 0.53.9: after a gap (a clip without a take chosen), the selection goes on at a new scene made alone
            const resumes = broken && i > 1 && !!want && !predOf(recordOf(i, want));
            const chosen = (!broken || resumes) && want && states[want] && states[want][0] === "ok" ? want : null;
            broken = !chosen;
            out[i] = { chosen, takes: states };
            prev = chosen;
        }
        return out;
    }
    function resolveWith(pick) {
        const resolve = (sel, branch) => twigResolve(sel, branch);
        const res = resolve(pick, T.pickBranch);
        if (!res.branch || !isFolded(res.branch)) return res;
        // a folded branch never holds the selection: it goes to the first twig of the first unfolded branch
        const target = (branchesList().find((b) => !isFolded(b.id)) || {}).id || null;
        if (!target) return res;
        const first = firstTwig(target);
        T.pickBranch = target;
        T.pick = first;
        if (T.fileSelection) setTimeout(studioSaveSelection, 0);   // once T.resolved holds the new result
        return resolve(first, target);
    }
    // the first twig of a branch: the top line of its tree (its master line, then the oldest take that follows)
    function firstTwig(branch) {
        const pick = {};
        const last = Math.max(0, (plan()?.clips || []).length, ...Object.keys(T.takes || {}).map(Number));
        for (let i = 1; i <= last; i++) {
            const states = twigResolve(pick, branch)[i]?.takes || {};
            const ok = Object.keys(states).filter((id) => states[id][0] === "ok");
            if (!ok.length) continue;          // 0.53.9: a gap; the twig goes on at a new scene made alone
            const rank = (id) => { const r = recordOf(i, id); return r && r.studio && r.studio.line ? -1 : r && r.saved_at ? r.saved_at : Infinity; };
            pick[i] = ok.sort((a, b) => rank(a) - rank(b))[0];
        }
        return pick;
    }
    const unusable = (state) => state === "stale" || state === "invalid";
    function chosenMap() {
        const out = {};
        if (!T.resolved) return out;
        for (const [i, v] of Object.entries(T.resolved)) if (v.chosen) out[+i] = v.chosen;
        return out;
    }

    // ------------------------------------------------------------------ choosing
    function recordOf(index, id) {
        return (T.takes[index] || []).find((r) => r.id === id)
            || ((T.jobs.find((j) => j.kind === "clip" && Number(j.clip) === Number(index) && j.take_id === id) || {}).record);
    }
    function recordAny(id) { for (const list of Object.values(T.takes)) for (const r of list) if (r.id === id) return r; return null; }
    const hasPreview = (id) => !!T.previewInfo[id];
    function choose(index, id, quiet, inBand) {
        const state = T.resolved?.[index]?.takes?.[id];
        if (!state) return;
        let pick = chosenMap();
        const b = inBand || branchOfRecord(recordOf(index, id));
        if (b !== T.resolved?.branch) pick = {};
        T.pickBranch = b;
        pick[index] = id;
        // the twig through this take: its predecessors, and after it the takes chosen that still follow it
        let i = index, record = recordOf(index, id);
        while (i > 1 && record && predOf(record)) {
            // a new scene that fits after the take already chosen before it keeps that one (and what is before it)
            if (pick[i - 1] && pick[i - 1] !== predOf(record) && linkOk(record, pick[i - 1])) break;
            pick[i - 1] = predOf(record);
            record = recordOf(i - 1, pick[i - 1]);
            i--;
        }
        for (let k = index + 1; pick[k]; k++) {
            const r = recordOf(k, pick[k]);
            if (!linkOk(r, pick[k - 1])) { for (let m = k; pick[m]; m++) delete pick[m]; break; }
        }
        T.pick = pick;
        T.resolved = resolveWith(T.pick);
        studioSaveSelection();
        renderTakes();
    }


    // ------------------------------------------------------------------ video helpers
    async function previewUrl(id) {
        const p = T.previewInfo[id];
        return p ? T.server.viewUrl(`${p.subfolder}/${p.filename}`, p.type || "output") + `&v=${Math.round((recordAny(id)?.saved_at || 0) * 1000)}` : null;
    }
    // thumbnails survive a redraw of the tab (choosing a take, switching branch…): the same <video>
    // element is moved into the new card instead of loading the file again (no flicker)
    // 0.53.1: one <video> per card: a take (or a segment) shown twice in a drawing (a branch and the copy that takes it
    // over) gets a second one; a <video> can only be at one place, the first card was left black
    function thumbVideo(key, make) {
        if (!T.thumbs) T.thumbs = new Map();
        if (!T.thumbRound) T.thumbRound = new Set();
        let k = key, n = 2;
        while (T.thumbRound.has(k)) k = `${key}#${n++}`;
        T.thumbRound.add(k);
        let v = T.thumbs.get(k);
        if (!v) { v = make(k); T.thumbs.set(k, v); }
        return v;
    }
    async function attachThumb(video, id) {
        const url = await previewUrl(id);
        if (!url) return;
        const record = recordAny(id);
        if (record) keepInSpan(video, spanOf(record.clip, record));
        video.src = url;
        video.addEventListener("loadeddata", () => { if (video.paused) restSpan(video); }, { once: true });
    }
    // 0.56: what of a take's file goes into the assembled video (the « short version »): after its context (the end of
    // the clip it continues, made again) and before its tail (Geiru drop: frames generated after its planned end)
    function spanOf(index, record) {
        const st = (record && record.studio) || {};
        const frames = Number(record && record.frames) || 0;
        const ctx = Math.max(0, Math.min(Number(st.context) || 0, frames));     // 0.64: 0 for a new scene
        return { context: ctx, frames, tail: Number(st.tail) || 0, start: ctx / FPS, end: frames / FPS };
    }
    const FPS = 24;
    // 0.57: the parts of a take from its record alone (a take of another project: no plan at hand)
    function recordSpan(record) { return spanOf(0, record); }
    // the video loops inside span (start..end) while it plays; span null: the whole file
    function keepInSpan(video, span) {
        video.__span = span && span.end > span.start ? span : null;
        if (video.__kept) return;
        video.__kept = true;
        const check = () => {
            const sp = video.__span;
            if (!sp || video.paused) return;
            if (video.currentTime >= sp.end - 0.25 / FPS || video.currentTime < sp.start - 0.02) video.currentTime = sp.start;
        };
        video.addEventListener("timeupdate", check);
        if (video.requestVideoFrameCallback) { const f = () => { check(); video.requestVideoFrameCallback(f); }; video.requestVideoFrameCallback(f); }
    }
    function restSpan(video) {
        const sp = video.__span;
        video.currentTime = sp ? sp.start + Math.min(0.5, (sp.end - sp.start) / 3) : Math.min(0.5, (video.duration || 1) / 3);
    }
    const spanStart = (video) => (video.__span ? video.__span.start : 0);

    // 0.56: the player of the viewer: its own controls; the short version (what goes into the assembly) or the long one
    // (the whole file: context, the planned part, the tail), its parts marked on the bar
    function spanPlayer(video, record, index, given) {
        const span = given || spanOf(index, record);
        const hasLong = span.context > 0 || span.tail > 0;
        let long = false, alive = true, raf = 0;
        video.controls = false;
        keepInSpan(video, span);
        const total = () => Math.max((span.frames + span.tail) / FPS, 0.01);
        const range = () => (long ? [0, total()] : [span.start, span.end]);
        const play = h("button", { class: "small tk-cmp-play tk-span-play", title: _t("takes.span_play") }, "⏸");
        const mute = h("button", { class: "small tk-span-mute", title: _t("takes.span_mute") }, "🔊");
        const zones = h("div", { class: "tk-span-zones" });
        const seek = h("input", { type: "range", class: "tk-cmp-seek tk-span-seek", min: 0, max: 1000, value: 0 });
        const time = h("span", { class: "hint tk-cmp-time tk-span-time" }, "");
        const full = h("button", { class: "small tk-span-full", title: _t("takes.span_fullscreen") }, "⛶");
        const controls = h("div", { class: "tk-inline tk-span-controls" }, play, mute, h("div", { class: "tk-span-track" }, zones, seek), time, full);
        const zoneOf = (t) => {
            const f = t * FPS;
            if (f < span.context) return "context";
            if (f < span.frames) return "edit";
            return "tail";
        };
        const drawZones = () => {
            zones.innerHTML = "";
            if (!long) { zones.append(h("i", { class: "tk-zone-edit", style: "left:0;width:100%" })); return; }
            const T0 = span.frames + span.tail || 1;
            const part = (cls, a, b, label) => { if (b > a) zones.append(h("i", { class: cls, style: `left:${100 * a / T0}%;width:${100 * (b - a) / T0}%`, title: label })); };
            part("tk-zone-context", 0, span.context, _t("takes.span_zone_context"));
            part("tk-zone-edit", span.context, span.frames, _t("takes.span_zone_edit"));
            part("tk-zone-tail", span.frames, span.frames + span.tail, _t("takes.span_zone_tail"));
        };
        const tick = () => {
            if (!alive) return;
            const [a, b] = range();
            const t = video.currentTime || 0;
            if (!seek.matches(":active")) seek.value = String(Math.round(Math.max(0, Math.min(1, (t - a) / (b - a))) * 1000));
            time.textContent = long ? `${t.toFixed(2)} / ${(b - a).toFixed(2)} s · ${_t("takes.span_zone_" + zoneOf(t))}`
                : `${Math.max(0, t - a).toFixed(2)} / ${(b - a).toFixed(2)} s`;
            play.textContent = video.paused ? "▶" : "⏸";
            mute.textContent = video.muted ? "🔇" : "🔊";
            raf = requestAnimationFrame(tick);
        };
        play.onclick = () => (video.paused ? video.play().catch(() => {}) : video.pause());
        mute.onclick = () => { video.muted = !video.muted; };
        full.onclick = () => { const el = controls.closest(".tk-span-view") || video; (el.requestFullscreen ? el.requestFullscreen() : Promise.reject()).catch(() => {}); };
        seek.oninput = () => { const [a, b] = range(); video.currentTime = a + Number(seek.value) / 1000 * (b - a); };
        video.addEventListener("loadeddata", () => { if (video.currentTime < span.start) video.currentTime = span.start; }, { once: true });
        let onLong = null;
        const button = hasLong ? h("button", { class: "small tk-span-long", title: _t("takes.span_long_title") }, _t("takes.span_long")) : null;
        const setLong = (on) => {
            long = !!on;
            keepInSpan(video, long ? null : span);
            if (button) button.classList.toggle("active", long);
            if (!long && (video.currentTime < span.start || video.currentTime > span.end)) video.currentTime = span.start;
            drawZones();
            if (onLong) onLong(long);
        };
        if (button) button.onclick = () => setLong(!long);
        drawZones();
        raf = requestAnimationFrame(tick);
        return { controls, button, span, setLong, isLong: () => long, onLong: (f) => { onLong = f; },
            stop: () => { alive = false; cancelAnimationFrame(raf); } };
    }
    function modelsText(m, record) {
        const loras = (m.loras || []).map((l) => `${l.name.replace(/\.safetensors$/, "")} (${l.strength})`).join(", ") || _t("takes.none");
        return _t("takes.lora_steps", { width: record.width, height: record.height, v2: m.unet_name || "?", loras, v4: m.sampler_name || "?", v5: m.scheduler || "?", v6: m.steps ?? "?" });
    }
    function openViewer(index, id, z) {
        const clip = plan().clips[index - 1];
        const record = recordOf(index, id) || {};
        const state = T.resolved?.[index]?.takes?.[id] || ["?", ""];
        const video = h("video", { autoplay: true, loop: true, style: "width:100%;max-height:62vh;background:#000;border-radius:6px" });
        previewUrl(id).then((url) => { if (url) video.src = url; });
        const labels = { ok: _t("takes.usable"), other: _t("takes.built_on_another_take_of_the"), stale: _t("takes.out_of_date"), invalid: _t("takes.invalidated") };
        const sp = spanPlayer(video, record, index);
        const cmp = compareView(index, record, video, sp);
        const plain = cmp ? null : h("div", { class: "tk-span-view" }, video, sp.controls);
        const close = () => { video.pause(); sp.stop(); if (cmp) cmp.stop(); overlay.remove(); document.removeEventListener("keydown", onKey); };
        const onKey = (e) => { if (e.key === "Escape") close(); };
        const overlay = h("div", { class: "tk-modal", style: z ? `z-index:${z}` : null, onclick: (e) => { if (e.target === overlay) close(); } },
            h("div", { class: `tk-box${cmp ? " tk-cmp-box" : ""}` },
                h("div", { class: "tk-box-head" },
                    h("b", {}, _t("takes.clip", { index, name: clip.name })),
                    h("span", { class: "hint" }, _t("takes.take_seed", { id, seed: record.seed, v2: when(record.saved_at), v3: labels[state[0]] || state[0], v4: state[1] ? " — " + state[1] : "" })),
                    h("span", { style: "flex:1" }),
                    cmp ? cmp.modes : null,
                    facesSheet(id) ? h("button", { class: "small tk-faces-cmp", title: _t("faces.compare_button_title"),
                        onclick: () => openFacesCompare(index, record, (z || 0) + 1) }, _t("faces.compare_button")) : null,
                    sp.button,
                    h("button", { class: "primary", disabled: unusable(state[0]) || T.resolved?.[index]?.chosen === id,
                        onclick: () => { choose(index, id); close(); } }, _t("takes.choose_this_take")),
                    h("button", { onclick: close }, _t("takes.close"))),
                record.studio && record.studio.models ? h("div", { class: "hint tk-models" }, modelsText(record.studio.models, record)) : null,
                hasPreview(id) ? (cmp ? cmp.view : plain) : h("div", { class: "empty" }, _t("takes.no_preview_for_this_take"))));
        document.body.append(overlay);
        document.addEventListener("keydown", onKey);
    }

    // 0.55.1: an edit take beside its original passage: « edited » alone, side by side, or a curtain to drag. The
    // passage is the take's own (the segment's start + where the take stood, lead-in included), made by the server at
    // the take's size and framing (resources/compare); the edited video leads, the original follows it (no sound).
    // 0.61: also a take beside its version with the faces refined (src: {url of the take, labels « faces.compare_* »});
    // there the take follows the refined version, long version included
    const CMP_MODES = ["edited", "side", "curtain"];
    function compareView(index, record, video, sp, src) {
        const frames = Number(record.frames) || 0, w = Number(record.width) || 0, hgt = Number(record.height) || 0;
        let file = null, start = 0, end = 0;
        if (!src) {
            const p = withSegment(branchPlan(branchOfRecord(record) || defBranch()), branchOfRecord(record) || defBranch());
            const ev = H3.editVideo(p);
            const media = window.H3Editor && H3Editor.media;
            file = ev && media && media.startVideoFile ? media.startVideoFile() : null;
            const st = record.studio || {};
            const raw = st.raw_start;
            if (!file || raw === undefined || raw === null || !frames || !w || !hgt || !hasPreview(record.id)) return null;
            const pclip = st.portion && st.portion.clip;
            if (pclip && pclip.edit === false) return null;
            const slice = H3.editSlice(p, index);
            const hasOwnSlice = Array.isArray(st.edit_slice) && st.edit_slice.length >= 2;
            const hasOwnStart = pclip && typeof pclip.edit_start === "number" && Number.isFinite(pclip.edit_start);
            if (!hasOwnSlice && !hasOwnStart && !slice) return null;          // a clip that does not edit the video
            if (hasOwnSlice) start = Number(st.edit_slice[0]);
            else if (hasOwnStart) start = Math.max(0, H3.pyRound(pclip.edit_start * FPS) - Number(st.context || 0));
            else start = Number(slice[0]);
            end = start + frames;
        } else if (!w || !hgt) return null;
        const L = (key, o) => _t((src ? "faces." : "takes.") + key, o);
        let mode = "edited";
        try { mode = CMP_MODES.includes(localStorage.getItem("encore.compareMode")) ? localStorage.getItem("encore.compareMode") : "edited"; } catch (_) { /* default */ }
        let split = 50, alive = true, raf = 0;
        const orig = h("video", { muted: true, loop: true, playsinline: true, preload: "auto", class: "tk-cmp-orig" });
        orig.muted = true;
        const wait = h("div", { class: "tk-cmp-wait hint" }, L("compare_preparing"));
        const origBox = h("div", { class: "tk-cmp-pane tk-cmp-left" }, orig, wait, h("span", { class: "tk-cmp-tag" }, L("compare_original")));
        const editBox = h("div", { class: "tk-cmp-pane tk-cmp-right" }, video, h("span", { class: "tk-cmp-tag" }, L("compare_tag_edited")));
        const bar = h("div", { class: "tk-cmp-bar", title: L("compare_drag") }, h("i", {}));
        const controls = sp.controls;
        controls.classList.add("tk-cmp-controls");
        const stage = h("div", { class: "tk-cmp-stage" }, origBox, editBox, bar);
        const view = h("div", { class: "tk-cmp tk-span-view" }, stage, controls);
        video.removeAttribute("style");
        video.classList.add("tk-cmp-edit");
        const setSplit = (x) => { split = Math.max(0, Math.min(100, x)); stage.style.setProperty("--split", split + "%"); };
        const apply = () => {
            view.dataset.mode = mode;
            const ratio = (mode === "side" ? 2 * w : w) / hgt;
            stage.style.aspectRatio = String(ratio);
            stage.style.width = `min(100%, calc(70vh * ${ratio.toFixed(4)}))`;
            for (const b of modes.querySelectorAll("button")) { b.classList.toggle("active", b.dataset.mode === mode); b.disabled = (!src && sp.isLong()) || null; }
            if (!sp.isLong()) try { localStorage.setItem("encore.compareMode", mode); } catch (_) { /* per viewer only */ }
            if (mode !== "edited" && orig.dataset.state === "ready") follow(true);
        };
        const modes = h("span", { class: "tk-cmp-modes" }, CMP_MODES.map((m) => h("button", { class: "small", "data-mode": m,
            title: L("compare_" + m + "_title"), onclick: () => { mode = m; apply(); } }, L("compare_" + m))));
        // the long version: the edited video alone (the original passage covers the planned part only)
        let before = null;
        if (!src) sp.onLong((on) => {
            if (on) { before = mode; mode = "edited"; } else if (before) { mode = before; before = null; }
            apply();
        });
        // the original follows the edited one (play, pause, seek, loop)
        const follow = (hard) => {
            if (orig.dataset.state !== "ready" || mode === "edited") { if (!orig.paused) orig.pause(); return; }
            const t = Math.min(video.currentTime, (orig.duration || video.currentTime) - 0.001);
            if (hard || Math.abs(orig.currentTime - t) > 0.06) orig.currentTime = Math.max(0, t);
            if (video.paused && !orig.paused) orig.pause();
            if (!video.paused && orig.paused) orig.play().catch(() => {});
        };
        const tick = () => {
            if (!alive) return;
            follow(false);
            raf = requestAnimationFrame(tick);
        };
        for (const ev2 of ["seeked", "play", "pause"]) video.addEventListener(ev2, () => follow(true));
        const toggle = () => (video.paused ? video.play().catch(() => {}) : video.pause());
        stage.addEventListener("click", (e) => { if (mode === "curtain" && e.target !== bar && !bar.contains(e.target)) toggle(); });
        bar.addEventListener("pointerdown", (e) => {
            e.preventDefault(); bar.setPointerCapture(e.pointerId);
            const move = (m) => { const r = stage.getBoundingClientRect(); setSplit((m.clientX - r.left) / r.width * 100); };
            const up = () => { bar.removeEventListener("pointermove", move); bar.removeEventListener("pointerup", up); };
            bar.addEventListener("pointermove", move); bar.addEventListener("pointerup", up);
        });
        // the original passage: made once by the server, then kept (0.61: the take itself, as it is)
        if (src) {
            orig.addEventListener("loadeddata", () => { orig.dataset.state = "ready"; wait.remove(); follow(true); }, { once: true });
            orig.addEventListener("error", () => { wait.textContent = L("compare_failed", { error: "?" }); }, { once: true });
            orig.src = src.url;
        } else (async () => {
            let asked = false;
            for (;;) {
                if (!alive) return;
                let st;
                try {
                    st = await T.studio.compareSegment(file, start, end, w, hgt);
                    if (st.state === "none" && !asked) { asked = true; st = await T.studio.compareSegment(file, start, end, w, hgt, "POST"); }
                } catch (err) { wait.textContent = L("compare_failed", { error: err.message }); return; }
                if (st.state === "done") {
                    orig.addEventListener("loadeddata", () => { orig.dataset.state = "ready"; wait.remove(); follow(true); }, { once: true });
                    orig.src = T.studio.viewUrl(st.path);
                    return;
                }
                if (st.state !== "running") { wait.textContent = L("compare_failed", { error: st.error || st.state }); return; }
                wait.textContent = L("compare_preparing") + (st.progress ? ` ${Math.round(st.progress * 100)} %` : "");
                await new Promise((r) => setTimeout(r, 500));
            }
        })();
        setSplit(50);
        apply();
        raf = requestAnimationFrame(tick);
        return { view, modes, stop: () => { alive = false; cancelAnimationFrame(raf); orig.pause(); orig.removeAttribute("src"); }, passage: { file, start, end, w, h: hgt } };
    }

    // ------------------------------------------------------------------ takes and settings from Encore




    function loadSettings() { T.settings = T.studio.settings(); T.settingsProject = plan().project; }

    async function serverScan() {
        T.loading = true;
        T.error = null;
        renderTakes();
        try {
            if (!T.settings || T.settingsProject !== plan().project) loadSettings();
            const listing = await T.server.takes(T.planFile);
            if (listing.twig && T.studio.setTwig) T.studio.setTwig(listing.twig);
            T.fits = listing.fits || {};
            T.masters = listing.masters || {};
            try { T.exports = (await T.studio.exports()).exports || []; } catch (_) { T.exports = T.exports || []; }
            try { T.vsr = await T.studio.vsrState(); } catch (_) { T.vsr = T.vsr || null; }
            try { T.faces = await T.studio.facesState(); } catch (_) { T.faces = T.faces || null; }
            const takes = {}, previews = {}, selection = {};
            for (const clip of listing.clips) {
                takes[clip.index] = clip.takes.map((t) => ({ ...(t.record || {}), id: t.id }));
                for (const t of clip.takes) if (t.preview) previews[t.id] = t.preview;
                if (clip.selected) selection[clip.index] = clip.selected;
            }
            const firstLoad = T.takesProject !== plan().project;
            T.takes = takes;
            T.previewInfo = previews;
            T.fileSelection = selection;
            if (firstLoad) { T.pick = { ...selection }; T.pickBranch = listing.selection_branch || null; T.takesProject = plan().project; }
            // takes produced by finished jobs: drop their ghost and choose them (the newest take is chosen, like in the plugin)
            const fresh = [];
            for (const job of T.jobs) {
                if (job.kind !== "clip" || job.status !== "done") continue;
                const take = (takes[job.clip] || []).find((r) => r.id.endsWith("_" + job.token));
                if (take) { job.realized = take.id; fresh.push(job); }
            }
            T.jobs = T.jobs.filter((j) => !j.realized);
            T.loading = false;
            await recompute();
            for (const job of fresh) choose(job.clip, job.realized, true);
        } catch (e) {
            T.loading = false;
            T.error = e.message;
            renderTakes();
        }
    }

    // --------------------------------------------------------------- generation
    function tokenOf(id) { return String(id).split("_").pop(); }
    function jobsOf(clip) { return T.jobs.filter((j) => j.kind === "clip" && j.clip === clip); }

    // a generation without the launch panel: {after, planFrom, entry, seed, branch, loras, upscaleSettings, editInstruction}
    async function generate(clipIndex, opts = {}) {
        try {
            const job = await T.studio.generate({ clip: clipIndex, after: opts.after || null, plan_from: opts.planFrom || null,
                entry: opts.entry || null, seed: opts.seed ?? null, branch: opts.branch || null, loras: opts.loras ?? null,
                upscale_settings: opts.upscaleSettings || null, edit_instruction: opts.editInstruction ?? null, line: !!opts.line,
                add_to_master: !!opts.addToMaster });
            // 0.59: the clip launched became the master plan's next clip: its line gets the cell
            if (job.master_added && T.studio.masterGrew) T.studio.masterGrew(job.branch, job.master_plan);
            if (job.master_added) toast(_t("takes.added_to_master", { index: clipIndex }));
            if (job.master_error) toast(_t("takes.not_added_to_master", { error: job.master_error }));
            if (!T.jobs.some((j) => j.id === job.id)) T.jobs.push(job);
            studioPollSoon(300);
            renderTakes();
            return job;
        } catch (e) {
            alert(_t("takes.cannot_start_the_generation", { v0: e.message }));
            return null;
        }
    }
    // the generation settings a take was made with (full LoRA stack and upscale), to make another one alike
    function takeSettings(record) {
        const st = (record && record.studio) || {};
        const loras = Array.isArray(st.loras)
            ? st.loras
            : (((st.models && st.models.loras) || []).map((l) => ({ ...l, enabled: true })));
        return { loras, upscaleSettings: st.upscale ? { ...(st.upscale.settings || {}), enabled: true } : { enabled: false } };
    }
    // the launch panel (plan_launch.js): « new take » of a take (fork), or the clip after a take (or clip 1)
    function openLaunch(opts) {
        if (window.H3Launch) window.H3Launch.open({ ...opts, takesState: T });
    }
    function launchFork(index, record) { openLaunch({ mode: "fork", index, record, after: effPred(record, index), branch: branchOfRecord(record) }); }
    function launchNext(index, after, branch) { openLaunch({ mode: "next", index, after, branch }); }

    // 0.53.9: the first clip of the portion an assembly ending with this take holds: back to a gap (a clip without a
    // take before a new scene made alone), as the server builds it (plans.chain)
    function portionStart(index, id) {
        let k = index, cur = id;
        while (k > 1) {
            const r = recordOf(k, cur);
            if (!r) return k;
            let p = effPred(r, k);
            if (!p && !predOf(r)) {
                const sel = T.resolved && T.resolved.branch === branchOfRecord(r) && T.resolved[k - 1] && T.resolved[k - 1].chosen;
                p = sel || lineTakeOf(branchOfRecord(r), k - 1);
            }
            if (!p || !recordOf(k - 1, p)) return k;
            cur = p; k--;
        }
        return 1;
    }
    const assembleLabel = (a, b) => _t("takes.assemble_range", { a, b });
    // the chosen clips as runs: « 1 → 2 ⋯ 5 → 6 » (⋯: a gap)
    function chainLabel(indices) {
        const out = [];
        let prev = null;
        for (const i of [...indices].sort((a, b) => a - b)) {
            if (prev !== null) out.push(i === prev + 1 ? " → " : " ⋯ ");
            out.push(String(i)); prev = i;
        }
        return out.join("");
    }
    async function assemble(leafClip, leafId) {
        try {
            await T.studio.savePlan();
            const job = await T.studio.assemble(leafClip, leafId);
            if (!T.jobs.some((j) => j.id === job.id)) T.jobs.push(job);
            toast(_t("takes.assembly_added", { index: leafClip }));
            studioPollSoon(300);
            renderTakes();
        } catch (e) {
            alert(_t("takes.cannot_start_the_assembly", { v0: e.message }));
        }
    }

    // ◎ : the generation running in this project, brought to the middle of the view (its branch unfolded)
    function runningClip() { return T.jobs.find((j) => j.kind === "clip" && j.status === "running") || null; }
    function centreOnRunning() {
        const job = runningClip();
        if (!job) return;
        const branch = job.branch || defBranch();
        if (isFolded(branch)) setFolded(branch, false);
        const node = T.graph && T.graph.byKey["g:" + job.id];
        const parts = viewParts();
        if (!node || !parts) return;
        const { vp } = parts, z = T.zoom.z;
        vp.scrollLeft = (node.x + COLW / 2) * z - vp.clientWidth / 2;
        vp.scrollTop = (node.y + CARD_H / 2) * z - vp.clientHeight / 2;
        T.zoom.sx = vp.scrollLeft; T.zoom.sy = vp.scrollTop;
        stickPanes(); mapFrame();
        const card = document.querySelector(`#takesView [data-job="${CSS.escape(job.id)}"]`);
        if (card) { card.classList.remove("tk-flash"); void card.offsetWidth; card.classList.add("tk-flash"); }
    }

    // --------------------------------------------------------------- progress
    function updateGhost(job) {
        const node = document.querySelector(`[data-job="${job.id}"]`);
        if (!node && job.kind === "assemble") {   // side pane folded: only the label of the top bar changes
            const a = document.getElementById("tkAssembleState");
            if (a && job.status === "running") a.textContent = _t("takes.assembly_state", { state: ghostLabel(job) });
            return;
        }
        if (!node) { renderTakes(); return; }
        if (job.preview) {             // live preview sent by ComfyUI during sampling
            const el = node.querySelector(".tk-live");
            if (!el || el.dataset.kind !== liveKind(job)) { renderTakes(); return; }
            refreshLive(el, job);
        }
        if (T.live && T.live.job.id === job.id) {
            const el = T.live.box.querySelector(".tk-live");
            if (job.preview && (!el || el.dataset.kind !== liveKind(job))) el ? el.replaceWith(liveElement(job, true)) : T.live.box.append(liveElement(job, true));
            else if (el) refreshLive(el, job);
            T.live.label.textContent = ` ${ghostLabel(job)}`;
        }
        const bar = node.querySelector(".tk-progress i");
        const label = node.querySelector(".tk-ghost-label");
        if (bar && job.progress) bar.style.width = `${Math.round(100 * job.progress.value / Math.max(1, job.progress.max))}%`;
        if (label) label.textContent = ghostLabel(job);
        if (job.kind === "assemble") { const a = document.getElementById("tkAssembleState"); if (a && job.status === "running") a.textContent = _t("takes.assembly_state", { state: ghostLabel(job) }); }
    }
    // live preview: a picture, or a short video (KJNodes, animated, maybe with sound)
    const liveKind = (job) => (String(job.previewMime || "").startsWith("video/") ? "video" : "img");
    function liveElement(job, big) {
        const kind = liveKind(job), src = T.studio.previewUrl(job.id, job.preview);
        const el = kind === "video"
            ? h("video", { class: "tk-live", src, autoplay: true, loop: true, muted: true, playsinline: true, controls: big || null })
            : h("img", { class: "tk-live", src });
        if (kind === "video") { el.muted = !big; el.play().catch(() => { el.muted = true; el.play().catch(() => {}); }); }
        el.dataset.kind = kind;
        el.dataset.seq = String(job.preview);
        if (big) el.style.cssText = "width:100%;max-height:62vh;background:#000;border-radius:6px;object-fit:contain";
        return el;
    }
    function refreshLive(el, job) {
        if (el.dataset.seq === String(job.preview)) return;
        el.dataset.seq = String(job.preview);
        el.src = T.studio.previewUrl(job.id, job.preview);
        if (el.tagName === "VIDEO") el.play().catch(() => {});
    }
    function openLive(job) {
        const close = () => { overlay.remove(); document.removeEventListener("keydown", onKey); T.live = null; };
        const onKey = (e) => { if (e.key === "Escape") close(); };
        const label = h("span", { class: "hint" }, ` ${ghostLabel(job)}`);
        const box = h("div", {}, liveElement(job, true));
        const overlay = h("div", { class: "tk-modal", onclick: (e) => { if (e.target === overlay) close(); } },
            h("div", { class: "tk-box" },
                h("div", { class: "tk-box-head" }, h("b", {}, _t("takes.clip_generating", { clip: job.clip })), label,
                    h("span", { style: "flex:1" }), h("button", { onclick: close }, _t("takes.close"))),
                box, h("div", { class: "hint", style: "margin-top:6px" }, _t("takes.preview_sent_by_comfyui_at_each"))));
        document.body.append(overlay);
        document.addEventListener("keydown", onKey);
        T.live = { job, box, label };
    }
    function duration(sec) {
        sec = Math.max(0, Math.round(sec));
        if (sec < 60) return `${sec} s`;
        const m = Math.floor(sec / 60), r = sec % 60;
        if (m < 60) return `${m} min${r ? " " + String(r).padStart(2, "0") : ""}`;
        return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
    }
    // length of a clip, from its number of frames (24 per second)
    function clipLength(frames) {
        if (!frames) return "";
        const sec = frames / 24;
        return sec < 60 ? `${sec.toFixed(1).replace(".", H3I18n.decimal())} s` : `${Math.floor(sec / 60)} min ${String(Math.round(sec % 60)).padStart(2, "0")}`;
    }
    function ghostLabel(job) {
        if (job.status === "queued" && job.suspended) return _t("takes.suspended_queue_manager");
        if (job.status === "queued" && !job.dispatched && T.queuePaused) return _t("takes.queue_paused");
        if (job.status === "queued" && job.comfy_ahead) return _t("takes.waits_behind_comfy", { n: job.comfy_ahead });
        if (job.status === "queued" && job.start_in != null && job.at_least) return _t("takes.waiting") + _t("takes.start_at_least", { v0: duration(job.start_in) });
        if (job.status === "queued") return _t("takes.waiting") + (job.start_in == null ? "" : job.start_in < 5 ? _t("takes.starting_soon") : _t("takes.start_2", { v0: duration(job.start_in) }));
        if (job.status === "error") return "✖ " + (job.error || _t("takes.error"));
        if (job.status === "done") return _t("takes.finished");
        const p = job.progress ? ` ${job.progress.value}/${job.progress.max}` : "";
        return `▶ ${job.step || _t("takes.preparing")}${p}` + (job.eta != null ? _t("takes.left", { time: duration(job.eta) }) : "");
    }


    // --------------------------------------------------------------- plan of a clip, plan a take was made with
    // word diff (longest common subsequence on words and spaces): [[op, text]] with op "=", "-" or "+"
    function wordDiff(a, b) {
        const x = String(a || "").split(/(\s+)/).filter((w) => w !== ""), y = String(b || "").split(/(\s+)/).filter((w) => w !== "");
        if (x.length * y.length > 4e6) return [["-", a], ["+", b]];
        const m = x.length, n = y.length;
        const L = Array.from({ length: m + 1 }, () => new Uint32Array(n + 1));
        for (let i = m - 1; i >= 0; i--) for (let j = n - 1; j >= 0; j--) L[i][j] = x[i] === y[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
        const out = [];
        const push = (op, t) => { if (out.length && out[out.length - 1][0] === op) out[out.length - 1][1] += t; else out.push([op, t]); };
        let i = 0, j = 0;
        while (i < m && j < n) {
            if (x[i] === y[j]) { push("=", x[i]); i++; j++; }
            else if (L[i + 1][j] >= L[i][j + 1]) push("-", x[i++]);
            else push("+", y[j++]);
        }
        while (i < m) push("-", x[i++]);
        while (j < n) push("+", y[j++]);
        return out;
    }
    function diffNode(ops) {
        return h("div", { class: "tk-plan-text" }, ops.map(([op, t]) => op === "=" ? t
            : h(op === "-" ? "del" : "ins", { class: op === "-" ? "tk-diff-del" : "tk-diff-ins" }, t)));
    }
    function framesText(frames) { return frames ? `${frames} ${_t("takes.plan_frames")} (${clipLength(frames)})` : "—"; }
    function continueText(entry, index) {
        if (index === 1 && plan().start_video) return entry && entry.continue ? _t("takes.plan_continues_video", { ref: plan().start_video.ref }) : _t("takes.plan_new_scene");
        return index === 1 ? _t("takes.plan_first_clip") : entry && entry.continue ? _t("takes.plan_continues", { clip: index - 1 }) : _t("takes.plan_new_scene");
    }
    function linesText(entry, free) {
        if (!entry) return "";
        if (free) return (entry.dialogue || []).map((d) => `${d.speaker || "?"}${d.language ? ` [${d.language}]` : ""} : ${d.text || ""}`).join("\n");
        return entry.lyrics || "";
    }
    function refThumb(url, name) {
        return url ? zoomable(h("img", { class: "tk-plan-ref", src: url }), name) : h("div", { class: "tk-plan-ref empty" }, _t("takes.no_picture"));
    }
    function planRow(label, ...value) { return h("div", { class: "tk-plan-row" }, h("label", {}, label), h("div", {}, ...value)); }
    // what a clip of the plan (v7) says: its subjects with their pictures and settings, its anchors, its texts; the
    // definitions are the clip's own when it was generated (defs), otherwise the plan's
    function clipDetails(entry, p, index, other) {
        if (!entry) return [];
        const defs = H3.definitions(p, entry);
        const url = (label) => { const f = defs.files[label]; return f && f.file ? T.studio.viewUrl(f.file) : null; };
        const names = H3.clipSubjects(p, entry, index);
        const uses = Object.fromEntries((entry.subjects || []).filter((u) => u && u.name).map((u) => [u.name, u]));
        const subjects = names.map((n) => {
            const s = defs.subjects[n] || {};
            const u = uses[n] || {};
            return h("div", { class: "tk-plan-refcell" },
                h("div", { class: "tk-plan-refpair" }, ...(s.pictures || []).map((pic) => refThumb(url(pic.file), `@${n} · ${pic.role || ""}`))),
                h("div", {}, h("b", {}, "@" + n), h("span", { class: "hint" }, ` ${_t("sx.kind_" + (s.kind || "person"))}`)),
                h("div", { class: "hint" }, s.description || ""),
                h("div", { class: "hint" }, _t("sx.keep_" + (u.keep || "identical")) + (s.voice ? ` · 🎙 ${_t("sx.voice_keep_" + (u.voice_keep || "timbre"))}` + (u.voice_use && u.voice_use !== "auto" ? ` · ${_t("sx.voice_use_" + u.voice_use)}` : "") : "")
                    + (u.note ? ` · ${u.note}` : "")));
        });
        const a = entry.anchors || {};
        const anchors = [[_t("sx.anchor_first"), a.first], ...(a.keyframes || []).map((k) => [`${_t("sx.anchor_keyframe")} ${k.at} s`, k.file]), [_t("sx.anchor_last"), a.last]]
            .filter(([, f]) => f).map(([label, f]) => h("div", { class: "tk-plan-refcell" }, refThumb(url(f), label), h("div", { class: "hint" }, label)));
        const text = (key) => {
            const mine = entry[key] || "", theirs = other ? other[key] || "" : mine;
            if (mine !== theirs) return diffNode(wordDiff(mine, theirs));
            // 0.63.1: coloured like in the plan
            const node = h("div", { class: "tk-plan-text" });
            if (mine && window.H3Sections) node.innerHTML = H3Sections.highlight(mine, defs.subjects); else node.textContent = mine || "—";
            return node;
        };
        return [
            planRow(_t("takes.plan_subjects"), subjects.length ? h("div", { class: "tk-plan-refs" }, subjects) : "—"),
            anchors.length ? planRow(_t("sx.anchors"), h("div", { class: "tk-plan-refs" }, anchors)) : null,
            h("div", { class: "tk-plan-prompt" },
                ...[["summary", "sx.summary"], ["description", "sx.description"], ["soundscape", "sx.soundscape"], ["music", "sx.music"]].map(([k, label]) =>
                    h("div", { class: "tk-plan-sec" }, h("div", { class: "tk-plan-sec-name" }, _t(label)), text(k))),
                entry.prompt_override ? h("div", { class: "tk-plan-sec changed" }, h("div", { class: "tk-plan-sec-name" }, _t("sx.override_title")),
                    (() => { const n = h("div", { class: "tk-plan-text" }); n.innerHTML = H3Sections.highlight(entry.prompt_override, defs.subjects, { h3: true }); return n; })()) : null),
        ];
    }
    // everything a generation used (a take, a generation in the queue) or would use now (a « generate » box): the
    // « Generation » block of the plan windows
    function generationBlock(gen, { seed, size, title }) {
        if (!gen) return null;
        const m = gen.models || {};
        const fmt = (list) => (list && list.length ? T.studio.fmtLoras(list) : _t("takes.none"));
        const up = gen.upscale;
        return h("div", { class: "tk-plan-gen" },
            h("div", { class: "tk-plan-sec-name" }, title),
            seed !== undefined ? planRow(_t("takes.gen_seed"), seed ?? _t("takes.gen_seed_random")) : null,
            size && size[0] ? planRow(_t("takes.gen_size"), `${size[0]} × ${size[1]}` + (gen.ref_image_size ? ` · ${_t("takes.gen_ref_size")} ${gen.ref_image_size}` : "")) : null,
            planRow(_t("takes.gen_model"), `${m.unet_name || "—"}${m.weight_dtype ? ` (${m.weight_dtype})` : ""}`),
            planRow(_t("takes.gen_text_encoder"), m.clip_name || "—"),
            planRow(_t("takes.gen_vae"), `${m.video_vae || "—"} · ${m.audio_vae || "—"}`),
            planRow(_t("takes.gen_sampling"), `${m.sampler_name || "—"} / ${m.scheduler || "—"} · ${m.steps ?? "—"} ${_t("takes.gen_steps")} · SigmaShift ${m.shift_video ?? "—"} / ${m.shift_audio ?? "—"}`
                + (m.attention ? ` · ${m.attention}` : "")
                + (m.sigma_tail ? _t("takes.gen_sigma_tail", { steps: m.sigma_tail.steps, strength: m.sigma_tail.strength }) : "")),
            gen.tail ? planRow(_t("takes.gen_geiru"), _t("takes.gen_geiru_value", { frames: gen.tail })) : null,
            planRow(_t("takes.gen_lora"), fmt(m.loras)),
            gen.extra_loras && gen.extra_loras.length ? planRow(_t("takes.gen_extra_lora"), fmt(gen.extra_loras)) : null,
            planRow(_t("takes.gen_upscale"), up ? up.summary + (up.source ? ` (${_t("takes.upscale_from_" + up.source)})` : "") : _t("takes.no")),
            gen.song ? planRow(_t("takes.gen_song"), String(gen.song).split("/").pop()) : null);
    }
    // read-only: the clip as it is in the plan now (from the header of its column)
    function openClipPlan(index, branchId) {
        // 0.63.3: the clip of that branch's plan (its master plan, unless it is the branch selected)
        const master = branchId && !(T.resolved && T.resolved.branch === branchId) ? (T.masters || {})[branchId] : null;
        const p = master && (master.clips || []).length ? withSegment({ ...plan(), ...master }, branchId) : plan();
        const clip = (p.clips || [])[index - 1];
        if (!clip) return;
        const free = H3.mode(p) === "free";
        const row = (H3.framesLegal(p) ? H3.timeline(p) : [])[index - 1] || {};
        const br = branchesList().find((b) => b.id === (branchId || T.resolved?.branch || defBranch())) || null;
        const lines = linesText(clip, free);
        const body = h("div", { class: "tk-plan" },
            planRow(_t("takes.plan_name"), h("b", {}, `${index}. ${clip.name || ""}`)),
            planRow(_t("takes.plan_length"), framesText(clip.frames)),
            planRow(_t("takes.plan_link"), continueText(clip, index)),
            row.end ? planRow(_t("takes.plan_in_video"), (() => {
                const first = H3.finalStart(p), shown = index > 1 || H3.startVideo(p) ? Math.max(row.visible, first) : 0;
                return `${clipLength(shown - first) || "0"} → ${clipLength(row.end - first)}`;
            })()) : null,
            ...clipDetails(clip, p, index, null),
            planRow(free ? _t("takes.plan_lines") : _t("takes.plan_lyrics"), h("div", { class: "tk-plan-text" }, lines || "—")),
            br ? generationBlock(T.studio.generationNow(br.id, index), { size: T.studio.generationNow(br.id, index).size,
                title: _t("takes.gen_now_in_branch", { name: br.name }) }) : null);
        modal(_t("takes.plan_of_clip", { index, name: clip.name || "" }), body).overlay.classList.add("tk-plan-modal");
    }
    // read-only: the plan a take was made with, and what changed since
    // a generation still queued or running: the plan it was launched with, compared with the plan now
    async function openJobPlan(job) {
        let info;
        try { info = await T.studio.jobPlan(job.id); } catch (e) { alert(e.message); return; }
        showPlanWindow(job.clip, info, _t("takes.plan_of_job", { index: job.clip }), `${_t("takes.plan_seed")} ${info.seed ?? "—"} · ${info.size[0]} × ${info.size[1]}`);
    }
    async function openTakePlan(index, record) {
        let info;
        try { info = await T.studio.takePlan(index, record.id); } catch (e) { alert(e.message); return; }
        showPlanWindow(index, info, _t("takes.plan_of_take", { index, id: record.id }),
            `${record.id} · ${_t("takes.plan_seed")} ${info.seed ?? "—"} · ${when(info.saved_at)} · ${info.size[0]} × ${info.size[1]}`);
    }
    function showPlanWindow(index, info, title, head) {
        const p = plan();
        const free = H3.mode(p) === "free";
        // chantier A: the portion of plan of the take, as it was made (there is no « plan now » to compare with)
        const then = info.snapshot, now = info.snapshot;
        const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
        const cmpRow = (label, a, b, fmt = (v) => v ?? "—") => {
            const diff = then && !same(a, b);
            return h("div", { class: `tk-plan-row${diff ? " changed" : ""}` }, h("label", {}, label),
                h("div", {}, then ? fmt(a) : "—", diff ? h("div", { class: "tk-plan-now" }, _t("takes.plan_now"), fmt(b)) : null));
        };
        const source = !then ? _t("takes.plan_source_unknown") : info.job ? _t("takes.plan_source_job") : _t("takes.plan_source_record");
        const fullSame = true;
        const shift = !free && info.raw_start != null && info.now_raw_start != null && info.raw_start !== info.now_raw_start;
        const body = h("div", { class: "tk-plan" },
            h("div", { class: "hint", style: "margin-bottom:8px" }, head),
            h("div", { class: "tk-plan-banner" }, source),
            cmpRow(_t("takes.plan_name"), then && then.name, now && now.name),
            cmpRow(_t("takes.plan_length"), then && then.frames, now && now.frames, framesText),
            cmpRow(_t("takes.plan_link"), then && !!then.continue, now && !!now.continue, (v) => continueText({ continue: v }, index)),
            shift ? h("div", { class: "tk-plan-row changed" }, h("label", {}, _t("takes.plan_song_window")),
                h("div", {}, _t("takes.plan_song_shift", { then: clipLength(info.raw_start) || "0", now: clipLength(info.now_raw_start) || "0" }))) : null,
            ...clipDetails(then, p, index, null),
            cmpRow(free ? _t("takes.plan_lines") : _t("takes.plan_lyrics"), linesText(then, free), linesText(now, free), (v) => h("div", { class: "tk-plan-text" }, v || "—")),
            info.generation ? generationBlock({ ...info.generation, upscale: info.upscale }, { seed: info.seed, size: info.size, title: _t("takes.gen_used") }) : null,
            then && !fullSame ? h("div", { class: "hint", style: "margin-top:6px" }, h("del", { class: "tk-diff-del" }, _t("takes.plan_legend_then")), " ",
                h("ins", { class: "tk-diff-ins" }, _t("takes.plan_legend_now"))) : null);
        modal(title, body).overlay.classList.add("tk-plan-modal");
    }
    // ≡: on a take (the plan it was made with), on a queued or running generation (the plan it was launched with),
    // on a « generate » box or a column header (the plan of the clip now, read only)
    function planButton(index, record, { job = null, branch = null, head = false } = {}) {
        const open = () => (record ? openTakePlan(index, record) : job ? openJobPlan(job) : openClipPlan(index, branch));
        return h("button", { class: (record || job || branch) && !head ? "small tk-plan-btn" : "small tk-clipplan",
            title: record ? _t("takes.plan_of_take_title") : job ? _t("takes.plan_of_job_title") : _t("takes.plan_of_clip_title"),
            onclick: (e) => { e.stopPropagation(); open(); }, ondblclick: (e) => e.stopPropagation() }, "≡");
    }

    // --------------------------------------------------------------- settings and references dialogs
    function modal(title, body, onClose) {
        const close = () => { overlay.remove(); onClose && onClose(); };
        const overlay = h("div", { class: "tk-modal", onclick: (e) => { if (e.target === overlay) close(); } },
            h("div", { class: "tk-box tk-form" }, h("div", { class: "tk-box-head" }, h("b", {}, title), h("span", { style: "flex:1" }), h("button", { onclick: close }, _t("takes.close"))), body));
        document.body.append(overlay);
        return { overlay, close };
    }






    // ------------------------------------------------------------------ rendering
    function renderTakes() {
        // a branch name being typed is not thrown away by a redraw (the queue is polled): it comes after
        if (document.activeElement && document.activeElement.classList.contains("tk-band-name") && document.activeElement.closest("#takesView")) { T.renderLater = true; return; }
        hideZoom();
        const box = $("takesView");
        if (!box || box.hidden) return;
        box.innerHTML = "";
        T.thumbRound = new Set();
        const p = plan();
        keepOneUnfolded();
        // a resolution computed for another plan (another number of clips) is useless
        if (T.resolved && !p.clips.every((_c, k) => T.resolved[k + 1])) T.resolved = null;
        const nTakes = Object.values(T.takes).reduce((a, l) => a + l.length, 0);
        const bar = h("div", { class: "tk-bar" },
            h("button", { onclick: rescan }, _t("takes.refresh")),
            h("label", { class: "tk-check" }, h("input", { type: "checkbox", checked: T.soundOnHover || null, onchange: (e) => { T.soundOnHover = e.target.checked; } }), _t("takes.sound_on_hover")),
            h("span", { class: "tk-status" }, statusText(nTakes)),
            h("span", { style: "flex:1" }),
            h("button", { class: "tk-to-running", onclick: centreOnRunning, disabled: !runningClip() || null,
                title: runningClip() ? _t("takes.to_running_title") : _t("takes.to_running_none") }, _t("takes.to_running")));
        box.append(bar);
        if (T.error) { box.append(h("div", { class: "empty" }, h("p", {}, _t("takes.error_2", { error: T.error })), h("button", { onclick: rescan }, _t("takes.try_again")))); return; }
        if (T.loading && !T.resolved) { box.append(h("div", { class: "empty" }, _t("takes.reading_the_takes"))); return; }
        if (!T.resolved) { box.append(h("div", { class: "empty" }, _t("takes.the_plan_has_an_invalid_clip"))); return; }
        box.append(h("div", { class: "tk-legend" },
            h("span", {}, h("i", { class: "lg chosen" }), _t("takes.chosen_take")),
            h("span", {}, h("i", { class: "lg" }), _t("takes.usable")),
            h("span", {}, h("i", { class: "lg other" }), _t("takes.built_on_another_take_of_the")),
            h("span", {}, _t("takes.click_choose_used_to_assemble_before") + _t("takes.hover_play_double_click_larger_preview") + _t("takes.new_take_of_the_clip_box"))));

        if (!branchesList().length) {
            box.append(h("div", { class: "tk-area" }, h("div", { class: "empty", style: "flex:1" },
                h("button", { class: "primary tk-newbranch-big", onclick: newBranch }, _t("takes.new_branch")),
                h("p", { class: "hint" }, _t("takes.a_branch_starts_at_clip_1"))),
                videoPane(p)));
            return;
        }
        box.append(viewBar());
        box.append(selectionBar(p));
        const graph = buildBands(p);
        const viewport = h("div", { class: "tk-viewport" });
        const canvas = h("div", { class: "tk-canvas", style: `width:${graph.width}px;height:${graph.height}px` });
        const svgNS = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(svgNS, "svg");
        svg.setAttribute("width", graph.width);
        svg.setAttribute("height", graph.height);
        svg.classList.add("tk-svg");
        canvas.append(svg);
        const n = columnCount(p);
        // frozen panes. The clip names live in their own layer, kept on top by the browser itself (position: sticky):
        // vertical scrolling is done by the browser, a script would follow it one frame late. The branch column moves
        // with the horizontal scroll, which only the Studio's own code does (drag, minimap): stickPanes follows it at once.
        const leftW = LEFT + HEADW + 10;
        const top = h("div", { class: "tk-topcanvas", style: `width:${graph.width}px;height:${TOP - 6}px` });
        canvas.append(h("div", { class: "tk-pane-left tk-stick-x", style: `width:${leftW}px;height:${graph.height}px` }));
        top.append(h("div", { class: "tk-pane-top", style: `width:${graph.width}px;height:${TOP - 6}px` }));
        for (const band of graph.bands) {
            canvas.append(h("div", { class: `tk-band${band.folded ? " folded" : ""}`, style: `top:${band.y - (band.folded ? 2 : 8)}px;height:${band.h + (band.folded ? 4 : 16)}px;width:${graph.width - 8}px;border-left-color:${band.branch.color}` }));
            canvas.append(bandHeader(band, p));
        }
        // 0.63.3: the labels of the clips are each branch's (its master plan): a row above its cards (the first
        // branch's are in the header), and the header shows those of the branch under it, like its pinned card
        const headLabels = h("div", { class: "tk-head-labels" });
        top.append(headLabels);
        T.headBand = undefined;
        for (const band of graph.bands) {
            if (band.folded) continue;
            if (band.labelsY !== null) canvas.append(h("div", { class: "tk-band-labels", "data-branch": band.branch.id, style: `top:${band.labelsY}px;width:${graph.width}px;height:${LABELS_H}px` },
                ...bandLabels(band.branch.id, n)));
            const clips = bandClips(band.branch.id);
            for (let index = 2; index <= n; index++) {
                if ((clips[index - 1] || { continue: true }).continue) continue;
                canvas.append(h("div", { class: "tk-cut", style: `left:${colX(index) - gapX() / 2}px;top:${band.y}px;height:${band.h}px` }));
            }
        }
        for (const node of graph.nodes) canvas.append(node.kind === "take" ? takeCard(node, p) : node.kind === "export" ? exportCard(node)
            : node.kind === "startvideo" ? startVideoCard(node, p) : ghostCard(node, p));
        for (const slot of graph.slots || []) canvas.append(slotCard(slot));
        for (const cell of graph.cells || []) canvas.append(cellCard(cell));

        if (T.server) for (const ph of graph.placeholders) canvas.append(placeholderCard(ph, p));
        for (const e of graph.edges) {
            const a = graph.byKey[e.from], b = graph.byKey[e.to];
            if (!a || !b) continue;
            const x1 = a.x + COLW, y1 = a.y + CARD_H / 2, x2 = b.x, y2 = b.y + CARD_H / 2, mid = (x2 - x1) / 2;
            const path = document.createElementNS(svgNS, "path");
            path.setAttribute("d", `M${x1},${y1} C${x1 + mid},${y1} ${x2 - mid},${y2} ${x2},${y2}`);
            path.setAttribute("class", `tk-link ${e.cls}`);
            svg.append(path);
        }
        top.append(h("div", { class: "tk-pane-corner tk-stick-x", style: `width:${leftW}px;height:${TOP - 6}px` }));
        // 0.52.1: the pinned branch header lives in a layer the browser keeps at the top (like the clip names): it no
        // longer jiggles while the view scrolls
        viewport.append(h("div", { class: "tk-toplayer" }, top), h("div", { class: "tk-pinlayer" }, h("div", { class: "tk-pincanvas" })),
            h("div", { class: "tk-sizer" }, canvas));
        T.graphSize = [graph.width, graph.height];
        T.graph = graph;
        const wrap = h("div", { class: "tk-vpwrap" }, viewport, minimap());
        const area = h("div", { class: "tk-area" }, h("div", { class: "tk-graphcol" }, wrap), videoPane(p));
        box.append(area);
        bindViewport(viewport);
        applyView(canvas);
        drawMinimap();
        stopStrayThumbs();
        equalFoldedWidths(canvas);
        // 0.54.1: the thumbnails of takes no longer drawn (deleted) let their file go
        for (const [k, v] of [...(T.thumbs || new Map()).entries()]) {
            if (T.thumbRound.has(k) || v.isConnected) continue;
            v.pause(); v.removeAttribute("src"); try { v.load(); } catch (_) { /* ignore */ }
            T.thumbs.delete(k);
        }
    }
    // folded branch headers all take the width of the widest one
    function equalFoldedWidths(canvas) {
        const heads = [...canvas.querySelectorAll(".tk-band-head.folded")];
        if (heads.length < 2) return;
        for (const el of heads) el.style.width = "";
        const w = Math.max(...heads.map((el) => el.offsetWidth));
        for (const el of heads) el.style.width = `${w}px`;
    }
    // thumbnails keep their <video> from one drawing to the next (no flicker): one that was playing under the mouse
    // when its old card was removed never got its "mouse left": stop every one that is not under the mouse now
    function stopStrayThumbs() {
        for (const v of (T.thumbs ? T.thumbs.values() : [])) {
            if (v.paused || v.classList.contains("tk-live")) continue;
            const card = v.closest(".tk-card, .tk-pane-item, .tk-ex");
            if (card && card.matches(":hover")) continue;
            v.pause();
            v.currentTime = Math.min(0.5, (v.duration || 1) / 3);
        }
    }

    // ---------------------------------------------------------------- layout: a tree per branch
    const gapX = () => 130;
    const gapY = () => 34;
    const HEADW = 200;
    // the start video, when it opens the final video, has a column of its own before clip 1 (index 0)
    const startCol = () => { const sv = H3.startVideo(plan()); return sv && sv.in_assembly ? 1 : 0; };
    const colX = (i) => LEFT + HEADW + 30 + (i - 1 + startCol()) * (COLW + gapX());

    // ---------------------------------------------------------------- branches (Encore)
    const branchesList = () => T.studio.branches();
    const defBranch = () => (branchesList()[0] || {}).id || null;
    const branchOfRecord = (r) => (r ? H3.takeBranch(r, defBranch()) : null);
    const branchColor = (id) => (branchesList().find((b) => b.id === id) || {}).color || "#888";
    function bandPreferred(branch, k) {
        // the take of clip k a new step of this branch starts from: the selected one, or its most recent valid take
        if (k < 1 || !T.resolved || !T.resolved[k]) return null;
        if (T.resolved.branch === branch && T.resolved[k].chosen) return T.resolved[k].chosen;
        const list = (T.takes[k] || []).filter((r) => branchOfRecord(r) === branch && (T.resolved[k].takes[r.id] || ["invalid"])[0] !== "invalid")
            .sort((a, b) => (a.saved_at || 0) - (b.saved_at || 0));
        return list.length ? list[list.length - 1].id : null;
    }
    // « + nouvelle branche »: empty, from a plan file or a duplicate (plan_branch.js)
    function newBranch() { window.H3Branch.create(); }
    // hovering a small picture shows it large in a bubble above the page (same size whatever the zoom)
    let zoomBubble = null;
    function hideZoom() { if (zoomBubble) { zoomBubble.remove(); zoomBubble = null; } }
    function zoomable(img, label) {
        img.addEventListener("mouseenter", () => {
            if (T.dragged || document.querySelector(".tk-viewport.dragging")) return;
            hideZoom();
            const big = h("img", { src: img.currentSrc || img.src });
            zoomBubble = h("div", { class: "tk-zoom" }, big, label ? h("div", { class: "tk-zoom-label" }, label) : null);
            zoomBubble.__img = img;
            document.body.append(zoomBubble);
            const place = () => {
                if (!zoomBubble) return;
                const r = img.getBoundingClientRect(), b = zoomBubble.getBoundingClientRect();
                let x = r.right + 10;
                if (x + b.width > window.innerWidth - 8) x = r.left - 10 - b.width;
                const y = Math.max(8, Math.min(window.innerHeight - b.height - 8, r.top + r.height / 2 - b.height / 2));
                Object.assign(zoomBubble.style, { left: `${Math.max(8, x)}px`, top: `${y}px`, visibility: "visible" });
            };
            if (big.complete) place(); else big.addEventListener("load", place, { once: true });
            requestAnimationFrame(place);
        });
        img.addEventListener("mouseleave", hideZoom);
        // the picture can vanish under the mouse (redraw, dialog closed): the bubble goes with it
        if (!window.__h3ZoomWatch) {
            window.__h3ZoomWatch = true;
            document.addEventListener("mousemove", () => { if (zoomBubble && !(zoomBubble.__img && zoomBubble.__img.isConnected && zoomBubble.__img.matches(":hover"))) hideZoom(); });
        }
        img.addEventListener("mousedown", hideZoom);
        return img;
    }
    // folding a branch: remembered per project in this browser
    const FOLD_H = 34;
    function foldKey() { return "encore.folded." + (plan().project || ""); }
    function foldedSet() {
        if (!T.folded || T.folded.key !== foldKey()) {
            let ids = [];
            try { ids = JSON.parse(localStorage.getItem(foldKey()) || "[]"); } catch (_) { /* ignore */ }
            T.folded = { key: foldKey(), ids: new Set(Array.isArray(ids) ? ids : []) };
        }
        return T.folded.ids;
    }
    function isFolded(id) { return foldedSet().has(id); }
    const unfoldedCount = () => branchesList().filter((b) => !isFolded(b.id)).length;
    function setFolded(id, on) {
        const set = foldedSet();
        if (on && unfoldedCount() <= 1) return;     // at least one branch stays unfolded
        if (on) set.add(id); else set.delete(id);
        try { localStorage.setItem(foldKey(), JSON.stringify([...set])); } catch (_) { /* ignore */ }
        if (on && T.resolved?.branch === id && T.fingerprints) { T.resolved = resolveWith(T.pick); studioSaveSelection(); }
        renderTakes();
    }
    // folds remembered from an earlier visit may cover every branch (branches deleted since): unfold one
    function keepOneUnfolded() {
        const list = branchesList();
        if (!list.length || list.some((b) => !isFolded(b.id))) return;
        const keep = list.find((b) => b.id === T.pickBranch) || list[0];
        foldedSet().delete(keep.id);
        try { localStorage.setItem(foldKey(), JSON.stringify([...foldedSet()])); } catch (_) { /* ignore */ }
    }
    function foldToggle(br, folded) {
        const last = !folded && unfoldedCount() <= 1;
        return h("button", { class: "tk-fold", disabled: last || null,
            title: last ? _t("takes.cannot_fold_last_branch") : folded ? _t("takes.unfold_branch") : _t("takes.fold_branch"),
            onclick: (e) => { e.stopPropagation(); setFolded(br.id, !folded); } }, folded ? "▸" : "▾");
    }
    // 0.63.3: the clips of a branch (its master plan; the selected twig's plan for the branch selected)
    function bandClips(branchId) {
        if (T.resolved && T.resolved.branch === branchId && plan()) return plan().clips || [];
        return ((T.masters || {})[branchId] || {}).clips || [];
    }
    // the labels of a branch's columns: the start video, then each clip (number, ↪ / ✂, name, takes of the branch)
    function bandLabels(branchId, n) {
        const clips = bandClips(branchId), out = [];
        if (startCol()) {
            const sv = H3.startVideo(plan());
            out.push(h("div", { class: "tk-col-head tk-col-start", style: `left:${colX(0)}px;width:${COLW}px` },
                h("div", { class: "tk-col-name" }, h("b", {}, "▶ "), _t("takes.start_video_column")),
                h("div", { class: "hint" }, `${startVideoName() || _t("takes.start_video_no_file")} · ${clipLength(sv.frames)}`)));
        }
        for (let index = 1; index <= n; index++) {
            const clip = clips[index - 1];
            const count = (T.takes[index] || []).filter((r) => branchOfRecord(r) === branchId).length;
            out.push(h("div", { class: "tk-col-head", style: `left:${colX(index)}px;width:${COLW}px`, "data-clip": index },
                h("div", { class: "tk-col-name" }, clip ? planButton(index, null, { branch: branchId, head: true }) : null, h("b", {}, `${index} `),
                    clip ? (clip.continue ? "↪ " : index > 1 ? "✂ " : "") + (clip.name || "") : ""),
                h("div", { class: "hint" }, _t("takes.take_s", { count }))));
            if (index > 1 && clip && !clip.continue) out.push(h("span", { class: "tk-cut-mark", style: `left:${colX(index) - gapX() / 2 - 7}px` }, "✂"));
        }
        return out;
    }
    // the header shows the labels of the branch at the top of the view: the last one whose row went under it; its own row is hidden
    // meanwhile (stickPanes), the header showing the same labels
    function headLabelsFor(top) {
        const bands = (T.graph && T.graph.bands || []).filter((b) => !b.folded);
        if (!bands.length) return null;
        let cur = bands[0];
        for (const b of bands) if (b.labelsY !== null && b.labelsY < top) cur = b;
        return cur;
    }
    function bandHeader(band, p) {
        const br = band.branch;
        if (band.folded) {
            const active = T.resolved?.branch === br.id;
            return h("div", { class: `tk-band-head folded tk-stick-x${active ? " active" : ""}`, "data-y": band.y, "data-h": band.h, style: `left:${LEFT}px;top:${band.y}px;height:${FOLD_H}px;border-color:${br.color}`,
                ondblclick: () => setFolded(br.id, false) },
                foldToggle(br, true), h("i", { class: "tk-fold-dot", style: `background:${br.color}` }),
                h("b", {}, br.name),
                h("span", { class: "hint" }, _t("takes.take_s", { count: band.count }) + (band.running ? " · " + _t("takes.folded_running", { count: band.running }) : "")));
        }
        const free = H3.mode(p) === "free";
        const active = T.resolved?.branch === br.id;
        const duTakes = (br.draft_upscale && br.draft_upscale.takes) || null;
        const duPending = duTakes ? Object.keys(duTakes).filter((k) => !lineTakeOf(br.id, Number(k))).length : 0;
        return h("div", { class: `tk-band-head tk-stick-x${active ? " active" : ""}`, "data-branch": br.id, "data-y": band.y, "data-h": band.h, style: `left:${LEFT}px;top:${band.y}px;width:${HEADW}px;min-height:${Math.min(band.h, CARD_H)}px;border-color:${br.color}` },
            h("div", { class: "tk-band-title" }, foldToggle(br, false), h("i", { style: `background:${br.color}` }),
                nameField(br),
                active ? h("span", { class: "hint" }, _t("takes.selection")) : null),
            h("div", { class: "hint" }, _t("takes.mp_ref", { width: br.width, height: br.height, v2: ((br.width * br.height) / (1024 * 1024)).toFixed(2).replace(/0$/, "").replace(".", H3I18n.decimal()), v3: br.ref_image_size || "max" })),
            duPending ? h("div", { class: "tk-draft-pill", title: (br.draft_upscale && br.draft_upscale.summary) || "" }, _t("takes.draft_upscale_pending_badge", { count: duPending })) : null,
            !free ? h("div", { class: "hint" }, "♪ " + (br.song ? br.song.split("/").pop() : _t("takes.no_song"))) : null,
            h("div", { class: "tk-inline", style: "margin-top:6px" },
                (() => {
                    const activeLoras = (br.loras || []).filter((l) => l && l.name && l.enabled !== false);
                    return h("button", { class: "small tk-brsettings", onclick: () => window.H3Branch.settings(br.id),
                        title: [br.upscale && br.upscale.enabled ? "⇧ " + _t("takes.latent_upscale_first_pass_at_a") : "",
                            activeLoras.length ? _t("takes.lora_of_branch") + T.studio.fmtLoras(activeLoras) : ""].filter(Boolean).join("\n") || null },
                        _t("takes.branch_settings"), br.upscale && br.upscale.enabled ? h("span", { class: "tk-up-on" }, " ⇧") : null,
                        activeLoras.length ? h("span", { class: "tk-lora-on" }, ` L${activeLoras.length > 1 ? "×" + activeLoras.length : ""}`) : null);
                })(),
                h("button", { class: "small tk-master", title: _t("takes.master_plan_title"), onclick: () => T.studio.openPlanScreen({ branch: br.id, leaf: null }) }, _t("takes.master_plan_button")),
                fillButton(br),
                h("button", { class: "small tk-dup", title: _t("takes.duplicate_branch_title"), onclick: () => window.H3Branch.create({ how: "copy", source: br.id, duplicate: true }) }, _t("takes.duplicate_branch")),
                h("button", { class: "small tk-merge", title: _t("takes.merge_branch_title"), onclick: () => window.H3Merge && window.H3Merge.open(br.id) }, _t("takes.merge_branch")),
                h("button", { class: "small danger", title: _t("takes.delete_the_branch_what_is_in"),
                    disabled: T.jobs.some((j) => (j.status === "queued" || j.status === "running") && (j.branch || defBranch()) === br.id) || null,
                    onclick: () => T.studio.deleteBranch(br.id) }, _t("takes.delete"))));
    }
    // the name of a branch, edited in place: Enter or leaving the field saves, Esc gives the old name back
    function nameField(br) {
        const input = h("input", { class: "tk-band-name", value: br.name, title: _t("takes.branch_name_hint"), spellcheck: "false",
            onmousedown: (e) => e.stopPropagation(), onclick: (e) => e.stopPropagation(),
            onkeydown: (e) => {
                if (e.key === "Enter") { e.preventDefault(); input.blur(); }
                else if (e.key === "Escape") { input.value = br.name; input.blur(); }
            },
            onblur: async () => {
                const name = input.value.trim();
                if (!name) input.value = br.name;
                else if (name !== br.name) await T.studio.renameBranch(br.id, name);
                if (T.renderLater) { T.renderLater = false; renderTakes(); }
            } });
        return input;
    }
    // the selected twig: its plan (generated clips, then what comes after), ▶▶ and the assembly
    function selectionBar(p) {
        const chosen = chosenMap();
        const last = Math.max(0, ...Object.keys(chosen).map(Number));
        const branch = T.resolved?.branch || defBranch();
        const br = branchesList().find((b) => b.id === branch) || {};
        const leaf = last ? chosen[last] : null;
        const chain = chainLabel(Object.keys(chosen).map(Number));
        let from = last;                          // 0.53.9: the portion assembled, back to the last gap
        while (from > 1 && chosen[from - 1]) from--;
        const total = (p.clips || []).length;
        let end = 0;
        if (last && H3.framesLegal(p)) { const rows = H3.timeline(p); end = rows[last - 1] ? rows[last - 1].end - H3.finalStart(p) : 0; }
        return h("div", { class: "tk-selbar" },
            h("span", { class: "hint" }, _t("takes.selection_label")),
            h("b", { style: `border-left:4px solid ${br.color || "#888"};padding-left:6px` }, `${br.name || "?"} : ${leaf ? chain : _t("takes.selection_empty")}`),
            h("span", { class: "hint" }, leaf ? _t("takes.selection_info", { length: clipLength(end) || "0", next: Math.max(0, total - last) }) : _t("takes.selection_master_info", { count: total })),
            h("button", { class: "small primary tk-twigplan", onclick: () => T.studio.openPlanScreen({ branch, leaf }) },
                leaf ? _t("takes.plan_of_selection") : _t("takes.master_plan_of", { name: br.name || "?" })),
            leaf && br.id ? fillButton(br, leaf) : null,
            leaf ? h("button", { class: "small", onclick: async () => {
                const job = T.jobs.find((j) => j.kind === "clip" && j.take_id === leaf && ["queued", "running"].includes(j.status));
                if (!job) return assemble(last, leaf);
                try {          // the take is not made yet: the assembly starts after its generation
                    const made = await T.studio.assembleAfter(job.id);
                    if (!T.jobs.some((j) => j.id === made.id)) T.jobs.push(made);
                    toast(_t("takes.assembly_of_clips_planned", { a: made.first || 1, b: made.clips || last })); studioPollSoon(300);
                } catch (err) { alert(err.message); }
            } }, assembleLabel(from, last)) : null);
    }
    // ▶▶ : generates the clips that have no take yet, each one after the one before: the master line of a branch (band
    // header), or the selected twig (selection bar). Its tooltip comes from a dry run on the server, asked again when
    // takes, jobs, the selection or the master plans change.
    function fillKey(leaf) {
        const all = Object.values(T.takes || {}).flat();
        return JSON.stringify([all.length, Math.max(0, ...all.map((r) => r.saved_at || 0)), T.jobs.filter((j) => j.status === "queued" || j.status === "running").map((j) => j.id),
            leaf || "", JSON.stringify((T.masters || {})), (plan()?.clips || []).length, JSON.stringify(plan()?.clips || []).length]);
    }
    // the dry run of ▶▶: the master line of a branch (no leaf), or the selection (its leaf)
    function fillInfo(brId, leaf = null) {
        T.fill = T.fill || {};
        const slot = `${brId}|${leaf || ""}`;
        const key = fillKey(leaf), cur = T.fill[slot];
        if (!cur || cur.key !== key) {
            if (!cur || !cur.loading || cur.key !== key) {
                T.fill[slot] = { key, loading: true, data: cur && cur.data, error: cur && cur.error };
                T.studio.fillBranch(brId, true, true, leaf).then((data) => { T.fill[slot] = { key, data }; recompute(); })
                    .catch((e) => { T.fill[slot] = { key, error: e.message }; recompute(); });
            }
        }
        return T.fill[slot];
    }
    function clipRange(items) {
        const list = items.map((i) => i.clip);
        if (!list.length) return "";
        const runs = [];
        for (const c of list) { const last = runs[runs.length - 1]; if (last && c === last[1] + 1) last[1] = c; else runs.push([c, c]); }
        return runs.map(([a, b]) => (a === b ? `${a}` : _t("takes.to", { a, b }))).join(", ");
    }
    // ▶▶ of a branch: the empty cells of its master line; ▶▶ of the selection (leaf): the rest of the selected twig
    function fillButton(br, leaf = null) {
        const info = fillInfo(br.id, leaf);
        const data = info.data;
        // a fixed label (the header has a fixed width): what it will do is in the tooltip
        let title = leaf ? _t("takes.fill_selection_title") : _t("takes.fill_line_title"), disabled = true;
        if (info.error) { title = _t("takes.fill_unavailable") + "\n" + info.error; }
        else if (data) {
            const count = data.items.length;
            disabled = !count;
            const what = !count ? (leaf ? _t("takes.selection_complete") : _t("takes.line_complete"))
                : _t("takes.generate_2", { v0: count === 1 ? _t("takes.the_clip") : _t("takes.the_clips"), v1: clipRange(data.items) });
            title = (leaf ? _t("takes.fill_selection_title") : _t("takes.fill_line_title")) + "\n" + what;
        }
        return h("button", { class: `small tk-fill${leaf ? " tk-fill-sel" : ""}`, disabled: disabled || null, title, onclick: () => confirmFill(br, leaf) },
            leaf ? _t("takes.fill_selection_label") : _t("takes.fill_label"));
    }
    async function confirmFill(br, leaf = null) {
        let data;
        try { data = await T.studio.fillBranch(br.id, true, true, leaf); } catch (e) { alert(e.message); return; }
        if (!data.items.length) { alert(_t("takes.nothing_to_generate_each_clip_has")); return; }
        const fmt = (s) => (s < 3600 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${String(Math.round(s % 3600 / 60)).padStart(2, "0")}`);
        const lines = data.items.map((it) => `• clip ${it.clip} ${it.name}${it.new_scene && it.clip > 1 ? _t("takes.new_scene") : ""}${it.draft_upscale ? _t("takes.draft_upscale_fill_tag") : ""}`);
        const head = _t("takes.branch_clip_s_to_generate_in", { name: br.name, length: data.items.length })
            + (data.line ? _t("takes.starting_point_the_master_plan") : _t("takes.starting_point_the_selection_of_this"))
            + (data.eta ? _t("takes.estimated_time_from_previous_generations", { v0: fmt(data.eta) }) : "");
        const last = data.items[data.items.length - 1].clip;
        const answer = await H3Dialog.confirm(`${head}\n\n${lines.join("\n")}`,
            { ok: _t("takes.start"), danger: false, check: { label: _t("takes.assemble_the_branch_at_the_end") + last + ")", checked: true } });
        if (!answer) return;
        try {
            const res = await T.studio.fillBranch(br.id, false, answer.checked, leaf);
            toast(_t("takes.generation_s_added_to_the_queue", { length: (res.launched || []).length }) + (res.assembly ? _t("takes.then_assembly") : ""));
            studioPollSoon(300);
        } catch (e) { alert(e.message); }
    }
    // 0.72.1: per-column contour layout for the takes tree — keeps the master line (first child at every step) on a
    // straight top row while packing forks in disjoint columns on the same row instead of stacking a global staircase
    function layoutForest(items, children, topY, cardH, vg, xOf) {
        const colBottom = {};
        const layoutTree = (it) => {
            const kids = children[it.key] || [];
            it.y = 0;
            const top = { [it.index]: 0 }, bot = { [it.index]: cardH }, nodes = [it];
            for (let i = 0; i < kids.length; i++) {
                const sub = layoutTree(kids[i]);
                let shift = 0;
                if (i > 0) {
                    shift = -Infinity;
                    for (const [c, subTop] of Object.entries(sub.top)) {
                        if (bot[c] !== undefined) shift = Math.max(shift, bot[c] + vg - subTop);
                    }
                    if (!Number.isFinite(shift)) shift = cardH + vg;
                }
                for (const m of sub.nodes) { m.y += shift; nodes.push(m); }
                for (const [c, subTop] of Object.entries(sub.top)) {
                    const t = subTop + shift;
                    top[c] = top[c] === undefined ? t : Math.min(top[c], t);
                }
                for (const [c, subBot] of Object.entries(sub.bot)) {
                    const b = subBot + shift;
                    bot[c] = bot[c] === undefined ? b : Math.max(bot[c], b);
                }
            }
            return { top, bot, nodes };
        };
        const roots = items.filter((it) => !it.parent).sort((a, b) => a.index - b.index || a.order - b.order);
        for (const root of roots) {
            const sub = layoutTree(root);
            let top = topY;
            for (const [c, subTop] of Object.entries(sub.top)) {
                if (colBottom[c] !== undefined) top = Math.max(top, colBottom[c] + vg * 2 - subTop);
            }
            for (const m of sub.nodes) { m.y += top; m.x = xOf(m.index); }
            for (const [c, subBot] of Object.entries(sub.bot)) {
                colBottom[c] = Math.max(colBottom[c] ?? -Infinity, top + subBot);
            }
        }
        return colBottom;
    }
    function buildBands(p) {
        const n = columnCount(p), def = defBranch();
        const nodes = [], edges = [], placeholders = [], bands = [], byKey = {}, slots = [], cells = [];
        const VG = gapY(), BAND_GAP = 44;
        let y = TOP;
        let first = true;
        for (const br of branchesList()) {
            // 0.63.3: the labels of its clips: the first branch's are in the header, each other one has its row
            const labelsY = first || isFolded(br.id) ? null : y;
            if (labelsY !== null) y += LABELS_H;
            first = false;
            if (isFolded(br.id)) {        // folded: a thin band, nothing of its tree is drawn
                const count = Object.values(T.takes || {}).flat().filter((r) => branchOfRecord(r) === br.id).length;
                const running = T.jobs.filter((j) => j.kind === "clip" && ["queued", "running"].includes(j.status) && (j.branch || def) === br.id).length;
                bands.push({ branch: br, y, h: FOLD_H, folded: true, count, running, labelsY: null });
                y += FOLD_H + BAND_GAP;
                continue;
            }
            const items = [], keyOfToken = {};
            const startKey = startCol() ? "v:" + br.id : null;
            if (startKey) items.push({ key: startKey, kind: "startvideo", index: 0, order: -1, branch: br.id });
            for (let index = 1; index <= n; index++) {
                const list = (T.takes[index] || []).filter((r) => branchOfRecord(r) === br.id).sort((a, b) => (a.saved_at || 0) - (b.saved_at || 0));
                for (const record of list) {
                    const key = "t:" + record.id;
                    items.push({ key, kind: "take", index, record, order: record.saved_at || 0 });
                    keyOfToken[`${index}:${tokenOf(record.id)}`] = key;
                }
                for (const job of jobsOf(index).filter((j) => (j.branch || def) === br.id)) {
                    const key = "g:" + job.id;
                    items.push({ key, kind: "ghost", index, job, order: Infinity });
                    keyOfToken[`${index}:${job.token}`] = key;
                }
            }
            // the master line (0.48): the takes made from the master plan itself (0.60: those copied into a duplicated
            // branch too), one per clip, first in the tree (its top row); its empty cells follow it
            const master = (T.masters || {})[br.id] || { clips: [] };
            const lineAt = {};
            for (const it of items) {
                const st = it.kind === "take" ? ((it.record || {}).studio || {}) : it.kind === "ghost" ? (((it.job || {}).record || {}).studio || {}) : {};
                const on = (it.kind === "take" && st.line) || (it.kind === "ghost" && st.line && !["error", "cancelled"].includes(it.job.status));
                if (on && !lineAt[it.index]) { it.line = true; it.order = -1; lineAt[it.index] = it; }
            }
            for (const it of items) {
                const clip = p.clips[it.index - 1] || {};
                it.parent = null;
                if (it.index === 1 && startKey && clip.continue) { it.parent = startKey; edges.push({ from: startKey, to: it.key, cls: "start" }); }
                if (it.index <= 1) continue;
                // every take hangs on the take before it: the one it continues (↪) or the one it was timed after (✂)
                // (a take of the master line stays on it, even when a new scene could follow the selection)
                const pred = it.kind === "take" ? (it.line ? predOf(it.record) : effPred(it.record, it.index)) : it.job.predecessor;
                const key = pred ? keyOfToken[`${it.index - 1}:${tokenOf(pred)}`] : null;
                const cut = it.kind === "take" ? !it.record.parent : !it.job.parentToken;
                if (key) { it.parent = key; edges.push({ from: key, to: it.key, cls: cut ? "cut" : linkClass(it, key) }); }
            }
            const local = {};
            for (const it of items) local[it.key] = it;
            for (const it of items) if (it.parent && !local[it.parent]) it.parent = null;
            // 0.54.2: a take of the line without a take before it (a new scene launched alone, or whose take before was
            // deleted) stays on the line, after the line's take of the clip before when there is one
            for (const it of items) {
                if (!it.line || it.parent || it.index <= 1) continue;
                const before = lineAt[it.index - 1];
                if (before) { it.parent = before.key; edges.push({ from: before.key, to: it.key, cls: "cut" }); }
            }
            let end = 0;
            while (lineAt[end + 1]) end++;
            let prevKey = end ? lineAt[end].key : (startKey && (master.clips[0] || {}).continue ? startKey : null);
            const idOf = (it) => (!it ? null : it.kind === "ghost" ? it.job.take_id : it.kind === "take" ? it.record.id : null);
            for (let idx = end + 1; idx <= master.clips.length; idx++) {
                const at = lineAt[idx];
                if (at) {
                    // 0.53.6: a new scene of the line generated before the clip ahead of it: after that clip's box
                    if (!at.parent && prevKey) {
                        at.parent = prevKey;
                        edges.push({ from: prevKey, to: at.key, cls: local[prevKey] && local[prevKey].kind === "cell" ? "cell" : "cut" });
                    }
                    prevKey = at.key;
                    continue;
                }
                if (idx > master.clips.length) break;
                const before = lineAt[idx - 1] || null;
                // 0.53.6: the next cell, and any cell that starts a scene (it needs nothing of the clip before)
                const sceneStart = idx > 1 && !(master.clips[idx - 1] || {}).continue;
                const cell = { key: `c:${br.id}:${idx}`, kind: "cell", index: idx, branch: br.id, order: -2, parent: prevKey,
                    active: idx === end + 1 || sceneStart || !!before, clip: master.clips[idx - 1],
                    after: before ? idOf(before) : null };
                items.push(cell);
                local[cell.key] = cell;
                if (prevKey) edges.push({ from: prevKey, to: cell.key, cls: "cell" });
                prevKey = cell.key;
            }
            // an empty box to the right of each end of the branch: the next clip, to generate after this take
            // 0.73.3: kept on the master line and past the end of the master plan; omitted between existing clips on
            // alternative takes (their hover « + next clip » button stays) so adjacent forks stay on the same row
            const hasChild = new Set(items.filter((it) => it.parent).map((it) => it.parent));
            for (const it of [...items]) {
                if (it.kind === "startvideo" || it.kind === "cell" || hasChild.has(it.key)) continue;
                if (it.kind === "ghost" && ["error", "cancelled", "done"].includes(it.job.status)) continue;
                if (!it.line && it.index < master.clips.length) continue;
                const slot = { key: "s:" + it.key, kind: "slot", index: it.index + 1, parent: it.key, order: Infinity, branch: br.id,
                    token: it.kind === "take" ? tokenOf(it.record.id) : it.job.token, after: it };
                items.push(slot);
                local[slot.key] = slot;
                edges.push({ from: it.key, to: slot.key, cls: "slot" });
            }
            const children = {};
            for (const it of items) if (it.parent) (children[it.parent] = children[it.parent] || []).push(it);
            for (const list of Object.values(children)) list.sort((a, b) => a.order - b.order);
            const colBottom = layoutForest(items, children, y, CARD_H, VG, colX);
            // "générer": clip 1, when the branch has none yet (every other clip comes after a take)
            for (let index = 1; index <= Math.max(1, Math.min(1, n)); index++) {
                if (items.some((it) => it.index === index)) continue;
                const yy = colBottom[index] !== undefined ? colBottom[index] + VG : y;
                placeholders.push({ index, branch: br.id, x: colX(index), y: yy });
                colBottom[index] = yy + CARD_H;
            }
            const bottom = Math.max(y + CARD_H + 40, ...Object.values(colBottom));
            const top0 = labelsY === null ? y : labelsY;
            bands.push({ branch: br, y: top0, h: bottom - top0, labelsY });
            for (const it of items) { it.band = br.id; if (it.kind === "slot") slots.push(it); else if (it.kind === "cell") cells.push(it); else nodes.push(it); byKey[it.key] = it; }
            y = bottom + BAND_GAP;
        }
        const width = colX(n + 1) + COLW + LEFT;   // the « + clip suivant » column; assembled videos are in the side pane
        return { nodes, edges, byKey, placeholders, bands, slots, cells, newBranchY: y - BAND_GAP / 2, width, height: y + 40 };
    }


    function linkClass(child, parentKey) {
        if (child.kind === "ghost") return "ghost";
        const parentTake = parentKey.startsWith("t:") ? parentKey.slice(2) : null;
        const res = T.resolved;
        const cState = res[child.index]?.takes?.[child.record.id]?.[0];
        const pState = parentTake ? res[child.index - 1]?.takes?.[parentTake]?.[0] : null;
        const both = parentTake && res[child.index - 1]?.chosen === parentTake && res[child.index]?.chosen === child.record.id;
        return both ? "on" : unusable(cState) || unusable(pState) ? "stale" : cState === "other" ? "off" : "";
    }

    function takeCard(node, p) {
        const record = node.record, index = node.index;
        const clip = p.clips[index - 1];
        const res = T.resolved[index] || { takes: {} };
        const [state, why] = res.takes[record.id] || ["other", ""];
        const band = branchOfRecord(record);
        const chosen = res.chosen === record.id && T.resolved.branch === band;
        const video = thumbVideo("t:" + record.id, () => {
            const v = h("video", { muted: true, loop: true, playsinline: true, preload: "auto" });
            v.muted = true;
            return v;
        });
        if (!video.dataset.loading && hasPreview(record.id)) { video.dataset.loading = "1"; attachThumb(video, record.id); }
        const branch = branchOfRecord(record);
        const actions = h("div", { class: "tk-actions" },
            h("button", { class: "small tk-retake", title: _t("takes.new_take_panel_title", { index }),
                onclick: (e) => { e.stopPropagation(); launchFork(index, record); } }, _t("takes.new_take_short")),
            h("button", { class: "small tk-next", title: _t("takes.next_clip_panel_title", { index: index + 1 }),
                onclick: (e) => { e.stopPropagation(); launchNext(index + 1, record.id, band); } }, _t("takes.next_clip_short")));
        return h("div", {
            class: `tk-card ${chosen ? "chosen" : state}${T.highlight && T.highlight.has && T.highlight.has(record.id) ? " tk-hl" : ""}`, "data-take": record.id,
            "data-band": band,
            style: `left:${node.x}px;top:${node.y}px;width:${COLW}px;height:${CARD_H}px`,
            title: _t("takes.seed", { id: record.id, seed: record.seed, v2: when(record.saved_at), v3: why ? "\n" + why : "" }),
            onclick: () => {
                if (T.dragged) return;
                clearTimeout(T.clickTimer);
                T.clickTimer = setTimeout(() => choose(index, record.id, false, band), 230);
            },
            ondblclick: (e) => { e.preventDefault(); clearTimeout(T.clickTimer); openViewer(index, record.id); },
            onmouseenter: () => { if (!video.src) return; video.muted = !T.soundOnHover; video.currentTime = spanStart(video); video.play().catch(() => { video.muted = true; video.play().catch(() => {}); }); },
            onmouseleave: () => { video.pause(); restSpan(video); },
        },
            branch ? h("i", { class: "tk-branch-mark", style: `background:${branchColor(branch)}` }) : null,
            copyBadge(record),
            record.studio ? badges(record.studio.upscale || record.studio.draft_upscale,
                (record.studio.upscale || record.studio.draft_upscale) ? _t("takes.latent_upscale_summary", { summary: (record.studio.upscale || record.studio.draft_upscale).summary }) : "",
                (record.studio.models && record.studio.models.loras) || record.studio.extra_loras) : null,
            h("div", { class: "tk-thumb" }, hasPreview(record.id) ? video : h("span", { class: "hint" }, _t("takes.no_preview")),
                h("span", { class: "tk-dur", title: _t("takes.clip_length") }, clipLength(record.frames ? record.frames - (Number((record.studio || {}).context) || 0) : (clip || {}).frames)),   // 0.64: visible
                node.line ? h("span", { class: "tk-line-tag", title: _t("takes.line_take_title") }, _t("takes.line_take_tag")) : null),
            h("div", { class: "tk-meta" }, h("span", { class: "tk-seedbox" }, chosen ? "✓ " : "", seedField(record, (seed) => {
                // the same take again with another seed: same portion of plan, same settings
                generate(index, { after: effPred(record, index), planFrom: record.id, seed, branch, ...takeSettings(record) });
            })), h("span", { class: "hint" }, when(record.saved_at))),
            actions,
            h("button", { class: "small danger tk-del", title: _t("trash.delete_take_title"),
                onclick: (e) => { e.stopPropagation(); window.H3Trash.deleteTake(index, record.id); } }, "🗑"),
            ...vsrBits(record),
            ...facesBits(record),
            keepButton(index, record),
            planButton(index, record),
            leafButton(index, record));
    }
    // 0.63: « ↻ refaire en gardant la suite »: on a take that a take of the next clip continues
    function keepButton(index, record) {
        if (!hasPreview(record.id) || !(T.takes[index + 1] || []).some((r) => r.parent === record.id)) return null;
        return h("button", { class: "small tk-keep-btn", title: _t("takes.keep_title"),
            onclick: (e) => { e.stopPropagation(); retakeKeeping(index, record); }, ondblclick: (e) => e.stopPropagation() }, "↻⇥");
    }
    async function retakeKeeping(index, record) {
        let info;
        try { info = await T.studio.retakeInfo(record.id); } catch (e) { alert(e.message); return; }
        if (!info.ok) { await H3Dialog.alert(_t("takes.keep_impossible", { reason: info.reason })); return; }
        const choices = [{ value: "tree", label: _t("takes.keep_tree", { count: info.tree }) }];
        if (info.line) choices.push({ value: "line", label: _t("takes.keep_line", { count: info.line }) });
        const copy = await H3Dialog.choose(_t("takes.keep_ask", { index, frames: info.context }), choices);
        if (!copy) return;
        try {
            const job = await T.studio.retake(record.id, copy);
            if (!T.jobs.some((j) => j.id === job.id)) T.jobs.push(job);
            studioPollSoon(300);
            renderTakes();
        } catch (e) {
            alert(_t("takes.cannot_start_the_generation", { v0: e.message }));
        }
    }
    // 0.60: a take copied into a duplicated branch: ⧉; hovering it lights the take it was copied from, clicking it
    // brings the view there (the copy has no link with it: it is a take of its own branch)
    function copyBadge(record) {
        const from = (record.studio || {}).copy_of;
        if (!from || !from.take) return null;
        const original = recordAny(from.take);
        const name = (branchesList().find((b) => b.id === from.branch) || {}).name;
        // 0.63: a copy in its own branch: made after a retake (« ↻ refaire en gardant la suite »)
        const title = !original ? _t("takes.copy_of_deleted") : from.branch === branchOfRecord(record) ? _t("takes.copy_of_retake")
            : name ? _t("takes.copy_of", { name }) : _t("takes.copy_of_deleted");
        const light = (on) => {
            for (const el of document.querySelectorAll(`#takesView .tk-card[data-take="${CSS.escape(from.take)}"]`)) el.classList.toggle("tk-origin", on);
        };
        return h("span", { class: `tk-copy-tag${original ? "" : " gone"}`, title,
            onmouseenter: () => light(true), onmouseleave: () => light(false),
            onclick: (e) => {
                e.stopPropagation();
                if (!original) return;
                light(false);
                const br = branchOfRecord(original);
                if (isFolded(br)) setFolded(br, false);
                setTimeout(() => {
                    centreOnTake(from.take);
                    for (const el of document.querySelectorAll(`#takesView .tk-card[data-take="${CSS.escape(from.take)}"]`)) {
                        el.classList.remove("tk-flash"); void el.offsetWidth; el.classList.add("tk-flash");
                    }
                }, 60);
            },
            ondblclick: (e) => e.stopPropagation() }, "⧉");
    }

    // ---------------------------------------------------------------- 0.55: RelayVSR (a take, a video ×2 / ×4)
    function vsrScalesOf(id) { return ((T.vsr && T.vsr.takes) || {})[id] || []; }
    function vsrRunning(id) {
        return T.jobs.filter((j) => j.kind === "vsr" && j.source_take === id && ["queued", "running"].includes(j.status)).map((j) => j.vsr);
    }
    function vsrBits(record) {
        if (!hasPreview(record.id)) return [];
        const have = vsrScalesOf(record.id), busy = vsrRunning(record.id);
        const open = (e) => { e.stopPropagation(); vsrDialog({ take: record }); };
        return [
            have.length || busy.length ? h("span", { class: `tk-vsr-badge${busy.length && !have.length ? " busy" : ""}`,
                title: have.length ? _t("vsr.badge_title", { scales: have.map((s) => "×" + s).join(", ") }) : _t("vsr.running", { scale: busy.join(", ") }),
                onclick: open, ondblclick: (e) => e.stopPropagation() },
                have.length ? have.map((s) => "×" + s).join(" ") : "×" + busy.join(" ") + " …") : null,
            h("button", { class: "small tk-vsr-btn", title: _t("vsr.title_take"), onclick: open, ondblclick: (e) => e.stopPropagation() }, "⤢"),
        ];
    }
    function vsrScaleChoice(disabledWhy) {
        const av = (T.vsr && T.vsr.available) || null;
        const scales = (T.vsr && T.vsr.scales) || [2, 4];
        const def = (T.vsr && T.vsr.default) || 2;
        const rows = scales.map((s) => ({ s, why: disabledWhy(s) || (av && av[s] && !av[s].ok ? _t("vsr.unavailable", { what: av[s].missing.join(", ") }) : null) }));
        // ×2 by default; the other one when ×2 cannot be made here
        let pick = (rows.find((r) => r.s === def && !r.why) || rows.find((r) => !r.why) || {}).s ?? null;
        const box = h("div", { class: "tk-vsr-scales" }, rows.map(({ s, why }) => h("label", { class: "tk-inline", title: why || "" },
            h("input", { type: "radio", name: "vsrScale", value: String(s), disabled: why ? true : null, checked: s === pick || null, onchange: () => { pick = s; } }),
            h("b", {}, "×" + s), h("span", { class: "hint" }, why ? "— " + why : _t("vsr.scale_hint_" + s)))));
        return { box, value: () => pick };
    }
    function vsrDialog({ take, exp }) {
        const close = () => { overlay.remove(); document.removeEventListener("keydown", onKey); };
        const onKey = (e) => { if (e.key === "Escape") close(); };
        const have = take ? vsrScalesOf(take.id) : [], busy = take ? vsrRunning(take.id) : [];
        const choice = vsrScaleChoice((s) => (have.includes(s) ? _t("vsr.already_there") : busy.includes(s) ? _t("vsr.running", { scale: s }) : null));
        const rows = have.map((s) => {
            const rel = `upscaled/${take.id}_x${s}.mp4`;
            return h("div", { class: "tk-inline tk-vsr-row" },
                h("b", {}, "×" + s), h("span", { class: "hint" }, take.width ? `${take.width * s} × ${take.height * s}` : ""), h("span", { style: "flex:1" }),
                h("button", { class: "small tk-vsr-play", onclick: () => { close(); openExport({ file: rel, name: `${take.id}_x${s}`, clips: take.clip, take: take.id }); } }, _t("vsr.play", { scale: s })),
                h("a", { class: "small button tk-vsr-dl", href: T.studio.viewUrl(rel), download: `${take.id}_x${s}.mp4`, title: _t("vsr.download_title") }, "⬇"),
                h("button", { class: "small danger tk-vsr-del", title: _t("vsr.delete_title"), onclick: async () => {
                    if (!(await H3Dialog.confirm(_t("vsr.delete_confirm", { scale: s }), { ok: _t("takes.delete_video_ok"), danger: true }))) return;
                    try { T.vsr = await T.studio.vsrDelete(take.id, s); close(); renderTakes(); toast(_t("vsr.deleted", { scale: s })); } catch (err) { alert(err.message); }
                } }, "🗑"));
        });
        const go = h("button", { class: "primary tk-vsr-go", disabled: choice.value() === null ? true : null, onclick: async () => {
            const scale = Number((overlay.querySelector("input[name=vsrScale]:checked") || {}).value || choice.value());
            if (!scale) return;
            try {
                const job = take ? await T.studio.vsrTake(take.id, scale) : await T.studio.vsrExport(exp.file, scale);
                if (job && job.id && !T.jobs.some((j) => j.id === job.id)) T.jobs.push(job);
                close();
                toast(take ? _t("vsr.planned_take", { scale }) : _t("vsr.planned_export", { scale, name: exp.name }));
                studioPollSoon(300); renderTakes();
            } catch (err) { alert(err.message); }
        } }, _t("vsr.go"));
        const overlay = h("div", { class: "tk-modal", onclick: (e) => { if (e.target === overlay) close(); } },
            h("div", { class: "tk-box tk-vsr-box" },
                h("div", { class: "tk-box-head" }, h("b", {}, _t("vsr.dialog_title")),
                    h("span", { class: "hint" }, take ? _t("vsr.of_take", { clip: take.clip || "?" }) : `${exp.name}.mp4`), h("span", { style: "flex:1" }),
                    h("button", { onclick: close }, _t("takes.close"))),
                rows.length ? h("div", { class: "tk-vsr-have" }, h("div", { class: "hint" }, _t("vsr.versions")), rows) : null,
                T.vsr && !T.vsr.available ? h("p", { class: "hint" }, _t("vsr.comfy_unknown")) : null,
                choice.box,
                h("p", { class: "hint" }, take ? _t("vsr.take_hint") : _t("vsr.export_hint")),
                h("div", { class: "tk-inline", style: "justify-content:flex-end" }, go)));
        document.body.append(overlay);
        document.addEventListener("keydown", onKey);
    }

    // ---------------------------------------------------------------- 0.61: faces refined (FaceRefine)
    function facesSheet(id) { return ((T.faces && T.faces.takes) || {})[id] || null; }
    function facesRunning(id) {
        return T.jobs.some((j) => j.kind === "faces" && j.source_take === id && ["queued", "running"].includes(j.status));
    }
    function facesUrl(id) {
        const sheet = facesSheet(id);
        return sheet ? T.studio.viewUrl(`faces/${id}.mp4`) + `&v=${Math.round((sheet.made || 0) * 1000)}` : null;
    }
    function facesBits(record) {
        if (!hasPreview(record.id)) return [];
        const sheet = facesSheet(record.id), busy = facesRunning(record.id);
        const open = (e) => { e.stopPropagation(); facesDialog(record); };
        return [
            sheet || busy ? h("span", { class: `tk-faces-badge${busy ? " busy" : ""}`,
                title: busy ? _t("faces.running_title") : _t("faces.badge_title", { count: (sheet.faces || []).length }),
                onclick: open, ondblclick: (e) => e.stopPropagation() }, busy ? "☺ …" : "☺") : null,
            h("button", { class: "small tk-faces-btn", title: _t("faces.button_title"), onclick: open, ondblclick: (e) => e.stopPropagation() }, "☺"),
        ];
    }
    // the take beside its refined version (the viewer's « edited » modes): the refined one leads, with its sound
    function openFacesCompare(index, record, z) {
        const video = h("video", { autoplay: true, loop: true });
        video.src = facesUrl(record.id);
        const sp = spanPlayer(video, record, index);
        const url = T.studio.viewUrl(`takes/clip_${String(index).padStart(3, "0")}/${record.id}.mp4`);
        const cmp = compareView(index, record, video, sp, { url });
        if (!cmp) return;
        // 0.62.3: on the frame shown, each face's strength (MultiRef's mask), paste weight and magnification
        const curves = ((facesSheet(record.id) || {}).curves) || [];
        const values = h("div", { class: "hint tk-faces-values" });
        let alive = true, shown = -1;
        const fmt = (v) => (typeof v === "number" ? v.toFixed(2) : "—");
        const showValues = () => {
            if (!alive) return;
            const k = Math.max(0, Math.floor(video.currentTime * 24 + 1e-3));
            if (k !== shown) {
                shown = k;
                values.replaceChildren(h("b", {}, _t("faces.values_frame", { frame: k + 1 })), ...curves.map((c, n) => {
                    const at = (a) => (Array.isArray(a) && a.length ? a[Math.min(k, a.length - 1)] : null);
                    const side = at(c.sizes);
                    return h("span", { class: "tk-faces-value" }, _t("faces.values_row", { n: n + 1, strength: fmt(at(c.strength)), weight: fmt(at(c.weight)),
                        mag: side ? (512 / side).toFixed(2) : "—" }));
                }));
            }
            requestAnimationFrame(showValues);
        };
        if (curves.length) requestAnimationFrame(showValues);
        const close = () => { alive = false; video.pause(); sp.stop(); cmp.stop(); overlay.remove(); document.removeEventListener("keydown", onKey); };
        const onKey = (e) => { if (e.key === "Escape") close(); };
        const overlay = h("div", { class: "tk-modal tk-faces-compare", style: z ? `z-index:${z}` : null, onclick: (e) => { if (e.target === overlay) close(); } },
            h("div", { class: "tk-box tk-cmp-box" },
                h("div", { class: "tk-box-head" }, h("b", {}, _t("faces.compare_title", { clip: index })),
                    h("span", { class: "hint" }, _t("faces.compare_hint", { count: ((facesSheet(record.id) || {}).faces || []).length })),
                    h("span", { style: "flex:1" }), cmp.modes, sp.button, h("button", { onclick: close }, _t("takes.close"))),
                cmp.view, curves.length ? values : null));
        document.body.append(overlay);
        document.addEventListener("keydown", onKey);
    }
    // the window of a take: click the faces to refine on its picture (a numbered dot each, on the frame clicked), a
    // strength each, then « Refine ». The faces already refined are there: adding one is one pass more on the refined
    // version, removing or changing one makes them all again from the take.
    function facesDialog(record) {
        const index = record.clip || Number(Object.keys(T.takes || {}).find((k) => (T.takes[k] || []).some((r) => r.id === record.id))) || 0;
        const st = T.faces || {};
        const sheet = facesSheet(record.id);
        const w = Number(record.width) || 0, hh = Number(record.height) || 0;
        const total = (Number(record.frames) || 0) + Number((record.studio || {}).tail || 0);
        const fps = 24, maxFaces = st.max_faces || 6, def = st.strength || 0.9;
        const lo = st.min || 0.3, hi = st.max || 0.99;
        const defNear = st.near || 0.3, nlo = st.near_min || 0.1, nhi = st.near_max || 0.99;
        let list = JSON.parse(JSON.stringify((sheet && sheet.faces) || []));
        const video = h("video", { class: "tk-faces-video", muted: true, playsinline: true, preload: "auto", loop: true });
        video.muted = true;
        if (sheet) video.src = facesUrl(record.id); else previewUrl(record.id).then((u) => { if (u) video.src = u; });
        const dots = h("div", { class: "tk-faces-dots" });
        const stage = h("div", { class: "tk-faces-stage", style: `aspect-ratio:${w}/${hh};--ar:${(w / Math.max(1, hh)).toFixed(4)}`, title: _t("faces.stage_title") }, video, dots);
        const frameOf = () => Math.max(0, Math.min(total - 1, Math.round(video.currentTime * fps)));
        const seek = h("input", { type: "range", class: "tk-faces-seek", min: 0, max: Math.max(0, total - 1), step: 1, value: 0 });
        const flabel = h("span", { class: "hint tk-faces-frame" });
        const play = h("button", { class: "small" }, "▶");
        const rows = h("div", { class: "tk-faces-list" });
        const note = h("p", { class: "hint tk-faces-note" });
        const go = h("button", { class: "primary tk-faces-go" }, _t("faces.go"));
        const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
        const how = () => {
            const old = (sheet && sheet.faces) || [];
            if (!list.length) return "none";
            if (old.length && same(list, old)) return "same";
            if (old.length && list.length > old.length && same(list.slice(0, old.length), old)) return "add";
            return "redo";
        };
        const toFrame = (f) => { video.pause(); video.currentTime = (Math.max(0, Math.min(total - 1, f)) + 0.5) / fps; };
        const draw = () => {
            const now = frameOf();
            seek.value = String(now);
            flabel.textContent = _t("faces.frame", { frame: now + 1, total });
            play.textContent = video.paused ? "▶" : "❚❚";
            dots.replaceChildren(...list.map((f, k) => h("span", { class: `tk-faces-dot${Math.abs(f.frame - now) <= 1 ? " here" : ""}`,
                style: `left:${(100 * f.x / w).toFixed(3)}%;top:${(100 * f.y / hh).toFixed(3)}%`,
                title: _t("faces.dot_title", { n: k + 1, frame: f.frame + 1 }),
                onclick: (e) => { e.stopPropagation(); toFrame(f.frame); } }, String(k + 1))));
        };
        const drawList = () => {
            rows.replaceChildren(...(list.length ? list.map((f, k) => {
                if (f.near === undefined) f.near = Math.min(defNear, f.strength);
                const val = h("span", { class: "tk-faces-val" }, f.strength.toFixed(2));
                // 0.62.3: the strength near (a face no longer magnified), never above the strength
                const nval = h("span", { class: "tk-faces-val" }, f.near.toFixed(2));
                const near = h("input", { type: "range", class: "tk-faces-near", min: nlo, max: nhi, step: 0.01, value: f.near, title: _t("faces.near_title"),
                    oninput: (e) => { f.near = Math.min(f.strength, Math.round(Number(e.target.value) * 100) / 100); e.target.value = f.near;
                        nval.textContent = f.near.toFixed(2); update(); } });
                return h("div", { class: "tk-inline tk-faces-row" },
                    h("b", {}, String(k + 1)),
                    h("button", { class: "small", title: _t("faces.goto_title"), onclick: () => toFrame(f.frame) }, _t("faces.frame_short", { frame: f.frame + 1 })),
                    h("span", { class: "hint" }, _t("faces.strength")),
                    h("input", { type: "range", class: "tk-faces-strength", min: lo, max: hi, step: 0.01, value: f.strength,
                        oninput: (e) => { f.strength = Math.round(Number(e.target.value) * 100) / 100; val.textContent = f.strength.toFixed(2);
                            if (f.near > f.strength) { f.near = f.strength; near.value = f.near; nval.textContent = f.near.toFixed(2); }
                            update(); } }),
                    val,
                    h("span", { class: "hint" }, _t("faces.near")), near, nval,
                    h("span", { style: "flex:1" }),
                    h("button", { class: "small danger tk-faces-remove", title: _t("faces.remove_title"),
                        onclick: () => { list.splice(k, 1); drawList(); draw(); update(); } }, "✕"));
            }) : [h("p", { class: "hint" }, _t("faces.click_hint"))]));
        };
        const av = st.available;
        const running = facesRunning(record.id);
        const plusActive = !!(av && av.plus && st.plus_enabled !== false);
        const tmActive = !!(plusActive && av.plus_tonematch && st.tonematch_enabled !== false);
        const plusStatus = av && av.ok
            ? (plusActive
                ? h("div", { class: "hint tk-faces-plus-status" }, "✨ " + _t(tmActive ? "faces.plus_active_tm" : "faces.plus_active"))
                : h("div", { class: "hint tk-faces-plus-status" }, _t(av.plus ? "faces.plus_disabled" : "faces.plus_not_installed")))
            : null;
        const update = () => {
            const k = how();
            const bits = [];
            if (k === "add") bits.push(_t("faces.will_add", { count: list.length - sheet.faces.length }));
            else if (k === "redo") bits.push(_t("faces.will_redo", { count: list.length }));
            else if (k === "same") bits.push(_t("faces.nothing_changed"));
            if ((k === "add" || k === "redo") && vsrScalesOf(record.id).length) bits.push(_t("faces.vsr_stale"));
            if (av && !av.ok) bits.push(_t("faces.unavailable", { what: av.missing.join(", ") }));
            else if (!av) bits.push(_t("faces.comfy_unknown"));
            if (running) bits.push(_t("faces.running_title"));
            note.textContent = bits.join(" ");
            go.disabled = !(k === "add" || k === "redo") || running || (av && !av.ok) || null;
        };
        stage.addEventListener("click", (e) => {
            if (e.target !== video && e.target !== dots) return;
            if (list.length >= maxFaces) { toast(_t("faces.too_many", { count: maxFaces })); return; }
            video.pause();
            const r = stage.getBoundingClientRect();
            const x = Math.max(0, Math.min(w - 1, Math.round((e.clientX - r.left) / r.width * w)));
            const y = Math.max(0, Math.min(hh - 1, Math.round((e.clientY - r.top) / r.height * hh)));
            list.push({ x, y, frame: frameOf(), strength: def, near: Math.min(defNear, def) });
            drawList(); draw(); update();
        });
        seek.oninput = () => toFrame(Number(seek.value));
        play.onclick = () => (video.paused ? video.play().catch(() => {}) : video.pause());
        let alive = true;
        const tick = () => { if (!alive) return; draw(); setTimeout(() => requestAnimationFrame(tick), 80); };
        const close = () => { alive = false; video.pause(); overlay.remove(); document.removeEventListener("keydown", onKey); };
        const onKey = (e) => { if (e.key === "Escape" && !document.querySelector(".tk-faces-compare, .h3-dlg")) close(); };
        go.onclick = async () => {
            go.disabled = true;
            try {
                const job = await T.studio.facesTake(record.id, list);
                if (job && job.id && !T.jobs.some((j) => j.id === job.id)) T.jobs.push(job);
                close();
                toast(_t("faces.planned", { clip: index }));
                studioPollSoon(300); renderTakes();
            } catch (err) { alert(err.message); update(); }
        };
        const extra = sheet ? [
            h("button", { class: "small tk-faces-open-cmp", onclick: () => openFacesCompare(index, record, 1001) }, _t("faces.compare_button")),
            h("a", { class: "small button tk-vsr-dl", href: T.studio.viewUrl(`faces/${record.id}.mp4`), download: `${record.id}_faces.mp4`, title: _t("faces.download_title") }, "⬇"),
            h("button", { class: "small danger tk-faces-del", title: _t("faces.delete_title"), onclick: async () => {
                if (!(await H3Dialog.confirm(_t("faces.delete_confirm"), { ok: _t("takes.delete_video_ok"), danger: true }))) return;
                try { T.faces = await T.studio.facesDelete(record.id); try { T.vsr = await T.studio.vsrState(); } catch (_) { /* later */ }
                    close(); renderTakes(); toast(_t("faces.deleted")); } catch (err) { alert(err.message); }
            } }, "🗑"),
        ] : [];
        const overlay = h("div", { class: "tk-modal", onclick: (e) => { if (e.target === overlay) close(); } },
            h("div", { class: "tk-box tk-faces-box" },
                h("div", { class: "tk-box-head" }, h("b", {}, _t("faces.dialog_title")),
                    h("span", { class: "hint" }, _t("faces.of_take", { clip: index || "?" }) + (sheet ? " — " + _t("faces.refined_shown") : "")),
                    h("span", { style: "flex:1" }), ...extra, h("button", { onclick: close }, _t("takes.close"))),
                stage,
                h("div", { class: "tk-inline tk-faces-controls" }, play, seek, flabel),
                rows, note, plusStatus,
                h("p", { class: "hint" }, _t("faces.hint")),
                h("div", { class: "tk-inline", style: "justify-content:flex-end" }, go)));
        document.body.append(overlay);
        document.addEventListener("keydown", onKey);
        video.addEventListener("loadeddata", () => { if (list.length) toFrame(list[list.length - 1].frame); draw(); }, { once: true });
        drawList(); draw(); update();
        requestAnimationFrame(tick);
    }

    // on every take, shown when the mouse is over the card: assembles the twig ending with it (clips 1 to this one)
    function leafButton(index, record) {
        const from = portionStart(index, record.id);
        return h("button", { class: "small tk-asm-btn", title: _t("takes.assemble_clips_along_this", { a: from, b: index }),
            onclick: (e) => { e.stopPropagation(); assemble(index, record.id); } }, assembleLabel(from, index));
    }
    function parseSeed(text) {
        const t = String(text).trim();
        if (!/^\d+$/.test(t)) return null;
        const v = Number(t);
        return Number.isSafeInteger(v) && v <= MAX_SEED ? v : null;
    }
    function seedField(record, launch) {
        const original = record ? String(record.seed ?? "") : "";
        const input = h("input", { class: "tk-seed", value: original, placeholder: _t("takes.seed_auto"), spellcheck: "false",
            title: record ? _t("takes.seed_of_this_take_selectable_another") : _t("takes.optional_seed_empty_the_plan_s") });
        const go = h("button", { class: "small tk-seed-go", title: _t("takes.generate_a_new_take_with_this"), hidden: true }, "↵");
        const stop = (e) => e.stopPropagation();
        for (const ev of ["click", "dblclick", "mousedown"]) { input.addEventListener(ev, stop); go.addEventListener(ev, stop); }
        const sync = () => { go.hidden = !record || input.value.trim() === original; };
        const submit = () => {
            const v = parseSeed(input.value);
            if (v === null) { alert(_t("takes.invalid_seed_an_integer_from_0", { MAX_SEED })); return; }
            if (record && String(v) === original) return;
            launch(v);
            if (record) { input.value = original; sync(); }
        };
        input.addEventListener("input", sync);
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); submit(); } if (e.key === "Escape") { input.value = original; sync(); input.blur(); } });
        go.addEventListener("click", submit);
        const box = h("span", { class: "tk-seedwrap" }, input, go);
        box.seedValue = () => (input.value.trim() === "" ? null : parseSeed(input.value));
        return box;
    }

    function badges(upscale, upTitle, loras) {
        if (!upscale && !(loras && loras.length)) return null;
        return h("span", { class: "tk-badges" },
            upscale ? h("span", { class: "tk-up-badge", title: upTitle }, "⇧") : null,
            loras && loras.length ? h("span", { class: "tk-lora-badge", title: _t("takes.extra_lora") + T.studio.fmtLoras(loras) }, loras.length > 1 ? _t("takes.l", { length: loras.length }) : "L") : null);
    }
    // the next clip after a take (or a take still waiting): opens the launch panel
    function slotCard(slot) {
        const index = slot.index;
        const after = slot.after.kind === "take" ? slot.after.record.id : slot.after.job.take_id;
        const launch = () => { if (!T.dragged) launchNext(index, after, slot.branch); };
        const src = sourceThumb(index, slot.branch);
        return h("div", { class: `tk-card tk-placeholder tk-slot${src ? " has-src" : ""}`, style: `left:${slot.x}px;top:${slot.y}px;width:${COLW}px;height:${CARD_H}px`,
            title: _t("takes.generate_clip_following_this_take", { index }), onclick: launch,
            onmouseenter: () => srcHover(src, true), onmouseleave: () => srcHover(src, false) },
            src, h("div", { class: "tk-plus" }, "+"), h("div", { class: "hint" }, _t("takes.clip_following", { index })),
            h("div", { class: "hint tk-slot-name" }, (plan().clips[index - 1] || {}).name || ""),
            plan().clips[index - 1] ? planButton(index, null, { branch: slot.branch }) : null);
    }

    function ghostCard(node, p) {
        const job = node.job, index = node.index;
        const pct = job.progress ? Math.round(100 * job.progress.value / Math.max(1, job.progress.max)) : 0;
        const live = job.status === "queued" || job.status === "running";
        // 0.52.4: an edited video: until the live preview comes, the card shows the slice the clip edits
        const src = job.kind === "clip" && live && !job.preview ? sourceThumb(index, job.branch || defBranch(), job.id) : null;
        const picked = live && job.take_id && T.resolved && T.resolved[index] && T.resolved[index].chosen === job.take_id && T.resolved.branch === (job.branch || defBranch());
        return h("div", { class: `tk-card tk-ghost ${job.status}${picked ? " chosen" : ""}${src ? " has-src" : ""}`, "data-job": job.id, "data-take": job.take_id || null, style: `left:${node.x}px;top:${node.y}px;width:${COLW}px;height:${CARD_H}px`, title: job.error || (job.preview ? _t("takes.double_click_larger_preview") : ""),
            // a click chooses it like a take: the selection goes through the take it will make
            onclick: () => { if (T.dragged || !live || !job.record) return; clearTimeout(T.clickTimer); T.clickTimer = setTimeout(() => choose(index, job.take_id, false, job.branch || defBranch()), 230); },
            ondblclick: (e) => { e.preventDefault(); clearTimeout(T.clickTimer); if (job.preview) openLive(job); },
            onmouseenter: (e) => { const v = e.currentTarget.querySelector("video.tk-live"); if (v && T.soundOnHover) v.muted = false; srcHover(src, true); },
            onmouseleave: (e) => { const v = e.currentTarget.querySelector("video.tk-live"); if (v) v.muted = true; srcHover(src, false); } },
            src,
            h("div", { class: "tk-thumb" }, job.preview && live
                ? liveElement(job)
                : h("span", { class: `tk-ghost-icon${src ? " small" : ""}` }, job.status === "queued" ? "⏳" : job.status === "error" ? "✖" : job.status === "done" ? "✓" : "▶"),
                job.status === "running" ? h("div", { class: "tk-progress" }, h("i", { style: `width:${pct}%` })) : null),
            h("div", { class: "tk-ghost-label" }, ghostLabel(job)),
            h("div", { class: "tk-actions show" },
                live && job.kind === "clip" && job.record ? h("button", { class: "small tk-retake", title: _t("takes.new_take_panel_title", { index }),
                    onclick: (e) => { e.stopPropagation(); launchFork(index, job.record); } }, _t("takes.new_take_short")) : null,
                live ? h("button", { class: "small danger", title: _t("takes.cancel_this_generation"), onclick: (e) => { e.stopPropagation(); cancelJob(job); } }, _t("takes.cancel")) : null,
                job.status === "error" ? h("button", { class: "small", onclick: () => { T.jobs = T.jobs.filter((j) => j !== job); T.studio.removeJob(job.id).catch(() => {}); renderTakes(); } }, _t("takes.remove")) : null,
                null),
            job.branch ? h("i", { class: "tk-branch-mark", style: `background:${branchColor(job.branch)}` }) : null,
            job.kind !== "assemble" ? badges(job.upscale, _t("takes.with_latent_upscale"), job.loras) : null,
            job.kind === "clip" && live ? planButton(job.clip, null, { job }) : null,
            live && job.kind === "clip" ? h("button", { class: "small tk-asm-btn",
                title: _t("takes.plan_the_assembly_of_clips", { a: portionStart(index, job.take_id), b: index }),
                onclick: async (e) => {
                    e.stopPropagation();
                    try {
                        await T.studio.savePlan();
                        const made = await T.studio.assembleAfter(job.id);
                        if (!T.jobs.some((j) => j.id === made.id)) T.jobs.push(made);
                        toast(_t("takes.assembly_of_clips_planned", { a: made.first || 1, b: made.clips || index }));
                        studioPollSoon(300);
                    } catch (err) { alert(err.message); }
                } }, assembleLabel(portionStart(index, job.take_id), index)) : null);
    }

    // ---------------------------------------------------------------- assembled videos (Encore)
    const whenMs = (t) => new Date(t * 1000).toLocaleString("fr-FR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    const startVideoName = () => { const f = window.H3Editor && H3Editor.media && H3Editor.media.startVideoFile ? H3Editor.media.startVideoFile() : null; return f ? f.split("/").pop() : null; };
    // the start video segment (the same in every branch): plays on hover, a click opens its settings
    // the clips shown: those of the plan, of the takes and of the generations waiting (a clip can be generated
    // after the end of the plan: « + clip suivant »)
    function columnCount(p) {
        return Math.max((p.clips || []).length, ...Object.keys(T.takes || {}).map(Number).filter((k) => (T.takes[k] || []).length),
            ...T.jobs.filter((j) => j.kind === "clip" && j.clip).map((j) => Number(j.clip)));
    }
    // the plan header with the segment of a branch's video (each branch has its own segment, in its master plan)
    function withSegment(p, branch) {
        const seg = T.studio.segment ? T.studio.segment(branch) : null;
        if (!seg) return p;
        return p.start_video ? { ...p, start_video: seg } : p.edit_video ? { ...p, edit_video: { ...p.edit_video, ...seg } } : p;
    }
    function startVideoCard(node, p) {
        p = withSegment(p, node.branch);
        const sv = H3.startVideo(p);
        const media = window.H3Editor && H3Editor.media;
        const file = media && media.startVideoFile ? media.startVideoFile() : null;
        const key = file ? `s:${file}:${sv.start_frame}:${sv.end_frame}` : null;
        // a small copy of the segment only, made once by the server; the same <video> survives the redraws
        const video = key ? thumbVideo(key, (k) => {
            const v = h("video", { muted: true, loop: true, playsinline: true, preload: "auto" });
            v.dataset.state = "wait";
            queueMicrotask(() => attachSegment(v, k, file, sv));      // once it is in T.thumbs
            return v;
        }) : null;
        const rest = () => { if (video && video.readyState) video.currentTime = Math.min(0.5, (video.duration || 1) / 3); };
        return h("div", { class: "tk-card tk-startvid", "data-start": node.branch, "data-svthumb": key || "", style: `left:${node.x}px;top:${node.y}px;width:${COLW}px;height:${CARD_H}px`,
            title: _t("takes.start_video_card_title"),
            // the start video settings belong to the plan: the plan screen opens first (what changes there is saved)
            onclick: async () => { if (T.studio.openPlanScreen) await T.studio.openPlanScreen({ branch: node.branch, leaf: null }); if (window.H3Editor && H3Editor.openStartVideo) H3Editor.openStartVideo(); },
            onmouseenter: () => { if (!video || video.dataset.state !== "ready") return; video.muted = !T.soundOnHover; video.currentTime = 0; video.play().catch(() => { video.muted = true; video.play().catch(() => {}); }); },
            onmouseleave: () => { if (!video) return; video.pause(); rest(); } },
            h("div", { class: "tk-thumb" }, video || h("span", { class: "tk-ghost-icon" }, "▶"),
                video && video.dataset.state === "wait" ? h("span", { class: "tk-sv-wait" }, _t("takes.start_video_preparing")) : null),
            h("div", { class: "tk-meta" }, h("span", {}, startVideoName() || _t("takes.start_video_no_file")),
                h("span", { class: "hint" }, `${clipLength(sv.start_frame) || "0"} → ${clipLength(sv.end_frame)}`)));
    }
    // edited video: the slice of the source a clip edits, behind its « + » card (plays on hover)
    // 0.52.4: the slice is cut (ffmpeg, once, cached) only when its card comes into view
    let srcWatch = null;
    function whenSeen(video, go) {
        if (!("IntersectionObserver" in window)) { queueMicrotask(go); return; }
        if (!srcWatch) srcWatch = new IntersectionObserver((seen) => {
            for (const e of seen) if (e.isIntersecting && e.target.__go) { const f = e.target.__go; e.target.__go = null; srcWatch.unobserve(e.target); f(); }
        }, { rootMargin: "200px" });
        video.__go = go;
        requestAnimationFrame(() => srcWatch.observe(video));
    }
    // 0.53: the clips of a branch: the plan open for its own branch (changes not saved yet), else its master plan's lengths
    function branchPlan(branch, forMaster = false) {
        const p = plan();
        const open = T.studio.openBranch ? T.studio.openBranch() : null;
        const twig = T.studio.twig ? T.studio.twig() : null;
        const line = T.studio.line ? T.studio.line(branch) : null;
        if (!line) return p;
        // Use the open plan directly only when it actually is this branch's master plan (or a twig slot on the open twig)
        if (open && open === branch && (!forMaster || !(twig && twig.leaf))) return p;
        return { ...p, clips: line.map((c, i) => {
            const base = { ...((p.clips || [])[i] || {}), frames: c.frames, continue: c.continue };
            if ("edit" in c) base.edit = c.edit; else delete base.edit;
            if ("edit_start" in c) base.edit_start = c.edit_start; else delete base.edit_start;
            return base;
        }) };
    }
    function sourceThumb(index, branch, owner = "", forMaster = false) {
        const p = withSegment(branchPlan(branch, forMaster), branch);
        if (!p.edit_video) return null;
        const media = window.H3Editor && H3Editor.media;
        const file = media && media.startVideoFile ? media.startVideoFile() : null;
        const slice = H3.editSlice(p, index);
        if (!file || !slice) return null;
        const row = H3.timeline(p)[index - 1];
        const seg = { start_frame: slice[0] + row.context, end_frame: slice[0] + slice[1] };    // what the clip shows (not its lead-in)
        const key = `src:${branch}:${file}:${seg.start_frame}:${seg.end_frame}${owner ? "@" + owner : ""}`;
        const video = thumbVideo(key, (k) => {
            const v = h("video", { muted: true, loop: true, playsinline: true, preload: "auto", class: "tk-src-thumb" });
            v.dataset.state = "wait";
            whenSeen(v, () => attachSegment(v, k, file, seg));
            return v;
        });
        return video;
    }
    const srcHover = (video, on) => {
        if (!video || video.dataset.state !== "ready") return;
        if (on) { video.muted = !T.soundOnHover; video.currentTime = 0; video.play().catch(() => { video.muted = true; video.play().catch(() => {}); }); }
        else { video.pause(); video.currentTime = Math.min(0.5, (video.duration || 1) / 3); }
    };
    async function attachSegment(video, key, file, sv) {
        const done = (src) => {
            video.addEventListener("loadeddata", () => {
                video.dataset.state = "ready";
                if (video.paused) video.currentTime = Math.min(0.5, (video.duration || 1) / 3);
                for (const el of document.querySelectorAll(`[data-svthumb="${CSS.escape(key)}"] .tk-sv-wait`)) el.remove();
                const card = video.closest(".tk-card");
                if (card) for (const el of card.querySelectorAll(".tk-sv-wait")) el.remove();
            }, { once: true });
            video.src = src;
        };
        const original = () => {      // no ffmpeg (or it failed): the file itself, from the start of the segment
            const url = H3Editor.media.video();
            if (url) done(`${url}#t=${(sv.start_frame / 24).toFixed(3)},${(sv.end_frame / 24).toFixed(3)}`);
        };
        let asked = false;
        for (;;) {
            if (T.thumbs.get(key) !== video) return;        // another file or segment since
            let st;
            try {
                st = await T.studio.segmentThumb(file, sv.start_frame, sv.end_frame);
                if (st.state === "none" && !asked) { asked = true; st = await T.studio.segmentThumb(file, sv.start_frame, sv.end_frame, "POST"); }
            } catch (_) { original(); return; }
            if (st.state === "done") { done(T.studio.viewUrl(st.path)); return; }
            if (st.state !== "running") { original(); return; }
            await new Promise((r) => setTimeout(r, 600));
        }
    }
    function exportCard(node) {
        const ex = node.export;
        const video = thumbVideo("e:" + ex.file, () => {      // the same <video> survives the redraws
            const v = h("video", { muted: true, loop: true, playsinline: true, preload: "metadata", src: T.studio.viewUrl(ex.file) });
            v.addEventListener("loadeddata", () => { if (v.paused) v.currentTime = Math.min(0.5, (v.duration || 1) / 3); }, { once: true });
            return v;
        });
        return h("div", { class: "tk-card tk-export", style: `left:${node.x}px;top:${node.y}px;width:${COLW}px;height:${CARD_H}px`,
            title: _t("takes.mp4_clips_1_to_double_click", { name: ex.name, clips: ex.clips }),
            ondblclick: (e) => { e.preventDefault(); openExport(ex); },
            onmouseenter: () => { video.muted = !T.soundOnHover; video.currentTime = 0; video.play().catch(() => { video.muted = true; video.play().catch(() => {}); }); },
            onmouseleave: () => { video.pause(); video.currentTime = Math.min(0.5, (video.duration || 1) / 3); } },
            h("i", { class: "tk-branch-mark", style: `background:${branchColor(ex.branch || defBranch())}` }),
            h("div", { class: "tk-thumb" }, video),
            h("div", { class: "tk-meta" }, h("span", {}, _t("takes.video_clips_1", { clips: ex.clips })), h("span", { class: "hint" }, whenMs(ex.created))));
    }
    function openExport(ex) {
        const close = () => { video.pause(); if (sp) sp.stop(); overlay.remove(); document.removeEventListener("keydown", onKey); };
        const onKey = (e) => { if (e.key === "Escape") close(); };
        const video = h("video", { controls: true, autoplay: true, loop: true, src: ex.url || T.studio.viewUrl(ex.file), style: "width:100%;max-height:62vh;background:#000;border-radius:6px" });
        // 0.56: a take made larger (RelayVSR) plays like its take: the short version, the long one on demand
        // 0.57: a take of another project (the queue's finished list): its record given, its parts from it alone
        const record = ex.record || (ex.take ? recordAny(ex.take) : null);
        const sp = record ? spanPlayer(video, record, record.clip, ex.record ? recordSpan(ex.record) : null) : null;
        const overlay = h("div", { class: "tk-modal", style: ex.z ? `z-index:${ex.z}` : null, onclick: (e) => { if (e.target === overlay) close(); } },
            h("div", { class: "tk-box" },
                h("div", { class: "tk-box-head" }, h("b", {}, ex.title || `${ex.name}.mp4`),
                    h("span", { class: "hint" }, ex.hint != null ? ex.hint : _t("takes.clips_1_to", { v0: ex.branch_name || "", clips: ex.clips, v2: ex.size ? ex.size.join(" × ") : "", v3: whenMs(ex.created) })),
                    h("span", { style: "flex:1" }),
                    ex.infos ? h("button", { title: _t("takes.how_the_video_was_made_clips"), onclick: () => window.open(T.studio.infosUrl(ex.infos), "_blank") }, "infos") : null,
                    sp ? sp.button : null,
                    h("button", { onclick: close }, _t("takes.close"))),
                sp ? h("div", { class: "tk-span-view" }, video, sp.controls) : video));
        document.body.append(overlay);
        document.addEventListener("keydown", onKey);
    }

    // an empty cell of the master line: the clip of the master plan, generated once, in order (the first one only)
    function cellCard(cell) {
        const clip = cell.clip || {};
        const br = branchesList().find((b) => b.id === cell.branch) || {};
        const du = br.draft_upscale && br.draft_upscale.takes ? br.draft_upscale.takes[String(cell.index)] : null;
        if (du) {
            const video = du.has_preview && T.studio && T.studio.draftPreviewUrl
                ? thumbVideo(`du:${cell.branch}:${cell.index}`, () => {
                    const v = h("video", { muted: true, loop: true, playsinline: true, preload: "metadata", src: T.studio.draftPreviewUrl(cell.branch, cell.index) });
                    v.muted = true;
                    v.addEventListener("loadeddata", () => {
                        const seek = du.context ? Math.min(du.context / 24 + 0.15, (v.duration || 1) / 2) : Math.min(0.5, (v.duration || 1) / 3);
                        try { v.currentTime = seek; } catch (_) { /* ignore */ }
                    }, { once: true });
                    return v;
                })
                : null;
            const w0 = du.width || (br.draft_upscale.source_size || [0, 0])[0];
            const h0 = du.height || (br.draft_upscale.source_size || [0, 0])[1];
            const title = cell.active
                ? _t("takes.draft_upscale_cell_title", { index: cell.index, w0, h0, w: br.width, h: br.height })
                : _t("takes.draft_upscale_cell_later", { index: cell.index, before: cell.index - 1, w0, h0, w: br.width, h: br.height });
            return h("div", { class: `tk-card tk-cell tk-cell-draft${cell.active ? " active" : ""}`, "data-cell": `${cell.branch}:${cell.index}`, "data-draft-upscale": "1",
                style: `left:${cell.x}px;top:${cell.y}px;width:${COLW}px;height:${CARD_H}px`,
                title,
                onclick: () => { if (!T.dragged && cell.active) openLaunch({ mode: "line", index: cell.index, after: cell.after, branch: cell.branch }); },
                onmouseenter: () => { if (video && video.src) { video.muted = !T.soundOnHover; video.play().catch(() => { video.muted = true; video.play().catch(() => {}); }); } },
                onmouseleave: () => { if (video) video.pause(); } },
                h("div", { class: "tk-thumb" },
                    video || h("span", { class: "hint" }, _t("takes.no_preview")),
                    h("span", { class: "tk-draft-tag" }, _t("takes.draft_upscale_tag")),
                    h("span", { class: "tk-draft-res" }, `${w0}×${h0} → ${br.width}×${br.height}`),
                    h("span", { class: "tk-draft-act" }, cell.active ? "▶" : "🔒")),
                h("div", { class: "tk-meta" },
                    h("span", {}, `${cell.index} ${clip.continue && cell.index > 1 ? "↪ " : ""}${clip.name || ""}`),
                    h("span", { class: "hint" }, clipLength(clip.frames))),
                planButton(cell.index, null, { branch: cell.branch }));
        }
        const src = sourceThumb(cell.index, cell.branch, "", true);     // an edited video: the slice this clip edits (0.52.4: every cell)
        return h("div", { class: `tk-card tk-cell${cell.active ? " active" : ""}${src ? " has-src" : ""}`, "data-cell": `${cell.branch}:${cell.index}`,
            style: `left:${cell.x}px;top:${cell.y}px;width:${COLW}px;height:${CARD_H}px`,
            title: cell.active ? _t("takes.line_cell_title", { index: cell.index }) + (src ? "\n" + _t("takes.edit_source_hint") : "")
                : _t("takes.line_cell_later", { index: cell.index, before: cell.index - 1 }),
            onclick: () => { if (!T.dragged && cell.active) openLaunch({ mode: "line", index: cell.index, after: cell.after, branch: cell.branch }); },
            onmouseenter: () => srcHover(src, true), onmouseleave: () => srcHover(src, false) },
            src,
            h("div", { class: "tk-plus" }, cell.active ? "▶" : ""),
            h("div", { class: "hint" }, `${cell.index} ${clip.continue && cell.index > 1 ? "↪ " : ""}${clip.name || ""}`),
            h("div", { class: "hint tk-cell-label" }, _t("takes.line_cell_label")),
            planButton(cell.index, null, { branch: cell.branch }));
    }
    function placeholderCard(ph, p) {
        const index = ph.index;
        const src = sourceThumb(index, ph.branch);
        return h("div", { class: `tk-card tk-placeholder${src ? " has-src" : ""}`, "data-branch": ph.branch, style: `left:${ph.x}px;top:${ph.y}px;width:${COLW}px;height:${CARD_H}px`,
            title: _t("takes.generate_clip_1_of_this_branch") + (src ? "\n" + _t("takes.edit_source_hint") : ""),
            onclick: () => { if (!T.dragged) launchNext(1, null, ph.branch); }, onmouseenter: () => srcHover(src, true), onmouseleave: () => srcHover(src, false) },
            src, h("div", { class: "tk-plus" }, "+"), h("div", { class: "hint" }, _t("takes.generate")),
            planButton(index, null, { branch: ph.branch }));
    }

    // ---------------------------------------------------------------- zoom and pan
    function loadViewPrefs() {
        try {
            const v = JSON.parse(localStorage.getItem("h3clipplan.view") || "{}");
            T.mapCorner = ["tl", "tr", "bl", "br"].includes(v.mapCorner) ? v.mapCorner : "br";
            T.mapOpen = v.mapOpen !== false;
            T.paneOpen = v.paneOpen !== false;
        } catch (_) { /* storage unavailable */ }
        if (!T.mapCorner) T.mapCorner = "br";
        if (T.mapOpen === undefined) T.mapOpen = true;
        if (T.paneOpen === undefined) T.paneOpen = true;
        if (!T.zoom) T.zoom = { z: 1, sx: 0, sy: 0 };
    }
    function saveViewPrefs() {
        try { localStorage.setItem("h3clipplan.view", JSON.stringify({ mapCorner: T.mapCorner, mapOpen: T.mapOpen, paneOpen: T.paneOpen })); } catch (_) { /* ignore */ }
    }
    function viewBar() {
        // 0.52.1: « New branch » always in view, above the graph
        return h("div", { class: "tk-viewbar" },
            h("button", { class: "small tk-newbranch", onclick: newBranch }, _t("takes.new_branch")),
            h("button", { class: "small", onclick: () => fitView() }, _t("takes.fit")),
            h("button", { class: "small", onclick: () => setZoom(1) }, "100 %"),
            h("span", { class: "hint", id: "tkZoomLabel" }, `${Math.round(T.zoom.z * 100)} %`),
            h("span", { class: "hint" }, _t("takes.wheel_up_down_shift_wheel_zoom")),
            h("span", { style: "flex:1" }));
    }
    // the viewport scrolls natively: vertical scrollbar only, horizontal by dragging (clamped by the browser)
    function viewParts() {
        const vp = document.querySelector("#takesView .tk-viewport");
        return vp ? { vp, sizer: vp.querySelector(".tk-sizer"), canvas: vp.querySelector(".tk-canvas") } : null;
    }
    // 0.52.1: scrolls the view so that a branch (just made) is at the top, its header under the clip names
    function showBranch(id) {
        const band = ((T.graph && T.graph.bands) || []).find((b) => b.branch && b.branch.id === id);
        const parts = viewParts();
        if (!band || !parts) return false;
        const z = T.zoom.z || 1;
        T.zoom.sy = Math.max(0, (band.y - TOP - 4) * z);
        parts.vp.scrollTop = T.zoom.sy;
        T.zoom.sy = parts.vp.scrollTop;
        stickPanes();
        return true;
    }
    function applyView(canvas, keep) {
        const parts = viewParts();
        if (!parts || !T.graphSize) return;
        const { vp, sizer } = parts;
        const c = canvas || parts.canvas;
        const z = T.zoom.z, [w, hh] = T.graphSize;
        c.style.transform = `scale(${z})`;
        const topLayer = parts.vp.querySelector(".tk-topcanvas");
        if (topLayer) topLayer.style.transform = `scale(${z})`;
        const pinLayer = parts.vp.querySelector(".tk-pincanvas");
        if (pinLayer) pinLayer.style.transform = `scale(${z})`;
        sizer.style.width = `${Math.ceil(w * z) + (T.extraRight || 0)}px`;     // extraRight: room beside the launch panel
        // the lowest card can be scrolled up to the top of the view (under the clip names), and no further
        const limit = Math.max(0, (lowestTop() - TOP - 4) * z);
        sizer.style.height = `${Math.ceil(limit + vp.clientHeight)}px`;
        if (!vp.clientWidth) return;              // 0.54.1: hidden: the view is put back when it is shown again
        if (keep !== false) { vp.scrollLeft = T.zoom.sx || 0; vp.scrollTop = T.zoom.sy || 0; }
        T.zoom.sx = vp.scrollLeft; T.zoom.sy = vp.scrollTop;
        stickPanes(c);
        placeMinimap();
        if (T.graph) drawMinimap();
        const label = document.getElementById("tkZoomLabel");
        if (label) label.textContent = `${Math.round(z * 100)} %`;
    }
    // keeps the frozen panes in view: they move by the scroll, in canvas units (the canvas is scaled by the zoom)
    function stickPanes(canvas) {
        const parts = viewParts();
        if (!parts) return;
        const { vp } = parts, c = canvas || parts.canvas, z = T.zoom.z || 1;
        if (!c) return;
        const x = vp.scrollLeft / z;
        // a branch card stays at the top of the view while its band is there (0.51), pushed up by the next one, never
        // out of its band. 0.52.1: while it stays, it is moved into the pinned layer (kept in place by the browser, so
        // it does not jiggle); before and after, it is in the canvas at its place, or at the bottom of its band
        const top = vp.scrollTop / z + TOP + 4;
        const pin = vp.querySelector(".tk-pincanvas");
        const head = vp.querySelector(".tk-head-labels");
        const band = head ? headLabelsFor(vp.scrollTop / z + TOP - 6) : null;
        if (head && band && T.headBand !== band.branch.id) {
            T.headBand = band.branch.id;
            head.replaceChildren(...bandLabels(band.branch.id, columnCount(plan())));
            head.style.borderLeftColor = band.branch.color;
        }
        for (const row of c.querySelectorAll(".tk-band-labels"))
            row.style.visibility = head && row.dataset.branch === T.headBand ? "hidden" : "";
        for (const el of [...c.querySelectorAll(".tk-stick-x"), ...vp.querySelectorAll(".tk-topcanvas .tk-stick-x"),
            ...(pin ? pin.querySelectorAll(".tk-stick-x") : [])]) {
            if (pin && el.dataset.y !== undefined && el.classList.contains("tk-band-head") && !el.contains(document.activeElement)) {
                const y0 = Number(el.dataset.y), room = Number(el.dataset.h) - el.offsetHeight, d = top - y0;
                const pinned = d > 0 && d < room;
                const home = pinned ? pin : c;
                if (el.parentNode !== home) home.append(el);
                el.style.top = `${pinned ? TOP + 4 : d >= room && room > 0 ? y0 + room : y0}px`;
                el.classList.toggle("tk-pinned", pinned);
            }
            el.style.transform = x ? `translateX(${x}px)` : "";
        }
    }
    function setZoom(z) { T.zoom = { z, sx: 0, sy: 0 }; applyView(); }
    function fitView() {
        const parts = viewParts();
        if (!parts || !T.graphSize) return;
        setZoom(Math.max(0.25, Math.min(1, parts.vp.clientWidth / T.graphSize[0])));
    }
    function bindViewport(vp) {
        vp.addEventListener("scroll", () => {
            if (!vp.clientWidth) return;          // 0.54.1: a hidden view (the plan screen) is not where the user is
            T.zoom.sx = vp.scrollLeft; T.zoom.sy = vp.scrollTop; stickPanes(); mapFrame();
        });
        vp.addEventListener("wheel", (e) => {
            if (!e.shiftKey) return;              // the wheel scrolls up and down; Shift + wheel zooms
            e.preventDefault();
            const delta = e.deltaY || e.deltaX;   // some browsers turn Shift + wheel into a horizontal delta
            if (!delta) return;
            const rect = vp.getBoundingClientRect();
            const mx = e.clientX - rect.left, my = e.clientY - rect.top;
            const z = T.zoom.z;
            const z2 = Math.max(0.25, Math.min(2, z * (delta < 0 ? 1.12 : 1 / 1.12)));
            if (z2 === z) return;
            const cx = (vp.scrollLeft + mx) / z, cy = (vp.scrollTop + my) / z;
            T.zoom.z = z2;
            applyView(null, false);
            vp.scrollLeft = cx * z2 - mx;
            vp.scrollTop = cy * z2 - my;
            T.zoom.sx = vp.scrollLeft; T.zoom.sy = vp.scrollTop;
            mapFrame();
        }, { passive: false });
        // a drag must not end as a click (choose a take, generate, + prise…)
        vp.addEventListener("click", (e) => { if (T.dragged) { e.stopPropagation(); e.preventDefault(); } }, true);
        vp.addEventListener("mousedown", (e) => {
            if (e.button !== 0 || e.target.closest("input, textarea, select")) return;
            if (e.offsetX > vp.clientWidth && e.target === vp) return;   // vertical scrollbar
            e.preventDefault();   // no text or image selection while dragging
            const start = { x: e.clientX, sx: vp.scrollLeft };
            T.dragged = false;
            const move = (ev) => {
                const dx = ev.clientX - start.x;
                if (!T.dragged && Math.abs(dx) <= 4) return;
                if (!T.dragged) { T.dragged = true; vp.classList.add("dragging"); }
                vp.scrollLeft = start.sx - dx;   // horizontal only; the browser clamps at both ends
                stickPanes();
            };
            const up = () => {
                window.removeEventListener("mousemove", move);
                window.removeEventListener("mouseup", up);
                vp.classList.remove("dragging");
                setTimeout(() => { T.dragged = false; }, 0);
            };
            window.addEventListener("mousemove", move);
            window.addEventListener("mouseup", up);
        });
    }

    // ---------------------------------------------------------------- minimap (overview of the whole graph)
    const MAP_W = 260, MAP_H = 160;
    const CORNERS = { tl: _t("takes.top_left"), tr: _t("takes.top_right"), bl: _t("takes.bottom_left"), br: _t("takes.bottom_right") };
    function minimap() {
        if (!T.mapOpen) {
            return h("button", { class: `tk-map-icon c-${T.mapCorner}`, title: _t("takes.show_the_overview"), onclick: () => { T.mapOpen = true; saveViewPrefs(); renderTakes(); } }, "▦");
        }
        const cv = h("canvas", { class: "tk-map-canvas" });
        const frame = h("div", { class: "tk-map-frame" });
        const menu = h("div", { class: "tk-map-menu", hidden: true },
            h("div", { class: "hint" }, "position :"),
            ...Object.entries(CORNERS).map(([k, label]) => h("button", { class: `small ${T.mapCorner === k ? "on" : ""}`, onclick: (e) => { e.stopPropagation(); T.mapCorner = k; saveViewPrefs(); renderTakes(); } }, label)));
        const box = h("div", { class: `tk-map c-${T.mapCorner}` },
            h("div", { class: "tk-map-head" },
                h("button", { class: "tk-map-btn", title: _t("takes.position_of_the_overview"), onclick: (e) => { e.stopPropagation(); menu.hidden = !menu.hidden; } }, "⚙"),
                h("span", { class: "hint" }, _t("takes.overview")), h("span", { style: "flex:1" }),
                h("button", { class: "tk-map-btn", title: _t("takes.minimize"), onclick: (e) => { e.stopPropagation(); T.mapOpen = false; saveViewPrefs(); renderTakes(); } }, "✕")),
            h("div", { class: "tk-map-body" }, cv, frame), menu);
        const body = box.querySelector(".tk-map-body");
        const centre = (ev) => {
            const parts = viewParts();
            if (!parts || !T.mapScale) return;
            const r = cv.getBoundingClientRect(), [ox, oy] = T.mapOffset || [0, 0];
            const gx = (ev.clientX - r.left - ox) / T.mapScale, gy = (ev.clientY - r.top - oy) / T.mapScale;
            const { vp } = parts, z = T.zoom.z;
            vp.scrollLeft = gx * z - vp.clientWidth / 2;
            vp.scrollTop = gy * z - vp.clientHeight / 2;
            T.zoom.sx = vp.scrollLeft; T.zoom.sy = vp.scrollTop;
            mapFrame();
        };
        body.addEventListener("mousedown", (e) => {
            if (e.button !== 0) return;
            e.preventDefault();
            centre(e);
            const move = (ev) => centre(ev);
            const up = () => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); };
            window.addEventListener("mousemove", move);
            window.addEventListener("mouseup", up);
        });
        body.addEventListener("wheel", (e) => {
            e.preventDefault();
            const parts = viewParts();
            if (!parts) return;
            const { vp } = parts, z = T.zoom.z;
            const z2 = Math.max(0.25, Math.min(2, z * (e.deltaY < 0 ? 1.12 : 1 / 1.12)));
            if (z2 === z) return;
            const cx = (vp.scrollLeft + vp.clientWidth / 2) / z, cy = (vp.scrollTop + vp.clientHeight / 2) / z;
            T.zoom.z = z2;
            applyView(null, false);
            vp.scrollLeft = cx * z2 - vp.clientWidth / 2;
            vp.scrollTop = cy * z2 - vp.clientHeight / 2;
            T.zoom.sx = vp.scrollLeft; T.zoom.sy = vp.scrollTop;
            mapFrame();
        }, { passive: false });
        return box;
    }
    // in the selection: the take (or the generation waiting) chosen for its clip, in the band of the selection
    function mapSelected(node) {
        const res = T.resolved && T.resolved[node.index];
        const id = node.kind === "ghost" ? node.job.take_id : node.record && node.record.id;
        return !!(res && id && res.chosen === id && node.band === T.resolved.branch);
    }
    function mapColor(node) {
        if (mapSelected(node)) return H3Theme.c("#6aa7ff");
        if (node.kind === "ghost") return node.job.status === "error" ? H3Theme.c("#c0504d") : H3Theme.c("#e8913a");
        const res = T.resolved && T.resolved[node.index];
        if (!res) return H3Theme.c("#5a606c");
        const state = (res.takes[node.record.id] || ["invalid"])[0];
        if (state === "invalid" || state === "stale") return H3Theme.c("#e0b400");
        return H3Theme.c("#5a606c");
    }
    function drawMinimap() {
        const cv = document.querySelector("#takesView .tk-map-canvas");
        if (!cv || !T.graph) return;
        const g = T.graph;
        // the graph alone fills the map, from its top; the frame of the screen may go past its edges (cut there)
        const world = [g.width, g.height];
        const s = Math.min(MAP_W / world[0], MAP_H / world[1]);
        const ox = (MAP_W - world[0] * s) / 2, oy = 0;      // on the top (centred across when the height limits it)
        T.mapScale = s; T.mapOffset = [ox, oy];
        const dpr = window.devicePixelRatio || 1;
        // fixed size box, like ComfyUI: the content is scaled to fit, the box never changes
        cv.width = MAP_W * dpr; cv.height = MAP_H * dpr;
        cv.style.width = `${MAP_W}px`; cv.style.height = `${MAP_H}px`;
        const c = cv.getContext("2d");
        c.setTransform(dpr, 0, 0, dpr, 0, 0);
        c.fillStyle = H3Theme.c("#08090b"); c.fillRect(0, 0, MAP_W, MAP_H);
        c.setTransform(dpr * s, 0, 0, dpr * s, dpr * ox, dpr * oy);
        c.fillStyle = H3Theme.c("#121418"); c.fillRect(0, 0, g.width, g.height);
        for (const band of g.bands || []) {
            c.globalAlpha = 0.16; c.fillStyle = band.branch.color || "#888";
            c.fillRect(0, band.y - 8, g.width, band.h + 16);
            c.globalAlpha = 1; c.fillRect(0, band.y - 8, 3 / s, band.h + 16);
        }
        const hl = T.highlight || null;
        c.lineWidth = 1.2 / s;
        for (const e of g.edges) {
            const a = g.byKey[e.from], b = g.byKey[e.to];
            if (!a || !b) continue;
            const on = hl && a.record && b.record && hl.has(a.record.id) && hl.has(b.record.id);
            const sel = mapSelected(a) && mapSelected(b);
            c.lineWidth = (on || sel ? 3 : 1.2) / s;
            c.strokeStyle = on ? H3Theme.c("#ffffff") : sel ? H3Theme.c("#6aa7ff") : H3Theme.c("#59607066");
            c.beginPath(); c.moveTo(a.x + COLW, a.y + CARD_H / 2); c.lineTo(b.x, b.y + CARD_H / 2); c.stroke();
        }
        for (const node of g.nodes) {
            c.fillStyle = mapColor(node);
            c.globalAlpha = node.kind === "take" && mapColor(node) === H3Theme.c("#5a606c") ? 0.7 : 1;
            c.fillRect(node.x, node.y, COLW, CARD_H);
            if (mapSelected(node)) {
                c.globalAlpha = 1; c.strokeStyle = H3Theme.c("#cfe0ff"); c.lineWidth = 2 / s;
                c.strokeRect(node.x, node.y, COLW, CARD_H); c.lineWidth = 1.2 / s;
            }
            if (hl && node.record && hl.has(node.record.id)) {
                c.globalAlpha = 1; c.strokeStyle = H3Theme.c("#ffffff"); c.lineWidth = 3 / s;
                c.strokeRect(node.x, node.y, COLW, CARD_H); c.lineWidth = 1.2 / s;
            }
        }
        c.globalAlpha = 1;
        c.setLineDash([4 / s, 3 / s]); c.strokeStyle = H3Theme.c("#8a90a0"); c.lineWidth = 1 / s;
        for (const ph of [...(g.placeholders || []), ...(g.cells || [])]) c.strokeRect(ph.x, ph.y, COLW, CARD_H);
        c.setLineDash([]);
        mapFrame();
    }
    if (typeof document !== "undefined") document.addEventListener("h3theme", () => drawMinimap());
    function mapFrame() {
        const frame = document.querySelector("#takesView .tk-map-frame");
        const parts = viewParts();
        if (!frame || !parts || !T.mapScale || !T.graphSize) return;
        const { vp } = parts, z = T.zoom.z, s = T.mapScale, [ox, oy] = T.mapOffset || [0, 0];
        // the frame of the screen, cut by the edges of the map (the map body hides what goes past)
        Object.assign(frame.style, { left: `${ox + vp.scrollLeft / z * s}px`, top: `${oy + vp.scrollTop / z * s}px`,
            width: `${vp.clientWidth / z * s}px`, height: `${vp.clientHeight / z * s}px` });
    }
    // the top of the lowest card (or folded band): the view scrolls down until it reaches the top of the screen
    function lowestTop() {
        const g = T.graph;
        if (!g) return 0;
        const tops = [...g.nodes.map((n) => n.y), ...(g.slots || []).map((n) => n.y), ...(g.placeholders || []).map((n) => n.y), ...(g.cells || []).map((n) => n.y),
            ...(g.bands || []).filter((b) => b.folded).map((b) => b.y)];
        return tops.length ? Math.max(...tops) : 0;
    }
    // keep the minimap inside the visible part, clear of the scrollbar
    function placeMinimap() {
        const parts = viewParts();
        const box = document.querySelector("#takesView .tk-map, #takesView .tk-map-icon");
        if (!parts || !box) return;
        const bar = parts.vp.offsetWidth - parts.vp.clientWidth;
        box.style.setProperty("--bar", `${bar}px`);
        const room = parts.vp.parentElement.clientHeight;
        box.classList.toggle("squeezed", box.classList.contains("tk-map") && room < 120);
    }

    // ---------------------------------------------------------------- side pane: assembled videos (Encore)
    function videoPane(p) {
        const def = defBranch();
        const exps = (T.exports || []).filter((e) => !e.removed);   // a deleted branch takes its videos away (until restored)
        const asmJobs = T.jobs.filter((j) => j.kind === "assemble" && j.status !== "done");
        if (!exps.length && !asmJobs.length) return null;
        const count = exps.length;
        if (!T.paneOpen) {
            // an assembly waiting or running shows on the folded tab: launching one is never without a sign
            const busy = asmJobs.filter((j) => j.status === "queued" || j.status === "running");
            const run = busy.find((j) => j.status === "running");
            return h("div", { class: "tk-pane folded", title: _t("takes.show_the_assembled_videos"), onclick: () => { T.paneOpen = true; saveViewPrefs(); renderTakes(); } },
                h("div", { class: "tk-pane-tab" }, _t("takes.videos_2", { count })),
                busy.length ? h("div", { class: "tk-pane-busy", id: "tkAssembleState" }, run ? _t("takes.assembly_state", { state: ghostLabel(run) }) : _t("takes.assemblies_waiting", { count: busy.length })) : null);
        }
        const list = h("div", { class: "tk-pane-list" });
        const branches = branchesList();
        const known = new Set(branches.map((b) => b.id));
        const groups = branches.map((br) => ({ br, id: br.id }));
        if (exps.some((e) => !known.has(e.branch || def)) || asmJobs.some((j) => !known.has(j.branch || def))) groups.push({ br: { name: _t("takes.others"), color: "#888" }, id: null });
        for (const g of groups) {
            const mine = (x) => (g.id === null ? !known.has(x.branch || def) : (x.branch || def) === g.id);
            const jobs = asmJobs.filter(mine);
            const vids = nestUpscaled(exps.filter(mine).sort((a, b) => (b.created || 0) - (a.created || 0)));
            if (!jobs.length && !vids.length) continue;
            list.append(h("div", { class: "tk-pane-group" }, h("i", { class: "tk-branch-dot", style: `background:${g.br.color || "#888"}` }), g.br.name || g.id));
            for (const job of jobs) list.append(paneJob(job));
            for (const ex of vids) list.append(paneVideo(ex));
        }
        const pane = h("div", { class: "tk-pane" },
            h("div", { class: "tk-pane-head" },
                h("b", {}, _t("takes.videos", { count })), h("span", { style: "flex:1" }),
                h("button", { class: "small", title: _t("takes.fold_the_panel"), onclick: () => { T.paneOpen = false; saveViewPrefs(); renderTakes(); } }, "▸")),
            list);
        list.addEventListener("scroll", () => { T.paneScroll = list.scrollTop; });
        requestAnimationFrame(() => { list.scrollTop = T.paneScroll || 0; });
        return pane;
    }
    // 0.55: the videos made ×f right under the one they come from (an orphan stays at its place)
    function nestUpscaled(vids) {
        const names = new Set(vids.map((e) => e.name));
        const kids = {};
        for (const e of vids) if (e.vsr && names.has(e.vsr_of)) (kids[e.vsr_of] = kids[e.vsr_of] || []).push(e);
        const out = [];
        for (const e of vids) {
            if (e.vsr && names.has(e.vsr_of)) continue;
            out.push(e);
            for (const k of kids[e.name] || []) out.push(k);
        }
        return out;
    }
    function paneJob(job) {
        const pct = job.progress ? Math.round(100 * job.progress.value / Math.max(1, job.progress.max)) : 0;
        const live = job.status === "queued" || job.status === "running";
        return h("div", { class: `tk-pane-item tk-pane-job ${job.status}`, "data-job": job.id },
            h("div", { class: "tk-pane-thumb" }, h("span", { class: "tk-ghost-icon" }, job.status === "queued" ? "⏳" : job.status === "error" ? "✖" : "▶")),
            h("div", { class: "tk-pane-meta" }, h("div", {}, job.vsr ? _t("vsr.pane_job", { scale: job.vsr, name: job.vsr_of || "" }) : _t("takes.assembly")), h("div", { class: "hint tk-ghost-label" }, ghostLabel(job)),
                h("div", { class: "tk-progress", hidden: job.status !== "running" || null }, h("i", { style: `width:${pct}%` })),
                live ? h("button", { class: "small danger", onclick: () => cancelJob(job) }, _t("takes.cancel")) : null,
                job.status === "error" ? h("button", { class: "small", onclick: () => { T.jobs = T.jobs.filter((j) => j !== job); T.studio.removeJob(job.id).catch(() => {}); renderTakes(); } }, _t("takes.remove")) : null));
    }
    T.deleteExport = (ex) => deleteExport(ex);
    function exportTakes(ex) { return new Set(Object.values(ex.takes || {})); }
    function setHighlight(ids) {
        T.highlight = ids;
        for (const el of document.querySelectorAll("#takesView .tk-card.tk-hl")) el.classList.remove("tk-hl");
        if (ids) for (const id of ids) { const el = document.querySelector(`#takesView .tk-card[data-take="${CSS.escape(id)}"]`); if (el) el.classList.add("tk-hl"); }
        drawMinimap();
    }
    function centreOnTake(id) {
        if (T.graph && !T.graph.byKey["t:" + id]) {
            const record = Object.values(T.takes || {}).flat().find((r) => r.id === id);
            if (record && isFolded(branchOfRecord(record))) { setFolded(branchOfRecord(record), false); }
        }
        const node = T.graph && T.graph.byKey["t:" + id];
        const parts = viewParts();
        if (!node || !parts) { toast(_t("takes.this_take_is_not_shown_in")); return; }
        const { vp } = parts, z = T.zoom.z;
        vp.scrollLeft = (node.x + COLW / 2) * z - vp.clientWidth / 2;
        vp.scrollTop = (node.y + CARD_H / 2) * z - vp.clientHeight / 2;
        T.zoom.sx = vp.scrollLeft; T.zoom.sy = vp.scrollTop;
        mapFrame();
    }
    function paneVideo(ex) {
        const video = thumbVideo("x:" + ex.file, () => {
            const v = h("video", { muted: true, loop: true, playsinline: true, preload: "metadata", src: T.studio.viewUrl(ex.file) });
            v.addEventListener("loadeddata", () => { if (v.paused) v.currentTime = Math.min(0.5, (v.duration || 1) / 3); }, { once: true });
            return v;
        });
        const last = ex.takes && ex.takes[String(ex.clips)];
        return h("div", { class: `tk-pane-item${ex.vsr ? " tk-pane-sub" : ""}`, "data-export": ex.name, title: _t("takes.mp4_clips_1_to_click_play", { name: ex.name, clips: ex.clips }),
            ondblclick: () => openExport(ex),
            onmouseenter: () => { setHighlight(exportTakes(ex)); video.muted = !T.soundOnHover; video.currentTime = 0; video.play().catch(() => { video.muted = true; video.play().catch(() => {}); }); },
            onmouseleave: () => { setHighlight(null); video.pause(); video.currentTime = Math.min(0.5, (video.duration || 1) / 3); } },
            h("div", { class: "tk-pane-thumb" }, video),
            h("div", { class: "tk-pane-meta" },
                h("div", { class: "tk-pane-name" }, h("i", { class: "tk-branch-dot", style: `background:${branchColor(ex.branch || defBranch())}` }),
                    ex.vsr ? h("span", { class: "tk-vsr-badge inline", title: _t("vsr.export_badge_title", { scale: ex.vsr, name: ex.vsr_of || "" }) }, "×" + ex.vsr) : null, ex.name),
                h("div", { class: "hint" }, `${whenMs(ex.created)} · clips ${ex.first || 1}–${ex.clips}`),
                h("div", { class: "tk-inline" },
                    last ? h("button", { class: "small", title: _t("takes.center_the_view_on_the_last"), onclick: (e) => { e.stopPropagation(); centreOnTake(last); } }, _t("takes.takes")) : null,
                    ex.vsr ? null : h("button", { class: "small tk-export-vsr", title: _t("vsr.title_export"), onclick: (e) => { e.stopPropagation(); vsrDialog({ exp: ex }); } }, "⤢"),
                    h("button", { class: "small tk-export-del", title: _t("takes.delete_video_title"), onclick: (e) => { e.stopPropagation(); deleteExport(ex); } }, "🗑"))));
    }
    // 0.53.1: an assembled video into the project's trash (its takes stay)
    async function deleteExport(ex) {
        if (!(await H3Dialog.confirm(_t("takes.delete_video_confirm", { name: `${ex.name}.mp4` }), { ok: _t("takes.delete_video_ok"), danger: true }))) return;
        try {
            const out = await T.studio.deleteExport(ex.file);
            T.exports = out.exports || [];
            toast(_t("takes.video_deleted", { name: `${ex.name}.mp4` }));
            renderTakes();
        } catch (err) { alert(err.message); }
    }
    loadViewPrefs();
    window.addEventListener("resize", () => { if (document.querySelector("#takesView .tk-viewport")) applyView(null, true); else if (document.querySelector("#takesView .tk-map-canvas")) drawMinimap(); });

    function dependents(job) {
        const out = [];
        const walk = (j) => {
            for (const d of T.jobs) {
                if (d.kind === "clip" && d.clip === j.clip + 1 && d.parentToken === j.token && (d.status === "queued" || d.status === "running") && !out.includes(d)) {
                    out.push(d);
                    walk(d);
                }
            }
        };
        walk(job);
        return out;
    }
    async function cancelJob(job) {
        const deps = dependents(job);
        let targets = [job];
        if (deps.length) {
            if (!await H3Dialog.confirm(_t("takes.waiting_generation_s_continue_this_take", { length: deps.length, v1: [...new Set(deps.map((d) => d.clip))].join(", ") }))) return;
            targets = [job, ...deps];
        }
        try { applyStudioJobs(await T.studio.cancel(targets.map((j) => j.id))); } catch (e) { alert(e.message); }
        T.jobs = T.jobs.filter((j) => !targets.includes(j));
        renderTakes();
    }

    // wanted: {refs: {name: {image?: digest|null, voice?: digest|null}}, size?: [w, h]}
    // chantier A: once a branch has takes, its size, song, video and reference files are fixed (a new reference can
    // still be added); another branch is made to change them. Returns true when the change can be applied.
    const branchHasTakes = (branch) => Object.values(T.takes || {}).some((l) => l.some((r) => !branch || branchOfRecord(r) === branch));
    function frozen(branch, what) {
        alert(_t("takes.branch_frozen", { what }));
        return false;
    }
    async function confirmStartVideo(_sha) {
        await studioEnsureTakes();
        return branchHasTakes(null) ? frozen(null, _t("takes.the_start_video")) : true;
    }
    async function takeCount(index) {
        await studioEnsureTakes();
        return (T.takes[index] || []).length;
    }
    async function changeSong(branch, _path) {
        await studioEnsureTakes();
        return branchHasTakes(branch) ? frozen(branch, _t("takes.the_song")) : true;
    }
    async function changeSize(branch, _w, _hh) {
        await studioEnsureTakes();
        return branchHasTakes(branch) ? frozen(branch, _t("takes.the_picture_size")) : true;
    }
    async function changeRefSize(_branch, _value) {
        return true;          // a generation setting: each take keeps the one it was made with
    }
    function statusText(nTakes) {
        let text = _t("takes.project_take_s", { project: plan().project, nTakes });
        if (T.jobs.some((j) => j.status === "queued" || j.status === "running")) text += T.socketOpen ? _t("takes.live_tracking") : _t("takes.tracking_by_polling_comfyui");
        if (T.loading) text += _t("takes.reading");
        return text;
    }

    // ---------------------------------------------------------------- Encore
    // api: {listTakes, saveSelection, deleteTakes, generate, jobs, cancel, removeJob, savePlan, settings,
    //       digests, viewUrl, openRefs, openSettings, objectInfo}
    function useStudio(api) {
        T.studio = api;
        T.server = {
            takes: () => api.listTakes(),
            saveSelection: (_f, sel) => api.saveSelection(sel),
            deleteTakes: (_f, list) => api.deleteTakes(list),
            viewUrl: (path) => api.viewUrl(path),
            objectInfo: () => api.objectInfo(),
        };
        T.planFile = "plan.json";
        setInterval(() => {
            const active = T.jobs.some((j) => j.status === "queued" || j.status === "running");
            if (active || (!$("takesView").hidden && Date.now() - (T.lastPoll || 0) > 5000)) studioPoll();
        }, 1000);
    }
    // 0.54.1: only when the page shows another project (or opens one): the same project read again (a take deleted, a
    // branch made…) keeps its thumbnails and its view; the takes are read again by the rescan that follows
    function resetProject(name, force = false) {
        if (!force && name && T.resetFor === name) return;
        T.resetFor = name || null;
        Object.assign(T, { thumbs: new Map(), takes: {}, previewInfo: {}, fileSelection: {}, pick: {}, resolved: null, fingerprints: null, jobs: [], exports: [],
            takesProject: null, settings: null, settingsProject: null, error: null, seenDone: new Set() });
        studioPoll();
    }
    async function studioEnsureTakes() {
        if (T.takesProject !== plan().project) await serverScan();
    }
    let selTimer = null;
    function studioSaveSelection() {
        clearTimeout(selTimer);
        const pick = { ...chosenMap(), branch: T.pickBranch || T.resolved?.branch || null };
        const project = T.studio.projectName ? T.studio.projectName() : undefined;
        selTimer = setTimeout(() => T.studio.saveSelection(pick, project).then((listing) => {
            if (project && T.studio.projectName && T.studio.projectName() !== project) return;      // another project is open
            T.fileSelection = { ...pick };
            if (listing && listing.fits) T.fits = listing.fits;
            if (listing && listing.twig && T.studio.setTwig) { T.studio.setTwig(listing.twig); renderTakes(); }
        })
            .catch((e) => toast(_t("takes.selection_not_saved", { message: e.message }))), 250);
    }
    let pollTimer = null, polling = false;
    function studioPollSoon(ms) { clearTimeout(pollTimer); pollTimer = setTimeout(studioPoll, ms || 300); }
    function applyStudioJobs(data) {
        const before = new Map(T.jobs.map((j) => [j.id, j]));
        T.socketOpen = !!data.socket;
        T.jobs = (data.jobs || []).filter((j) => j.status !== "done" || !T.seenDone.has(j.id)).map((j) => {
            const old = before.get(j.id);
            return old ? Object.assign(old, j) : j;
        });
        return T.jobs;
    }
    async function studioPoll() {
        if (!T.studio || polling || !plan()) return;      // before useStudio(): nothing to ask yet
        polling = true;
        T.lastPoll = Date.now();
        try {
            const before = JSON.stringify(T.jobs.map((j) => [j.id, j.status, j.error, j.suspended, j.dispatched])) + T.queuePaused;
            const data = await T.studio.jobs();
            T.queuePaused = !!(data && data.paused);
            applyStudioJobs(data);
            const built = T.jobs.filter((j) => j.kind === "assemble" && j.status === "done" && !T.seenDone.has(j.id));
            if (built.length) {
                for (const j of built) T.seenDone.add(j.id);
                T.jobs = T.jobs.filter((j) => !built.includes(j));
                try { T.exports = (await T.studio.exports()).exports || []; } catch (_) { /* next time */ }
                toast(_t("takes.assembled_video_2", { v0: built.map((j) => j.export).join(", ") }));
                renderTakes();
                return;
            }
            // 0.63: a retake made, the takes after the old one copied after it
            T.seenRetake = T.seenRetake || new Set();
            const retaken = T.jobs.filter((j) => j.retake_of && j.status === "done" && !T.seenRetake.has(j.id));
            if (retaken.length) {
                for (const j of retaken) T.seenRetake.add(j.id);
                try { T.faces = await T.studio.facesState(); T.vsr = await T.studio.vsrState(); } catch (_) { /* next time */ }
                for (const j of retaken) toast(_t("takes.keep_done", { clip: j.clip, count: j.copied || 0 }));
            }
            // 0.61: a take with its faces refined
            const refined = T.jobs.filter((j) => j.kind === "faces" && j.status === "done" && !T.seenDone.has(j.id));
            if (refined.length) {
                for (const j of refined) T.seenDone.add(j.id);
                T.jobs = T.jobs.filter((j) => !refined.includes(j));
                try { T.faces = await T.studio.facesState(); T.vsr = await T.studio.vsrState(); } catch (_) { /* next time */ }
                toast(_t("faces.take_ready", { clip: refined.map((j) => j.clip).join(", ") }));
                renderTakes();
                return;
            }
            // 0.55: a take made larger (RelayVSR)
            const larger = T.jobs.filter((j) => j.kind === "vsr" && j.status === "done" && !T.seenDone.has(j.id));
            if (larger.length) {
                for (const j of larger) T.seenDone.add(j.id);
                T.jobs = T.jobs.filter((j) => !larger.includes(j));
                try { T.vsr = await T.studio.vsrState(); } catch (_) { /* next time */ }
                toast(_t("vsr.take_ready", { count: larger.length }));
                renderTakes();
                return;
            }
            const done = T.jobs.filter((j) => j.status === "done" && j.take && !T.seenDone.has(j.id));
            if (done.length) {
                for (const j of done) T.seenDone.add(j.id);
                T.jobs = T.jobs.filter((j) => j.status !== "done");
                await serverScan();
                // a new take is chosen when it belongs to the branch of the selection (or there is none yet)
                for (const j of done) {
                    const b = branchOfRecord(recordOf(j.clip, j.take));
                    if ((!T.resolved || !T.resolved.branch || T.resolved.branch === b) && !isFolded(b)) choose(j.clip, j.take, true);
                }
                return;
            }
            const after = JSON.stringify(T.jobs.map((j) => [j.id, j.status, j.error, j.suspended, j.dispatched])) + T.queuePaused;   // a new step only changes labels
            if (before !== after) renderTakes();
            else for (const j of T.jobs) if (j.status === "running" || j.status === "queued") updateGhost(j);
        } catch (_) { /* the Studio is restarting: try again */ }
        finally { polling = false; }
    }

    function onShow() {
        if (T.shownProject !== plan().project || T.shownClips !== plan().clips.length) { T.resolved = null; T.shownProject = plan().project; T.shownClips = plan().clips.length; }
        if (T.server && plan() && H3.framesLegal(plan())) serverScan(); else recompute();
    }
    // the launch panel: highlight takes; a new take of a take known by its id (from the plan screen)
    function highlight(ids) { setHighlight(ids && ids.length ? new Set(ids) : null); }
    // the launch panel lies over the right of the screen: the take it starts from is brought into the part left
    // visible (the view goes back where it was when the panel closes)
    let viewBefore = null;
    function revealBeside(takeId, panelWidth) {
        const parts = viewParts();
        const card = takeId ? document.querySelector(`#takesView .tk-card[data-take="${CSS.escape(takeId)}"]`) : null;
        if (!parts || !card) return;
        const r = card.getBoundingClientRect(), vr = parts.vp.getBoundingClientRect();
        const limit = Math.min(vr.right, window.innerWidth - panelWidth) - 24;
        viewBefore = { sx: parts.vp.scrollLeft, sy: parts.vp.scrollTop };
        if (r.right > limit) {
            const want = parts.vp.scrollLeft + r.right - limit, max = parts.vp.scrollWidth - parts.vp.clientWidth;
            // a graph narrower than the view cannot scroll that far: room is added on its right while the panel is open
            if (want > max) { T.extraRight = Math.ceil(want - max); parts.sizer.style.width = `${parts.sizer.offsetWidth + T.extraRight}px`; }
            parts.vp.scrollLeft = want;
            T.zoom.sx = parts.vp.scrollLeft;
            stickPanes();
        }
        if (r.left < vr.left + 8) parts.vp.scrollLeft -= vr.left + 8 - r.left;
    }
    function restoreView() {
        const parts = viewParts();
        if (parts && viewBefore) {
            T.zoom.sx = viewBefore.sx; T.zoom.sy = viewBefore.sy;
            T.extraRight = 0;
            applyView(null, true);           // the sizer back to the graph's width, the scroll back where it was
        }
        viewBefore = null;
    }
    function launchForkById(index, takeId) {
        const record = recordOf(index, takeId);
        if (record) launchFork(index, record);
    }
    window.H3Takes = { render: renderTakes, previewUrl, recompute, showBranch, rescan, onShow, state: T, generate, highlight, launchForkById, predOf, effPred, takeSettings, revealBeside, restoreView,
        recordOf, branchesList: () => branchesList(), clipLength,
        useStudio, resetProject, zoomable, branchHasTakes: (b) => branchHasTakes(b), activeBranch: () => (T.resolved && T.resolved.branch) || null, hideZoom, confirmStartVideo, takeCount, changeSize, changeRefSize, changeSong, branchOfRecord, openExport, refresh: () => studioPoll(),
        vsrDialog: (o) => vsrDialog(o), nestUpscaled: (l) => nestUpscaled(l),
        facesDialog: (r) => facesDialog(r),
        // 0.56: a still thumbnail of a take shows its planned part (not the context, not the end buffer)
        // 0.57: the queue's finished list: a take (its viewer when it is of the project open), a video file
        openTake: (index, id, z) => { if (!recordAny(id)) return false; openViewer(index, id, z); return true; },
        openFile: (ex) => openExport(ex), recordSpan, _layoutForest: layoutForest,
        restThumb: (v, id) => { const r = recordAny(id); v.__span = r ? spanOf(r.clip, r) : null; if (v.__span && !(v.__span.end > v.__span.start)) v.__span = null; restSpan(v); } };
})();
