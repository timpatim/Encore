// ---------------------------------------------------------------------------------------------
// Encore - « Images à retoucher » (0.53): an edited video, frames to fix by hand.
//   1. Encore cuts the exact frames the clips start from (a scene start), end on or pass through (every N s), from
//      the original video at the branch size, in a folder of the project and a zip (encore/retouch.py);
//   2. they are retouched outside Encore (character replaced, style kept…), names unchanged;
//   3. dropped back here, each file becomes an anchor of its clip, after a summary: clipNN_debut → first frame,
//      clipNN_fin → last frame, clipNN_4.500s → keyframe at 4.500 s.
// The plan is the one open in the Plan tab (changes saved as usual). Opened by H3Retouch.open(ctx).
// ---------------------------------------------------------------------------------------------
const H3Retouch = (() => {
    function h(tag, attrs = {}, ...kids) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === undefined || v === null || v === false) continue;
            if (k === "class") node.className = v;
            else if (k === "style") node.style.cssText = v;
            else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
            else if (k === "value") node.value = v;
            else if (k === "checked") node.checked = !!v;
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) node.append(kid instanceof Node ? kid : String(kid));
        return node;
    }
    const _t = (k, v) => H3I18n.t(k, v);
    const K = () => window.H3Studio.kit;
    const num = (x, d = 1) => Number(x).toFixed(d).replace(".", H3I18n.decimal());

    // ------------------------------------------------------------------ pure helpers (tested in node)
    // the frame a file name gives: {clip, kind: first|key|last, at} or null
    function parseName(file) {
        const base = String(file || "").split(/[\\/]/).pop();
        const m = /^clip0*(\d{1,3})_(d[ée]but|start|first|fin|end|last|(\d+(?:[.,]\d+)?)s)(?![0-9a-z])[^.]*\.(png|jpe?g|webp)$/i.exec(base.normalize("NFC"));
        if (!m) return null;
        const clip = Number(m[1]), word = m[2].toLowerCase();
        if (m[3] !== undefined) return { clip, kind: "key", at: Math.round(Number(m[3].replace(",", ".")) * 1000) / 1000 };
        return { clip, kind: /^(d[ée]but|start|first)$/.test(word) ? "first" : "last", at: null };
    }
    const continues = (plan, index) => !!((plan.clips || [])[index - 1] || {}).continue && (index > 1 || !!plan.start_video);
    // the frames to cut for the clips chosen: the last one of each clip, the first one of each scene, one every N s
    // in the long ones (at least 2 N s of new picture), on the 24 fps grid
    function picksFor(plan, clips, { last = true, first = true, every = 0 } = {}) {
        const rows = H3.timeline(plan), out = [];
        for (const index of clips) {
            const row = rows[index - 1];
            if (!row || !H3.editSlice(plan, index)) continue;
            if (first && !continues(plan, index)) out.push({ clip: index, kind: "first" });
            if (every > 0) {
                const visible = 0, secs = row.shown / H3.FPS;      // 0.64: times from the visible start
                if (secs - visible >= 2 * every)
                    for (let t = visible + every; t < secs - 0.25; t += every) out.push({ clip: index, kind: "key", at: Math.round(t * H3.FPS) / H3.FPS });
            }
            if (last) out.push({ clip: index, kind: "last" });
        }
        return out.map((p) => (p.kind === "key" ? { ...p, at: Math.round(p.at * 1000) / 1000 } : p));
    }
    // what dropping `files` ([{name}]) would do to `plan`: [{file, clip, kind, at, ok, replaces, why}]
    function placements(plan, files, isLocked = () => false) {
        const rows = files.map((f) => ({ file: f, ...(parseName(f.name) || { clip: null }) }));
        const slot = (r) => (r.kind === "key" ? `${r.clip}:k:${r.at}` : `${r.clip}:${r.kind}`);
        const last = new Map();
        rows.forEach((r, i) => { if (r.clip) last.set(slot(r), i); });
        for (const [i, r] of rows.entries()) {
            const c = (plan.clips || [])[r.clip - 1];
            if (!r.clip) r.why = _t("retouch.why_name");
            else if (!c) r.why = _t("retouch.why_no_clip", { index: r.clip });
            else if (!H3.editSlice(plan, r.clip)) r.why = _t("retouch.why_not_edited", { index: r.clip });
            else if (isLocked(r.clip - 1)) r.why = _t("retouch.why_locked", { index: r.clip });
            else if (r.kind === "first" && continues(plan, r.clip)) r.why = _t("retouch.why_continues", { index: r.clip });
            else if (r.kind === "key" && !(r.at > 0 && r.at < c.frames / H3.FPS)) r.why = _t("retouch.why_time", { at: num(r.at, 3), secs: num(c.frames / H3.FPS, 2) });
            else if (last.get(slot(r)) !== i) r.why = _t("retouch.why_twice");
            if (r.why) continue;
            const a = c.anchors || {};
            r.replaces = r.kind === "key" ? (a.keyframes || []).some((k) => k && Math.abs((k.at || 0) - r.at) < 0.5 / H3.FPS) : !!a[r.kind];
            r.ok = true;
        }
        // H3's limit: the pictures of a clip with its new anchors (subjects' pictures, then anchors)
        const byClip = new Map();
        for (const r of rows) if (r.ok) byClip.set(r.clip, [...(byClip.get(r.clip) || []), r]);
        for (const [index, list] of byClip) {
            const probe = JSON.parse(JSON.stringify(plan));
            probe.files = probe.files || {};
            list.forEach((r, k) => { probe.files[`__retouch_${k}`] = { kind: "image", file: `__retouch_${k}` }; });
            const c = probe.clips[index - 1];
            place(c, list.map((r, k) => ({ ...r, label: `__retouch_${k}` })));
            const got = H3.clipFiles(probe, c, index);
            const files = got.pictures.length + got.voices.length + 1;
            if (got.pictures.length > H3.MAX_REFS || files > H3.MAX_REF_FILES)
                for (const r of list) { r.ok = false; r.why = _t("retouch.why_refs", { index, count: got.pictures.length, max: H3.MAX_REFS }); }
        }
        return rows;
    }
    // the anchors of a clip with the pictures placed ([{kind, at, label}])
    function place(clip, items) {
        const a = { ...(clip.anchors || {}) };
        for (const r of items) {
            if (r.kind === "key") {
                const keys = (a.keyframes || []).filter((k) => !(k && Math.abs((k.at || 0) - r.at) < 0.5 / H3.FPS));
                a.keyframes = [...keys, { at: r.at, file: r.label }].sort((x, y) => (x.at || 0) - (y.at || 0));
            } else a[r.kind] = r.label;
        }
        clip.anchors = a;
        return clip;
    }
    const what = (r) => (r.kind === "first" ? _t("retouch.kind_first") : r.kind === "last" ? _t("retouch.kind_last") : _t("retouch.kind_key", { at: num(r.at, 3) }));

    // ------------------------------------------------------------------ the window
    // ctx: { plan, index (the clip the window is opened from, or null), isLocked(i0), changed(structural), redraw() }
    function open(ctx) {
        const plan = ctx.plan;
        const edited = (plan.clips || []).map((_c, i) => i + 1).filter((i) => H3.editSlice(plan, i));
        if (!edited.length) { H3Dialog.alert(_t("retouch.none_edited")); return; }
        const locked = (i) => (ctx.isLocked ? ctx.isLocked(i - 1) : false);
        const chosen = new Set(ctx.index && edited.includes(ctx.index) ? [ctx.index] : edited.filter((i) => !locked(i)));
        const opt = { last: true, first: true, everyOn: false, every: 3 };
        const body = h("div", { class: "rt-body" });
        const win = K().modal(_t("retouch.title"), body, { wide: true });
        win.overlay.classList.add("rt-modal");

        // ---- 1. the frames to cut
        const list = h("div", { class: "rt-clips" });
        const count = h("span", { class: "hint rt-count" });
        const result = h("div", { class: "rt-result" });
        const picks = () => picksFor(plan, [...chosen].sort((a, b) => a - b), { last: opt.last, first: opt.first, every: opt.everyOn ? Math.max(0.5, Number(opt.every) || 3) : 0 });
        const recount = () => { const n = picks().length; count.textContent = _t("retouch.count", { count: n }); go.disabled = !n || null; };
        const rows = H3.timeline(plan);
        list.append(...edited.map((i) => {
            const c = plan.clips[i - 1], row = rows[i - 1];
            const box = h("input", { type: "checkbox", checked: chosen.has(i), onchange: (e) => { if (e.target.checked) chosen.add(i); else chosen.delete(i); recount(); } });
            return h("label", { class: "rt-clip", "data-clip": i, title: locked(i) ? _t("retouch.locked_hint") : "" }, box,
                h("b", {}, String(i)), h("span", {}, c.name || ""), h("span", { class: "hint" }, `${num((row.frames - row.context) / H3.FPS)} s`),
                continues(plan, i) ? h("span", { class: "hint", title: _t("retouch.continues_hint") }, "↪") : null,
                locked(i) ? h("span", { class: "hint" }, "🔒") : null);
        }));
        const check = (key, label) => h("label", { class: "rt-opt" }, h("input", { type: "checkbox", "data-opt": key, checked: opt[key], onchange: (e) => { opt[key] = e.target.checked; recount(); } }), label);
        const every = h("input", { type: "number", class: "rt-every", min: "0.5", step: "0.5", value: opt.every, oninput: (e) => { opt.every = e.target.value; recount(); } });
        const go = h("button", { class: "primary rt-go", onclick: async () => {
            go.disabled = true; result.replaceChildren(h("span", { class: "hint" }, _t("retouch.cutting")));
            try {
                const st = window.H3Studio.state;
                const branch = (st.editTarget && st.editTarget.branch) || (st.twig && st.twig.branch);
                const out = await K().post(`${K().base()}/retouch/export`, { branch, plan, picks: picks() });
                const zip = h("a", { class: "rt-zip", href: K().fileUrl(out.zip), download: out.zip.split("/").pop() }, _t("retouch.download_zip"));
                const path = h("code", { class: "rt-folder" }, out.folder_abs);
                result.replaceChildren(h("div", {}, _t("retouch.done", { count: out.files.length, w: out.size[0], h: out.size[1] })),
                    h("div", { class: "tk-inline" }, path, h("button", { class: "small", onclick: () => { navigator.clipboard && navigator.clipboard.writeText(out.folder_abs); K().toast(_t("retouch.copied")); } }, _t("retouch.copy_path")), zip),
                    h("div", { class: "hint" }, _t("retouch.names_hint")));
            } catch (err) { result.replaceChildren(h("span", { class: "rt-err" }, err.message)); }
            recount();
        } }, _t("retouch.cut"));
        body.append(h("div", { class: "card" }, h("h2", {}, _t("retouch.step1")), h("div", { class: "hint" }, _t("retouch.step1_hint")),
            h("div", { class: "rt-row" },
                h("div", {}, h("div", { class: "lab" }, _t("retouch.clips")), h("div", { class: "tk-inline" },
                    h("button", { class: "small", onclick: () => { edited.forEach((i) => chosen.add(i)); list.querySelectorAll("input").forEach((x) => { x.checked = true; }); recount(); } }, _t("retouch.all")),
                    h("button", { class: "small", onclick: () => { chosen.clear(); list.querySelectorAll("input").forEach((x) => { x.checked = false; }); recount(); } }, _t("retouch.none"))), list),
                h("div", { class: "rt-opts" }, h("div", { class: "lab" }, _t("retouch.moments")),
                    check("last", _t("retouch.opt_last")), check("first", _t("retouch.opt_first")),
                    h("label", { class: "rt-opt" }, h("input", { type: "checkbox", "data-opt": "everyOn", checked: opt.everyOn, onchange: (e) => { opt.everyOn = e.target.checked; recount(); } }),
                        _t("retouch.opt_every_a"), every, _t("retouch.opt_every_b")))),
            h("div", { class: "tk-inline" }, go, count), result));

        // ---- 2. the retouched frames, back as anchors
        const drop = h("div", { class: "rt-drop" }, h("div", {}, _t("retouch.drop")),
            h("button", { class: "small", onclick: async () => { const files = await K().pickFiles("image/*", true); if (files.length) review(files); } }, _t("retouch.choose")));
        const summary = h("div", { class: "rt-summary" });
        drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
        drop.addEventListener("dragleave", () => drop.classList.remove("over"));
        drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); const files = [...(e.dataTransfer.files || [])]; if (files.length) review(files); });
        body.append(h("div", { class: "card" }, h("h2", {}, _t("retouch.step2")), h("div", { class: "hint" }, _t("retouch.step2_hint")), drop, summary));
        function review(files) {
            const found = placements(plan, files, (i0) => locked(i0 + 1));
            const good = found.filter((r) => r.ok);
            const apply = h("button", { class: "primary rt-apply", disabled: !good.length || null, onclick: async () => {
                apply.disabled = true;
                try {
                    const paths = await K().importFiles("images", good.map((r) => r.file));
                    const byClip = new Map();
                    good.forEach((r, k) => { if (paths[k]) byClip.set(r.clip, [...(byClip.get(r.clip) || []), { ...r, label: H3Sections.fileLabel(plan, paths[k], "image") }]); });
                    for (const [index, items] of byClip) place(plan.clips[index - 1], items);
                    H3Sections.pruneFiles(plan);
                    ctx.changed(true);
                    if (ctx.redraw) ctx.redraw();
                    K().toast(_t("retouch.placed", { count: good.length }));
                    win.close();
                } catch (err) { if (err.code !== "cancelled") H3Dialog.alert(err.message); apply.disabled = false; }
            } }, _t("retouch.apply", { count: good.length }));
            summary.replaceChildren(h("table", { class: "rt-table" }, found.map((r) => h("tr", { class: r.ok ? "ok" : "no" },
                h("td", {}, r.file.name),
                h("td", {}, r.clip && r.kind ? `${_t("retouch.clip_n", { index: r.clip })} · ${what(r)}` : "—"),
                h("td", { class: "rt-state" }, r.ok ? (r.replaces ? _t("retouch.replaces") : _t("retouch.new")) : r.why)))),
                h("div", { class: "tk-inline" }, apply, h("span", { class: "hint" }, _t("retouch.summary", { ok: good.length, no: found.length - good.length }))));
        }
        recount();
        return { review, win };
    }
    return { parseName, picksFor, placements, place, open };
})();
if (typeof window !== "undefined") window.H3Retouch = H3Retouch;
if (typeof module !== "undefined") module.exports = H3Retouch;
