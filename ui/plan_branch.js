// ---------------------------------------------------------------------------------------------
// Encore - the branch windows (chantier A, lot A2):
//   « + nouvelle branche »: empty, from a plan file, or a duplicate of a branch (without clips, or taking over the
//   clips 1..k of the selection, by reference);
//   « Réglages de la branche »: size, song, reference files, LoRA, upscale; what the takes fix is greyed, with why.
// Works with the helpers of plan_studio.js (H3Studio.kit) and the takes screen (H3Takes).
// ---------------------------------------------------------------------------------------------
(() => {
    function h(tag, attrs = {}, ...kids) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === undefined || v === null || v === false) continue;
            if (k === "class") node.className = v;
            else if (k === "style") node.style.cssText = v;
            else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
            else if (k === "value") node.value = v;
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) node.append(kid instanceof Node ? kid : String(kid));
        return node;
    }
    const _t = (k, v) => H3I18n.t(k, v);
    const K = () => window.H3Studio.kit;
    const S = () => window.H3Studio.state;
    const tk = () => window.H3Takes;

    // the project as the server sees it now: branches, what each one has fixed (branch_states)
    async function project() {
        const data = await K().api(K().base());
        S().branches = data.branches || S().branches;
        return data;
    }
    // a control greyed out with the reason (the server refuses it anyway)
    function frozen(el, why) {
        el.disabled = true;
        el.title = why;
        return el;
    }
    const lock = (why) => h("span", { class: "tk-lock", title: why }, "🔒");

    // ------------------------------------------------------------------ « + nouvelle branche »
    async function create(opts = {}) {
        let data;
        try { data = await project(); } catch (e) { alert(e.message); return; }
        const branches = data.branches || [];
        const twig = S().twig || {};
        // 0.48: « + nouvelle branche » makes an empty branch or one from a plan file; « dupliquer » (branch header)
        // copies a branch, without its clips (its master plan free again) or with the clips 1..k of the selection
        const dup = !!opts.duplicate;
        let how = dup ? (["clips", "upscale"].includes(opts.how) ? opts.how : "copy") : (opts.how === "file" ? "file" : "empty");
        let source = opts.source || twig.branch || (branches[branches.length - 1] || {}).id || null;
        const srcInit = branches.find((b) => b.id === source) || {};
        const srcW0 = Number(srcInit.width) || 960, srcH0 = Number(srcInit.height) || 544;
        // 0.73: default target size for draft upscale — next larger preset of the same ratio (~0.9 MP from 0.5–0.6 MP)
        const pickDefaultTarget = (w0, h0) => {
            const ratio = w0 / h0, all = (K().presets ? K().presets() : []);
            const same = all.filter((p) => Math.abs((p.w / p.h) - ratio) < 0.06 && p.w >= w0 && p.h >= h0 && (p.w > w0 || p.h > h0))
                .sort((a, b) => (a.w * a.h) - (b.w * b.h));
            const targetMp = (w0 * h0 / (K().MPX || 1048576)) < 0.7 ? 0.9 : (w0 * h0 / (K().MPX || 1048576)) * 1.5;
            const best = same.find((p) => p.mp >= targetMp - 0.05) || same[0];
            if (best) return [best.w, best.h];
            const r32 = (x) => Math.max(64, Math.round(x / 32) * 32);
            return [r32(w0 * 1.25), r32(h0 * 1.25)];
        };
        let [tgtW, tgtH] = pickDefaultTarget(srcW0, srcH0);
        const srcUp = srcInit.upscale || {};
        const duCfg = {
            upscaler: srcUp.upscaler || "lbh3d",
            model: srcUp.model || "",
            sharpness: srcUp.sharpness || 1,
            pass2_sigmas: "0.8000, 0.6316, 0.3158, 0",
            pass2_loras: null,
            pass2_sampler: srcUp.pass2_sampler || "",
            lock_audio: true,
        };
        if (dup && K().objectInfo) K().objectInfo().then(() => draw()).catch(() => {});
        const nameIn = h("input", { placeholder: _t("branch.name_auto"), style: "flex:1" });
        // 0.62.5: a branch from a file keeps the media of the selected branch's subjects (same names) and files
        const keepIn = h("input", { type: "checkbox", class: "br-keep-media", checked: true });
        const body = h("div", { class: "br-new" });
        const choice = (value, label, hint) => h("label", { class: `br-opt${how === value ? " on" : ""}` },
            h("input", { type: "radio", name: "brhow", checked: how === value || null, onchange: () => { how = value; draw(); } }),
            h("b", {}, label), hint ? h("span", { class: "hint" }, " — " + hint) : null);
        // 0.49: the clips taken over, in portions that each start a scene: clicking a clip keeps its scene from its
        // start up to it, clicking a clip kept frees it and the rest of its scene
        let keep = null;
        const thumbs = new Map();          // take id → <video>, kept between redraws
        const thumb = (id) => {
            if (thumbs.has(id)) return thumbs.get(id);
            const v = h("video", { muted: true, preload: "metadata", playsinline: true });
            v.muted = true;
            thumbs.set(id, v);
            if (tk() && tk().previewUrl) tk().previewUrl(id).then((url) => {
                if (!url) return;
                v.addEventListener("loadeddata", () => { if (tk().restThumb) tk().restThumb(v, id); else v.currentTime = Math.min(0.5, (v.duration || 1) / 3); }, { once: true });
                v.src = url;
            });
            return v;
        };
        const ranges = (list) => {
            const out = [];
            for (const i of list) { const last = out[out.length - 1]; if (last && last[1] === i - 1) last[1] = i; else out.push([i, i]); }
            return out.map(([a, b]) => (a === b ? String(a) : `${a}→${b}`)).join(", ");
        };
        const draw = () => {
            const src = branches.find((b) => b.id === source) || {};
            const sel = twig.branch === source && twig.leaf ? twig : null;
            const chain = sel ? Object.keys(sel.takes || {}).map(Number).sort((a, b) => a - b) : [];
            const n = Math.max(0, ...chain);          // 0.53.9: the selection may have gaps (clips without a take)
            const cont = (i) => i > 1 && !!(((sel && sel.plan && sel.plan.clips) || [])[i - 1] || {}).continue;
            if (keep === null) keep = new Set(chain);
            const sceneStart = (i) => { let a = i; while (a > 1 && cont(a)) a--; return a; };
            const sceneEnd = (i) => { let b = i; while (b < n && cont(b + 1)) b++; return b; };
            const toggle = (i) => {
                if (keep.has(i)) for (let j = i; j <= sceneEnd(i); j++) keep.delete(j);
                else for (let j = sceneStart(i); j <= i; j++) if (chain.includes(j)) keep.add(j);
                if (how !== "upscale") how = "clips";
                draw();
            };
            const strip = h("div", { class: "br-pick" });
            let before = 0;
            for (const i of chain) {
                if (i > before + 1 && before) strip.append(h("span", { class: "br-gap", title: _t("branch.gap_title", { a: before + 1, b: i - 1 }) }, "⋯"));
                before = i;
                if (i > 1 && !cont(i)) strip.append(h("span", { class: "br-cut", title: _t("plan.new_scene_cut") }, "✂"));
                else if (i > 1) strip.append(h("span", { class: "br-link" }, "→"));
                const on = keep.has(i);
                strip.append(h("button", { class: `br-clip${on ? " on" : ""}`, "data-clip": i,
                    title: on ? _t("branch.clip_kept_title", { index: i }) : _t("branch.clip_free_title", { index: i }), onclick: () => toggle(i) },
                    thumb(sel.takes[i]), h("b", {}, String(i)), h("span", { class: "br-state" }, on ? "✓" : _t("branch.clip_free"))));
            }
            const srcW = Number(src.width) || 960, srcH = Number(src.height) || 544;
            const kept = chain.filter((i) => keep.has(i)), free = Array.from({ length: Math.max(0, ...kept) }, (_v, k) => k + 1).filter((i) => !keep.has(i));
            const pickStrip = h("div", { style: "margin-left:26px" }, strip,
                h("div", { class: "tk-inline" },
                    h("button", { class: "small br-all", onclick: () => { keep = new Set(chain); if (how !== "upscale") how = "clips"; draw(); } }, _t("branch.keep_all"))));
            let duBox = null, duErr = null;
            if (how === "upscale" && n) {
                const ratio = srcW / srcH, mpx = K().MPX || (1024 * 1024);
                const larger = (K().presets ? K().presets() : [])
                    .filter((p) => Math.abs((p.w / p.h) - ratio) < 0.06 && p.w >= srcW && p.h >= srcH && (p.w > srcW || p.h > srcH))
                    .sort((a, b) => (a.w * a.h) - (b.w * b.h));
                const curPreset = larger.find((p) => p.w === tgtW && p.h === tgtH);
                const presetSel = h("select", { class: "br-du-preset", onchange: (e) => {
                    if (e.target.value) { const [w, hh] = e.target.value.split("x").map(Number); tgtW = w; tgtH = hh; draw(); }
                } },
                    h("option", { value: "", selected: !curPreset || null }, curPreset ? _t("studio.presets") : _t("studio.custom")),
                    larger.map((p) => h("option", { value: `${p.w}x${p.h}`, selected: curPreset === p || null },
                        _t("studio.mp_2", { ratio: p.ratio, v1: K().fmtMp(p.mp), w: p.w, h: p.h }))));
                const wIn = h("input", { type: "number", class: "br-du-w", step: 32, min: srcW, value: tgtW, style: "width:84px",
                    onchange: (e) => { const v = Number(e.target.value); if (v >= 64 && v % 32 === 0) { tgtW = v; draw(); } else alert(_t("studio.the_size_must_be_a_multiple")); } });
                const hIn = h("input", { type: "number", class: "br-du-h", step: 32, min: srcH, value: tgtH, style: "width:84px",
                    onchange: (e) => { const v = Number(e.target.value); if (v >= 64 && v % 32 === 0) { tgtH = v; draw(); } else alert(_t("studio.the_size_must_be_a_multiple")); } });
                const updateGo = () => {
                    const s = K().draftUpscaleSummary(duCfg, [srcW, srcH], [tgtW, tgtH]);
                    duErr = s.error || null;
                    go.disabled = !sel || !kept.length || !!duErr;
                };
                const isFree = H3.mode(K().plan()) === "free";
                duBox = h("div", { style: "margin-left:26px;margin-top:8px" },
                    h("div", { class: "tk-inline", style: "margin-bottom:6px" },
                        h("b", {}, _t("branch.upscale_target_size") + " :"), presetSel, wIn, "×", hIn),
                    h("div", { class: "hint", style: "margin-bottom:6px" }, _t("branch.upscale_target_hint", {
                        w0: srcW, h0: srcH, mp0: K().fmtMp(srcW * srcH / mpx),
                        w: tgtW, h: tgtH, mp: K().fmtMp(tgtW * tgtH / mpx),
                    })),
                    K().draftUpscaleEditor(duCfg, [srcW, srcH], [tgtW, tgtH], updateGo, { free: isFree, branch: src }),
                    h("div", { class: "hint", style: "margin-top:6px" }, _t("branch.upscale_locked_notice")));
                const s = K().draftUpscaleSummary(duCfg, [srcW, srcH], [tgtW, tgtH]);
                duErr = s.error || null;
            }
            const copyBox = h("div", { class: "br-sub" },
                choice("copy", _t("branch.without_clips"), _t("branch.without_clips_hint")),
                n
                    ? h("div", {},
                        choice("clips", _t("branch.with_clips"), _t("branch.with_clips_hint")),
                        choice("upscale", _t("branch.upscale_resolution"), _t("branch.upscale_resolution_hint")),
                        (how === "clips" || how === "upscale") ? pickStrip : null,
                        duBox)
                    : h("div", { class: "hint", style: "margin-left:26px" }, _t("branch.with_clips_needs_selection", { name: src.name || "?" })));
            const parts = [
                h("div", { class: "tk-inline" }, h("span", { class: "hint", style: "width:60px" }, _t("branch.name")), nameIn),
                ...(dup ? [copyBox] : [choice("empty", _t("branch.empty"), _t("branch.empty_hint")), choice("file", _t("branch.from_file"), _t("branch.from_file_hint"))]),
            ];
            if (!dup && how === "file" && source)
                parts.push(h("label", { class: "hint br-keep", style: "margin-left:26px" }, keepIn,
                    " " + _t("branch.keep_media", { name: (branches.find((b) => b.id === source) || {}).name || "?" })));
            if ((how === "clips" || how === "upscale") && sel) {
                parts.push(h("div", { class: "hint br-summary", style: "margin-top:6px" }, kept.length
                    ? _t("branch.portions_summary", { kept: ranges(kept), n: kept.length }) : _t("branch.portions_none")));
                if (free.length) parts.push(h("div", { class: "hint br-free" }, _t("branch.portions_free", { free: ranges(free) })));
                if (kept.length) parts.push(h("div", { class: "hint" }, _t("branch.subjects_kept_by_clips")));
            }
            go.disabled = (how === "clips" && (!sel || !kept.length)) || (how === "upscale" && (!sel || !kept.length || !!duErr));
            K().fill(body, parts);
        };
        const go = h("button", { class: "primary", onclick: async () => {
            const label = nameIn.value.trim();
            try {
                let res;
                if (how === "file") {
                    const [file] = await K().pickFiles(".json,application/json");
                    if (!file) return;
                    res = await K().api(`${K().base()}/branches?how=file&filename=${encodeURIComponent(file.name)}&name=${encodeURIComponent(label)}`
                        + (source && keepIn.checked ? `&keep_from=${encodeURIComponent(source)}` : ""), { method: "POST", body: await file.arrayBuffer() });
                } else {
                    const payload = { how, name: label || null };
                    if (how === "copy" || how === "clips" || how === "upscale") payload.source = source;
                    if (how === "clips" || how === "upscale") {
                        const tw = S().twig.takes || {};
                        const kept = [...keep].sort((a, b) => a - b);
                        payload.leaf = tw[kept[kept.length - 1]];
                        payload.keep = kept;
                    }
                    if (how === "upscale") {
                        payload.width = tgtW;
                        payload.height = tgtH;
                        payload.draft_upscale = duCfg;
                    }
                    res = await K().post(`${K().base()}/branches`, payload);
                }
                dlg.close();
                await K().saveIfDirty();
                K().applyProject(res.project);
                if (how === "empty" && !res.copied_from) await settings(res.branch.id, { first: true });
                if (tk()) { await tk().recompute(); setTimeout(() => tk().showBranch && tk().showBranch(res.branch.id), 50); }
                K().toast(_t("branch.created", { name: res.branch.name })
                    + (res.kept ? " — " + _t("studio.media_kept", { subjects: res.kept.subjects, files: res.kept.files }) : ""));
            } catch (e) { alert(e.message); }
        } }, _t("branch.create"));
        draw();
        const title = dup ? _t("branch.duplicate_title", { name: (branches.find((b) => b.id === source) || {}).name || "?" }) : _t("branch.new_branch");
        const mergeBtn = dup && source && window.H3Merge
            ? h("button", { onclick: () => { dlg.close(); window.H3Merge.open(source); } }, _t("takes.merge_branch")) : null;
        const dlg = K().modal(title, h("div", {}, body, h("div", { class: "tk-inline", style: "justify-content:flex-end;margin-top:12px;gap:8px" }, mergeBtn, go)), { wide: dup });
    }

    // ------------------------------------------------------------------ « Réglages de la branche »
    async function settings(id, { first = false } = {}) {
        let data;
        try { data = await project(); } catch (e) { alert(e.message); return; }
        let infoError = null;
        try { await K().objectInfo(); } catch (e) { infoError = e.message; }
        const state = (data.branch_states || {})[id] || { has_takes: false };
        const body = h("div", { class: "tk-refs br-settings" });
        const projectName = S().name;
        let dlg = null;
        const draw = () => {
            const br = K().branchById(id);
            if (!br) return;
            const why = _t("branch.frozen_why", { name: br.name });
            const parts = [];
            if (first) parts.push(h("p", { class: "hint" }, _t("studio.choose_the_size_and_files_of")));
            if (state.has_takes) parts.push(h("p", { class: "hint" }, _t("branch.has_takes_banner")));
            if (infoError) parts.push(h("div", { class: "msgs" }, h("div", { class: "warning" }, _t("studio.model_lists_unavailable_type_the_names", { infoError }))));
            // picture size (fixed by the takes or draft_upscale target) and reference size (a generation setting)
            const sizeLocked = !!(state.has_takes || state.draft_upscale || br.draft_upscale);
            const sizeWhy = state.has_takes ? why : _t("branch.upscale_size_frozen");
            const size = K().sizePicker(Number(br.width), Number(br.height), async (w, hh) => {
                try { await K().putBranch(id, { width: w, height: hh }); } catch (e) { alert(e.message); return false; }
                return true;
            });
            if (sizeLocked) size.querySelectorAll("input,select,button").forEach((el) => frozen(el, sizeWhy));
            parts.push(h("h3", {}, _t("branch.picture")),
                h("div", { class: "tk-row" }, h("label", {}, _t("studio.picture_size")), h("div", { class: "br-size" }, size, sizeLocked ? lock(sizeWhy) : null)),
                h("div", { class: "tk-row" }, h("label", {}, _t("studio.reference_size")), K().refSizePicker(br.ref_image_size || "max", async (value) => {
                    try { await K().putBranch(id, { ref_image_size: value }); } catch (e) { alert(e.message); return false; }
                    return true;
                })));
            // the segment of the project's video this branch uses: shown here, chosen in its master plan
            parts.push(h("h3", {}, _t("branch.video")), planSummary(id, state, why));
            parts.push(h("h3", {}, _t("branch.generation")), generationRows(id, br));
            parts.push(h("div", { class: "hint br-foot" }, _t("branch.other_values"), " ",
                h("button", { class: "small", onclick: () => { if (dlg) dlg.close(); create({ how: "copy", source: id, duplicate: true }); } }, _t("branch.duplicate")), " ",
                window.H3Merge ? h("button", { class: "small", onclick: () => { if (dlg) dlg.close(); window.H3Merge.open(id); } }, _t("takes.merge_branch")) : null));
            K().fill(body, parts);
        };
        draw();
        const br = K().branchById(id) || { name: id };
        return new Promise((resolve) => {
            dlg = K().modal(_t("branch.settings_of", { name: br.name }), body,
                { wide: true, onClose: () => {
                    K().flushSaves(`branch:${projectName}:${id}:`).finally(() => { if (tk()) tk().render(); resolve(); });
                } });
        });
    }

    function planSummary(id, state, why) {
        const box = h("div", { class: "br-plan" });
        K().api(`${K().base()}/plan?branch=${encodeURIComponent(id)}`).then((res) => {
            const p = res.plan || {};
            const sv = p.start_video || p.edit_video;
            const video = !sv ? _t("branch.no_video") : `${p.start_video ? _t("branch.start_video") : _t("branch.edited_video")} · ${Number(sv.start || 0).toFixed(1)}–${sv.end != null ? Number(sv.end).toFixed(1) : "…"} s`;
            const row = (label, value) => h("div", { class: "tk-row" }, h("label", {}, label), h("span", {}, value, state.has_takes ? lock(why) : null));
            const open = h("button", { class: "small", onclick: () => { document.querySelectorAll(".tk-modal").forEach((m) => m.remove()); K().openPlanScreen({ branch: id, leaf: null }); } },
                _t("branch.change_in_master_plan"));
            if (state.has_takes) frozen(open, why);
            K().fill(box, row(_t("branch.segment"), video), sv ? h("div", { class: "tk-row" }, h("label", {}), open) : null);
        }).catch((e) => K().fill(box, h("span", { class: "hint" }, e.message)));
        return box;
    }

    function generationRows(id, br) {
        const box = h("div", { class: "studio-upscale" });
        const row = (label, input, hint) => h("div", { class: "tk-row" }, h("label", {}, label), input, hint ? h("span", { class: "hint" }, hint) : h("span"));
        const saveField = (key, val, immediate = true) => {
            br[key] = val;
            K().saveBranchLater(id, key, () => br[key], (e) => e.message, immediate ? 0 : 250);
        };
        const choice = (key, { none, onAfter } = {}) => {
            const values = K().comboList ? K().comboList(key) : [];
            if (!values.length) {
                const setVal = (v, imm) => { saveField(key, v, imm); if (onAfter) onAfter(); };
                return h("input", { value: br[key] ?? "", oninput: (e) => setVal(e.target.value, false), onchange: (e) => setVal(e.target.value, true) });
            }
            const list = [...values];
            if (br[key] && !list.includes(br[key])) list.unshift(br[key]);
            return h("select", { onchange: (e) => { saveField(key, e.target.value, true); if (onAfter) onAfter(); } },
                none ? h("option", { value: "", selected: !br[key] || null }, none)
                    : (!br[key] ? h("option", { value: "", selected: true, disabled: true }, _t("studio.choose_a_file")) : null),
                list.map((v) => h("option", { value: v, selected: v === br[key] || null }, v)));
        };
        const num = (key, attrs = {}, onAfter) => h("input", {
            type: "number", value: br[key], ...attrs,
            oninput: (e) => { if (e.target.value !== "" && Number.isFinite(Number(e.target.value))) { saveField(key, Number(e.target.value), false); if (onAfter) onAfter(); } },
            onchange: (e) => { saveField(key, Number(e.target.value), true); if (onAfter) onAfter(); },
        });
        K().loraValues().then((values) => {
            const list = K().normStack ? K().normStack(br.loras) : JSON.parse(JSON.stringify(br.loras || []));
            const saveLoras = (_l, imm = false) => {
                br.loras = K().normStack ? K().normStack(list) : list;
                K().saveBranchLater(id, "loras", () => br.loras, (e) => e.message, imm ? 0 : 250);
            };
            const up = K().branchUpscale(br);
            const upLine = h("div", { class: "tk-inline", style: "margin-top:8px" });
            const drawUpLine = () => {
                const curUp = K().branchUpscale(br);
                const sum = curUp.enabled ? K().upscaleSummary(curUp, br) : null;
                K().fill(upLine,
                    h("span", {}, _t("studio.latent_upscale") + " : " + (!curUp.enabled ? _t("studio.upscale_off") : sum.error ? "⚠ " + sum.error : sum.text)),
                    h("button", { class: "small", onclick: () => K().openUpscale(id) }, _t("studio.modify")));
            };
            drawUpLine();
            const tailBox = tailRows(id, br, up);
            const du = br.draft_upscale;
            const duBanner = du ? h("div", { class: "studio-du-locked", style: "margin-bottom:10px" },
                h("div", {}, _t("branch.upscale_branch_summary", { source: du.source_branch_name || du.source_branch || "?", summary: du.summary || "" })),
                h("div", { class: "hint" }, `${du.model || "—"} · sigmas : ${du.pass2_sigmas || ""}`),
                h("div", { class: "hint" }, _t("branch.upscale_future_note"))) : null;
            const dl = (key) => (K().downloadHint && K().comboList ? K().downloadHint(key, K().comboList(key)) : null);
            K().fill(box, duBanner, h("p", { class: "hint" }, _t("branch.generation_free")),
                row(_t("studio.diffusion_model"), choice("unet_name"), dl("unet_name")),
                row(_t("studio.precision"), choice("weight_dtype")),
                h("div", { class: "studio-loras-head", style: "margin-top:8px" }, h("b", {}, _t("studio.lora"))),
                K().loraEditor(list, values, saveLoras),
                K().downloadHint ? h("div", {}, K().downloadHint("lora", values)) : null,
                h("details", { style: "margin-top:8px" }, h("summary", {}, _t("studio.sampling_advanced")),
                    row(_t("studio.attention"), choice("attention", { none: _t("studio.node_not_used") })),
                    row(_t("studio.sampler_2"), choice("sampler_name")),
                    row(_t("studio.scheduler"), choice("scheduler", { onAfter: () => tailBox.refresh && tailBox.refresh() })),
                    row(_t("studio.steps"), num("steps", { min: 1, max: 200 }, drawUpLine)),
                    row(_t("studio.video_sigma_shift"), num("shift_video", { step: 0.1 })),
                    row(_t("studio.audio_sigma_shift"), num("shift_audio", { step: 0.1 }))),
                upLine,
                tailBox, geiruRow(id, br));
        });
        return box;
    }

    // 0.54: « adoucir la fin du débruitage » (Encore computes the noise levels, the last ones lifted: sigmas.py)
    function tailRows(id, br, up) {
        const tail = Object.assign({ enabled: false, steps: 3, strength: 0.5 }, br.sigma_tail || {});
        const box = h("div", { class: "br-tail" });
        const save = (changes) => {
            Object.assign(tail, changes);
            br.sigma_tail = Object.assign({}, tail);
            K().saveBranchLater(id, "sigma_tail", () => Object.assign({}, tail), (e) => e.message);
            draw();
        };
        const draw = () => {
            const scheduler = br.scheduler || "simple";
            const why = up.enabled ? _t("branch.sigma_tail_upscale") : scheduler !== "simple" ? _t("branch.sigma_tail_scheduler", { scheduler }) : null;
            K().fill(box,
                h("label", { class: "tk-inline", style: "margin-top:10px", title: _t("branch.sigma_tail_title") },
                    h("input", { type: "checkbox", class: "br-tail-on", checked: tail.enabled || null, onchange: (e) => save({ enabled: e.target.checked }) }),
                    h("span", {}, _t("branch.sigma_tail"))),
                tail.enabled ? h("div", { class: "tk-inline", style: "margin-left:26px" },
                    h("span", { class: "hint" }, _t("branch.sigma_tail_steps")),
                    h("input", { type: "number", class: "br-tail-steps", min: 1, max: 6, step: 1, value: tail.steps, style: "width:56px",
                        onchange: (e) => save({ steps: Math.min(6, Math.max(1, Math.round(Number(e.target.value) || 3))) }) }),
                    h("span", { class: "hint" }, _t("branch.sigma_tail_strength")),
                    h("input", { type: "number", class: "br-tail-strength", min: 0.05, max: 2, step: 0.05, value: tail.strength, style: "width:70px",
                        onchange: (e) => save({ strength: Math.min(2, Math.max(0.05, Number(e.target.value) || 0.5)) }) })) : null,
                tail.enabled && why ? h("div", { class: "hint br-tail-why", style: "margin-left:26px" }, "⚠ " + why) : null,
                h("div", { class: "hint", style: "margin-left:26px" }, _t("branch.sigma_tail_hint")));
        };
        draw();
        box.refresh = draw;
        return box;
    }

    // 0.56: « tampon de fin » (Geiru drop): each clip generated 17 frames longer, the next continues from its planned end
    function geiruRow(id, br) {
        return h("div", { class: "br-geiru" },
            h("label", { class: "tk-inline", style: "margin-top:10px", title: _t("branch.geiru_title") },
                h("input", { type: "checkbox", class: "br-geiru-on", checked: br.geiru || null,
                    onchange: (e) => { br.geiru = e.target.checked; K().saveBranchLater(id, "geiru", () => !!br.geiru, (err) => err.message); } }),
                h("span", {}, _t("branch.geiru"))),
            h("div", { class: "hint", style: "margin-left:26px" }, _t("branch.geiru_hint")));
    }

    // ------------------------------------------------------------------ the essence of the project (« Réglages du projet »)
    // mode, video (none, continue, edit), its file, the song, the context: the same for every branch, frozen by the
    // first take of the project
    function essenceBox() {
        const box = h("div", { class: "br-essence" });
        const draw = async () => {
            let data;
            try { data = await project(); } catch (e) { K().fill(box, h("p", { class: "hint" }, e.message)); return; }
            const ess = data.essence || {}, res = data.resources || S().resources || {};
            const music = ess.mode === "music_video";
            const locked = !!data.project_has_takes, why = _t("branch.project_frozen_why");
            const set = async (changes) => {
                try {
                    if (S().name) await K().flushSaves(`settings:${S().name}`);
                    const pr = await K().put(`${K().base()}/essence`, changes);
                    S().resources = pr.resources || S().resources;
                    K().applyProject(pr);
                    if (document.body.classList.contains("planscreen") && S().editTarget) await K().openPlanScreen(S().editTarget);
                    if (tk()) tk().recompute();
                } catch (e) { alert(e.message); }
                draw();
            };
            const sel = (value, options, onchange) => {
                const el = h("select", { onchange: (e) => onchange(e.target.value) },
                    options.map(([v, label, dis]) => h("option", { value: v, selected: String(v) === String(value) || null, disabled: dis || null }, label)));
                return locked ? frozen(el, why) : el;
            };
            const importBtn = (folder, accept, key) => {
                const b = h("button", { onclick: async () => {
                    const [file] = await K().pickFiles(accept);
                    if (!file) return;
                    try { const [path] = await K().importFiles(folder, [file]); await set({ [key]: path }); } catch (e) { alert(e.message); }
                } }, _t("studio.import"));
                return locked ? frozen(b, why) : b;
            };
            const row = (label, ...kids) => h("div", { class: "tk-row" }, h("label", {}, label), h("div", { class: "tk-inline" }, ...kids, locked ? lock(why) : null));
            const ctxValues = music ? [5, 22, 39, 56, 73, 90] : H3.avContextValues();
            if (!ctxValues.includes(ess.context_frames)) ctxValues.push(ess.context_frames);
            K().fill(box,
                h("h3", {}, _t("branch.the_project")),
                h("p", { class: "hint" }, locked ? _t("branch.project_has_takes") : _t("branch.project_hint")),
                row(_t("plan.mode"), sel(ess.mode, [["music_video", _t("plan.music_video")], ["free", _t("plan.free_generated_sound")]], (v) => set({ mode: v }))),
                row(_t("branch.video"), sel(ess.video, [["none", _t("plan.video_none")], ["continue", _t("plan.video_continue")], ["edit", _t("plan.video_edit"), music]], (v) => set({ video: v }))),
                ess.video !== "none" ? row(_t("branch.video_file"),
                    sel(data.start_video_file || "", [["", _t("plan.start_video_choose")], ...(res.videos || []).map((v) => [v.path, v.name])], (v) => set({ video_file: v || null })),
                    importBtn("videos", K().ACCEPT.videos, "video_file")) : null,
                music ? row(_t("studio.song"),
                    sel(data.song || "", [["", _t("studio.none_3")], ...(res.songs || []).map((it) => [it.path, it.name])], (v) => set({ song: v })),
                    importBtn("songs", "audio/*", "song"),
                    data.song ? h("audio", { controls: true, src: K().fileUrl(data.song), style: "width:240px" }) : null) : null,
                row(_t("plan.context"), sel(ess.context_frames, ctxValues.map((v) => [v, _t("branch.frames", { n: v })]), (v) => set({ context_frames: Number(v) }))),
                h("p", { class: "hint" }, _t("branch.segment_in_branch")));
        };
        draw();
        return box;
    }

    window.H3Branch = { create, settings, essenceBox };
})();
