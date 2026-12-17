// ---------------------------------------------------------------------------------------------
// Encore - Interactive Plan Merge modal:
//   Compare a branch (its master plan + existing takes) with an imported plan JSON.
//   Supports clip splits (1 -> N), additions, deletions, label mismatch resolution,
//   explicit continuity-chain cascade blocking, per-interval musical duration brackets,
//   subject conflict auto-renaming, and take video thumbnails (double-click to enlarge).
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
            else if (k === "checked") node.checked = !!v;
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) node.append(kid instanceof Node ? kid : String(kid));
        return node;
    }
    const _t = (k, v) => H3I18n.t(k, v);
    const K = () => window.H3Studio.kit;
    const tk = () => window.H3Takes;
    const sec = (f) => (Number(f || 0) / 24).toFixed(2).replace(".", H3I18n.decimal()) + " s";

    // Safe DOM word diff (never uses innerHTML)
    function wordDiffNode(a, b) {
        const wa = String(a || "").split(/(\s+)/), wb = String(b || "").split(/(\s+)/);
        const m = wa.length, n = wb.length;
        if (m * n > 40000) return h("div", { class: "mg-diff" }, h("del", {}, a), " → ", h("ins", {}, b));
        const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
        for (let i = m - 1; i >= 0; i--) for (let j = n - 1; j >= 0; j--) {
            dp[i][j] = wa[i] === wb[j] ? 1 + dp[i + 1][j + 1] : Math.max(dp[i + 1][j], dp[i][j + 1]);
        }
        const box = h("div", { class: "mg-diff" });
        let i = 0, j = 0;
        while (i < m || j < n) {
            if (i < m && j < n && wa[i] === wb[j]) { box.append(wa[i]); i++; j++; }
            else if (j < n && (i === m || dp[i][j + 1] >= dp[i + 1][j])) { box.append(h("ins", {}, wb[j])); j++; }
            else { box.append(h("del", {}, wa[i])); i++; }
        }
        return box;
    }

    async function open(branchId) {
        const [file] = await K().pickFiles(".json,application/json");
        if (!file) return;
        let analysis;
        try {
            const buf = await file.arrayBuffer();
            analysis = await K().api(`${K().base()}/merge-plan/analyze?branch=${encodeURIComponent(branchId)}&filename=${encodeURIComponent(file.name)}`, {
                method: "POST", body: buf,
            });
        } catch (e) {
            await H3Dialog.alert(e.message);
            return;
        }
        showModal(analysis);
    }

    function showModal(data) {
        const oldClips = data.old_clips || [];
        const newClips = data.new_clips || [];
        const thumbs = new Map();
        let blocks = JSON.parse(JSON.stringify(data.blocks || []));
        const oldKeep = { ...(data.default_old_keep || {}) };
        const clipSource = {};
        for (const b of blocks) {
            for (const ni of b.new || []) {
                const keptOld = (b.old || []).length === 1 && (b.new || []).length === 1 && oldKeep[String(b.old[0])];
                clipSource[String(ni)] = keptOld ? `old:${b.old[0]}` : "new";
            }
        }
        let keepMedia = true;
        let valSeq = 0;
        let lastValidation = { blockers: [], warnings: [], renamed_subjects: {}, renamed_files: {} };

        const nameIn = h("input", {
            placeholder: `${data.branch.name} · ${_t("merge.branch_suffix")}`,
            style: "flex:1;min-width:180px",
        });
        const keepMediaIn = h("input", {
            type: "checkbox", checked: true,
            onchange: () => { keepMedia = keepMediaIn.checked; validateAndDraw(); },
        });
        const bannerEl = h("div", { class: "mg-banner" });
        const listEl = h("div", { class: "mg-list" });
        const statusEl = h("div", { class: "hint" });
        const applyBtn = h("button", { class: "primary", disabled: true, onclick: applyMerge }, _t("merge.apply"));
        let dlg = null;

        function takeThumb(clipIndex, take) {
            if (thumbs.has(take.id)) return thumbs.get(take.id);
            const v = h("video", { muted: true, preload: "metadata", playsinline: true });
            v.muted = true;
            if (take.has_preview && tk() && tk().previewUrl) {
                tk().previewUrl(take.id).then((url) => {
                    if (!url) return;
                    v.addEventListener("loadeddata", () => {
                        if (tk().restThumb) tk().restThumb(v, take.id);
                        else v.currentTime = Math.min(0.5, (v.duration || 1) / 3);
                    }, { once: true });
                    v.src = url;
                });
            }
            const card = h("div", {
                class: `mg-thumb${take.id === (oldClips[clipIndex - 1] || {}).selected_take ? " sel" : ""}`,
                title: _t("merge.thumb_title", { id: take.id.split("_").pop().slice(0, 4), mode: take.is_cut ? "✂" : "↪" }),
                ondblclick: (e) => {
                    e.stopPropagation();
                    const z = Number((dlg && dlg.overlay && dlg.overlay.style && dlg.overlay.style.zIndex) || 1000) + 10;
                    if (tk() && tk().openTake) tk().openTake(clipIndex, take.id, z);
                },
            },
            take.has_preview ? v : h("div", { class: "mg-thumb-empty" }, "▶"),
            h("span", { class: "mg-thumb-tag" }, `${take.is_cut ? "✂" : "↪"} ${take.id.split("_").pop().slice(0, 4)}`));
            thumbs.set(take.id, card);
            return card;
        }

        function mappingInfo() {
            const oldToNew = {}, newToBlock = {}, oldToBlock = {};
            blocks.forEach((b, bi) => {
                for (const oi of b.old || []) oldToBlock[oi] = bi;
                for (const ni of b.new || []) newToBlock[ni] = bi;
                if ((b.old || []).length === 1 && (b.new || []).length === 1) oldToNew[b.old[0]] = b.new[0];
            });
            return { oldToNew, newToBlock, oldToBlock };
        }

        function keepBlockReason(oi, info) {
            const oc = oldClips[oi - 1];
            if (!oc) return null;
            if (!oc.takes || !oc.takes.length) return _t("merge.reason_no_takes");
            const b = blocks[info.oldToBlock[oi]];
            if (!b || (b.old || []).length !== 1 || (b.new || []).length !== 1) return _t("merge.reason_not_1to1");
            if (oc.continue && oi > 1) {
                if (!oldKeep[String(oi - 1)]) return _t("merge.reason_prev_not_kept", { prev: oi - 1 });
                if (info.oldToNew[oi] !== info.oldToNew[oi - 1] + 1) return _t("merge.reason_inserted_before", { prev: oi - 1 });
                const src = clipSource[String(info.oldToNew[oi])] || "new";
                if (src === "new" && !(newClips[info.oldToNew[oi] - 1] || {}).continue) return _t("merge.reason_new_not_continue");
            }
            return null;
        }

        function enforceCascade() {
            const info = mappingInfo();
            let changed = true;
            while (changed) {
                changed = false;
                for (let oi = 1; oi <= oldClips.length; oi++) {
                    if (oldKeep[String(oi)] && keepBlockReason(oi, info)) {
                        delete oldKeep[String(oi)];
                        const ni = info.oldToNew[oi];
                        if (ni && clipSource[String(ni)] === `old:${oi}`) clipSource[String(ni)] = "new";
                        changed = true;
                    }
                }
            }
        }

        function toggleKeep(oi, want) {
            const info = mappingInfo();
            if (want) {
                if (keepBlockReason(oi, info)) return;
                oldKeep[String(oi)] = true;
                const ni = info.oldToNew[oi];
                if (ni) clipSource[String(ni)] = `old:${oi}`;
            } else {
                delete oldKeep[String(oi)];
                const ni = info.oldToNew[oi];
                if (ni && clipSource[String(ni)] === `old:${oi}`) clipSource[String(ni)] = "new";
                enforceCascade();
            }
            validateAndDraw();
        }

        function splitMismatchBlock(bi) {
            const b = blocks[bi];
            const out = [];
            for (const oi of b.old || []) out.push({ old: [oi], new: [], kind: "delete", label_mismatch: false });
            for (const ni of b.new || []) out.push({ old: [], new: [ni], kind: "insert", label_mismatch: false });
            blocks.splice(bi, 1, ...out);
            enforceCascade();
            validateAndDraw();
        }

        function pairBlocks(biOld, biNew) {
            const bOld = blocks[biOld], bNew = blocks[biNew];
            if (!bOld || !bNew) return;
            const lo = Math.min(biOld, biNew), hi = Math.max(biOld, biNew);
            // Only clean contiguous/adjacent or directly movable unmatched blocks
            const combined = { old: [...bOld.old], new: [...bNew.new], kind: "mismatch", label_mismatch: oldClips[bOld.old[0] - 1]?.name !== newClips[bNew.new[0] - 1]?.name };
            const next = [];
            blocks.forEach((b, idx) => {
                if (idx === lo) next.push(combined);
                else if (idx !== hi) next.push(b);
            });
            // Keep monotonic order for old and new indices
            const oldOrder = next.flatMap((x) => x.old);
            const newOrder = next.flatMap((x) => x.new);
            if (JSON.stringify(oldOrder) !== JSON.stringify([...oldOrder].sort((a, b) => a - b))
                || JSON.stringify(newOrder) !== JSON.stringify([...newOrder].sort((a, b) => a - b))) {
                H3Dialog.alert(_t("merge.err_reorder_crossed"));
                return;
            }
            blocks = next;
            enforceCascade();
            validateAndDraw();
        }

        function computeSegments() {
            const anchors = [];
            blocks.forEach((b, bi) => {
                if ((b.old || []).some((oi) => oldKeep[String(oi)])) anchors.push(bi);
            });
            if (!data.timed || !anchors.length) {
                return [{ blocks: blocks.map((_, i) => i), anchored: false, oldFrames: 0, newFrames: 0, delta: 0 }];
            }
            const segs = [];
            let start = 0;
            for (const end of anchors) {
                const idxs = [];
                for (let k = start; k <= end; k++) idxs.push(k);
                let oldF = 0, newF = 0;
                for (const k of idxs) {
                    for (const oi of blocks[k].old || []) oldF += (oldClips[oi - 1] || {}).frames || 0;
                    for (const ni of blocks[k].new || []) {
                        const src = clipSource[String(ni)] || "new";
                        const c = src.startsWith("old:") ? oldClips[Number(src.slice(4)) - 1] : newClips[ni - 1];
                        newF += (c || {}).frames || 0;
                    }
                }
                segs.push({ blocks: idxs, anchored: true, oldFrames: oldF, newFrames: newF, delta: newF - oldF });
                start = end + 1;
            }
            if (start < blocks.length) {
                const idxs = [];
                for (let k = start; k < blocks.length; k++) idxs.push(k);
                segs.push({ blocks: idxs, anchored: false, tail: true, oldFrames: 0, newFrames: 0, delta: 0 });
            }
            return segs;
        }

        function scrollToBlock(bi) {
            const el = listEl.querySelector(`[data-block="${bi}"]`);
            if (!el) return;
            el.scrollIntoView({ behavior: "smooth", block: "center" });
            el.classList.remove("mg-flash");
            void el.offsetWidth;
            el.classList.add("mg-flash");
        }

        function drawBanner() {
            const v = lastValidation || {};
            const blockers = v.blockers || [];
            const warnings = v.warnings || [];
            const renSubs = Object.entries(v.renamed_subjects || {});
            const renFiles = Object.entries(v.renamed_files || {});
            const parts = [];
            if (blockers.length) {
                parts.push(h("div", { class: "mg-blocker-box" },
                    h("b", {}, _t("merge.blockers_count", { count: blockers.length })),
                    h("div", { class: "mg-blocker-pills" }, ...blockers.map((bl) => {
                        let targetBi = 0;
                        if (bl.old_clip) targetBi = blocks.findIndex((b) => (b.old || []).includes(bl.old_clip));
                        else if (bl.old_clips && bl.old_clips.length) targetBi = blocks.findIndex((b) => (b.old || []).includes(bl.old_clips[0]));
                        else if (bl.new_clips && bl.new_clips.length) targetBi = blocks.findIndex((b) => (b.new || []).includes(bl.new_clips[0]));
                        return h("button", {
                            class: "small mg-blocker-pill",
                            onclick: () => scrollToBlock(Math.max(0, targetBi)),
                        }, "✗ " + bl.reason);
                    }))));
            } else {
                const keptN = Object.keys(oldKeep).length;
                parts.push(h("div", { class: "mg-ok-box" }, _t("merge.ready_summary", {
                    kept: keptN, total: newClips.length,
                    takes: Object.keys(oldKeep).reduce((acc, oi) => acc + ((oldClips[Number(oi) - 1] || {}).takes || []).length, 0),
                })));
            }
            if (renSubs.length || renFiles.length) {
                parts.push(h("div", { class: "mg-info-box" },
                    h("b", {}, _t("merge.renamed_title")), " ",
                    ...renSubs.map(([a, b]) => h("span", { class: "mg-tag" }, `@${a} → @${b}`)),
                    ...renFiles.map(([a, b]) => h("span", { class: "mg-tag" }, `${a} → ${b}`))));
            }
            if (warnings.length) {
                parts.push(h("div", { class: "mg-warn-box" }, ...warnings.map((w) => h("div", {}, "⚠ " + w))));
            }
            K().fill(bannerEl, parts);
            applyBtn.disabled = blockers.length > 0;
            statusEl.textContent = blockers.length ? _t("merge.fix_blockers") : "";
        }

        function renderOldCell(oi, info) {
            const oc = oldClips[oi - 1];
            const reason = keepBlockReason(oi, info);
            const kept = !!oldKeep[String(oi)];
            const cb = h("input", {
                type: "checkbox", checked: kept, disabled: !!reason || null,
                onchange: () => toggleKeep(oi, cb.checked),
            });
            const thumbStrip = oc.takes && oc.takes.length
                ? h("div", { class: "mg-thumbs" }, ...oc.takes.map((t) => takeThumb(oi, t)))
                : h("div", { class: "hint" }, _t("merge.no_takes_in_clip"));
            return h("div", { class: `mg-side mg-old${kept ? " kept" : ""}` },
                h("div", { class: "mg-clip-head" },
                    h("span", { class: "mg-idx" }, String(oi)),
                    h("b", {}, oc.name),
                    h("span", { class: "mg-badge" }, oc.continue ? "↪" : "✂"),
                    h("span", { class: "hint" }, `${sec(oc.frames)} (${oc.frames} f)`)),
                thumbStrip,
                h("label", { class: `mg-keep-row${reason ? " disabled" : ""}`, title: reason || "" },
                    cb, " ", _t("merge.keep_takes", { count: (oc.takes || []).length })),
                reason && oc.takes && oc.takes.length
                    ? h("div", { class: "mg-inline-reason" }, "⚠ " + reason) : null);
        }

        function renderNewCell(ni, b) {
            const nc = newClips[ni - 1];
            const src = clipSource[String(ni)] || "new";
            const useOld = src.startsWith("old:");
            const pairedOld = (b.old || []).length === 1 && (b.new || []).length === 1 ? oldClips[b.old[0] - 1] : null;
            const diffSummary = pairedOld && pairedOld.summary !== nc.summary ? wordDiffNode(pairedOld.summary, nc.summary) : null;
            const diffDesc = pairedOld && pairedOld.description !== nc.description ? wordDiffNode(pairedOld.description, nc.description) : null;
            return h("div", { class: `mg-side mg-new${useOld ? " from-old" : ""}` },
                h("div", { class: "mg-clip-head" },
                    h("span", { class: "mg-idx" }, String(ni)),
                    h("b", {}, nc.name),
                    h("span", { class: "mg-badge" }, nc.continue ? "↪" : "✂"),
                    h("span", { class: "hint" }, `${sec(nc.frames)} (${nc.frames} f)`)),
                nc.summary ? (diffSummary || h("div", { class: "mg-text" }, nc.summary)) : null,
                diffDesc ? h("details", { class: "mg-details" }, h("summary", {}, _t("merge.show_desc_diff")), diffDesc) : null);
        }

        function renderBlock(bi, info) {
            const b = blocks[bi];
            const bo = b.old || [], bn = b.new || [];
            const kind = b.kind || "modified";
            const statusLabels = {
                same: _t("merge.status_same"), modified: _t("merge.status_modified"),
                split: _t("merge.status_split", { count: bn.length }),
                mismatch: _t("merge.status_mismatch"), replace: _t("merge.status_replace"),
                delete: _t("merge.status_delete"), insert: _t("merge.status_insert"),
            };
            const centerParts = [h("span", { class: `mg-status mg-st-${kind}` }, statusLabels[kind] || kind)];

            // Plan text choice when 1-to-1
            if (bo.length === 1 && bn.length === 1) {
                const oi = bo[0], ni = bn[0];
                const lockedToOld = !!oldKeep[String(oi)];
                const src = clipSource[String(ni)] || "new";
                centerParts.push(h("div", { class: "mg-plan-choice" },
                    h("label", {}, h("input", {
                        type: "radio", name: `mg_src_${ni}`, checked: src === `old:${oi}` || null,
                        disabled: lockedToOld || null,
                        onchange: () => { clipSource[String(ni)] = `old:${oi}`; enforceCascade(); validateAndDraw(); },
                    }), " ", _t("merge.plan_keep_old")),
                    h("label", {}, h("input", {
                        type: "radio", name: `mg_src_${ni}`, checked: src === "new" || null,
                        disabled: lockedToOld || null,
                        onchange: () => { clipSource[String(ni)] = "new"; enforceCascade(); validateAndDraw(); },
                    }), " ", _t("merge.plan_use_new"))));
                if (b.label_mismatch) {
                    centerParts.push(h("button", { class: "small", onclick: () => splitMismatchBlock(bi) }, _t("merge.unlink_pair")));
                }
            }

            // Manual pairing for unmatched delete / insert blocks
            if (bo.length === 1 && bn.length === 0) {
                const candidates = blocks.map((x, idx) => ({ x, idx })).filter(({ x }) => !(x.old || []).length && (x.new || []).length === 1);
                if (candidates.length) {
                    const sel = h("select", {
                        onchange: () => { if (sel.value !== "") pairBlocks(bi, Number(sel.value)); },
                    }, h("option", { value: "" }, _t("merge.pair_with")), ...candidates.map(({ x, idx }) => {
                        const nc = newClips[x.new[0] - 1];
                        return h("option", { value: String(idx) }, `${x.new[0]}. ${nc.name} (${nc.frames} f)`);
                    }));
                    centerParts.push(sel);
                }
            }

            return h("div", { class: `mg-block mg-kind-${kind}`, "data-block": bi },
                h("div", { class: "mg-col-old" }, bo.length ? bo.map((oi) => renderOldCell(oi, info)) : h("div", { class: "mg-empty-side" }, _t("merge.none_old"))),
                h("div", { class: "mg-col-mid" }, ...centerParts),
                h("div", { class: "mg-col-new" }, bn.length ? bn.map((ni) => renderNewCell(ni, b)) : h("div", { class: "mg-empty-side" }, _t("merge.none_new"))));
        }

        function drawList() {
            const info = mappingInfo();
            const segs = computeSegments();
            const segNodes = segs.map((seg) => {
                const cls = seg.anchored ? (seg.delta === 0 ? "ok" : "bad") : (seg.tail ? "tail" : "free");
                let header = null;
                if (data.timed) {
                    if (seg.anchored) {
                        const msg = seg.delta === 0
                            ? _t("merge.seg_ok", { f: seg.oldFrames, s: sec(seg.oldFrames) })
                            : _t("merge.seg_bad", { old_f: seg.oldFrames, new_f: seg.newFrames, delta: `${seg.delta > 0 ? "+" : ""}${seg.delta}` });
                        header = h("div", { class: `mg-seg-head ${cls}` }, msg);
                    } else if (seg.tail) {
                        header = h("div", { class: "mg-seg-head tail" }, _t("merge.seg_tail"));
                    }
                }
                return h("div", { class: `mg-seg ${cls}` }, header, ...seg.blocks.map((bi) => renderBlock(bi, info)));
            });
            K().fill(listEl, segNodes);
        }

        async function validateAndDraw() {
            drawList();
            const seq = ++valSeq;
            try {
                const res = await K().post(`${K().base()}/merge-plan/validate`, {
                    branch: data.branch.id, new_plan: data.new_plan, blocks, old_keep: oldKeep,
                    clip_source: clipSource, keep_media: keepMedia,
                });
                if (seq !== valSeq) return;
                lastValidation = res;
                drawBanner();
            } catch (e) {
                if (seq !== valSeq) return;
                lastValidation = { blockers: [{ reason: e.message }], warnings: [] };
                drawBanner();
            }
        }

        async function applyMerge() {
            applyBtn.disabled = true;
            try {
                const res = await K().post(`${K().base()}/merge-plan/apply`, {
                    branch: data.branch.id, name: nameIn.value.trim() || null, new_plan: data.new_plan,
                    blocks, old_keep: oldKeep, clip_source: clipSource, keep_media: keepMedia,
                });
                dlg.close();
                await K().saveIfDirty();
                K().applyProject(res.project);
                if (tk()) { await tk().recompute(); setTimeout(() => tk().showBranch && tk().showBranch(res.branch.id), 50); }
                K().toast(_t("merge.done_toast", { name: res.branch.name, copied: res.copied }));
            } catch (e) {
                applyBtn.disabled = false;
                await H3Dialog.alert(e.message);
            }
        }

        const body = h("div", { class: "mg-wrap" },
            h("div", { class: "mg-top" },
                h("div", { class: "tk-inline", style: "flex-wrap:wrap;gap:10px" },
                    h("span", { class: "hint" }, _t("merge.source_branch")), h("b", {}, data.branch.name),
                    h("span", { class: "hint" }, "· " + fileSummary(data)),
                    h("span", { class: "hint" }, _t("merge.new_branch_name")), nameIn),
                h("div", { class: "tk-inline", style: "justify-content:space-between;flex-wrap:wrap;gap:8px;margin-top:6px" },
                    h("label", { class: "hint" }, keepMediaIn, " ", _t("studio.keep_media")),
                    h("span", { class: "hint" }, _t("merge.thumb_dblclick_hint")))),
            bannerEl,
            listEl,
            h("div", { class: "mg-foot" }, statusEl, h("span", { style: "flex:1" }),
                h("button", { onclick: () => dlg.close() }, _t("launch.cancel")), applyBtn));

        function fileSummary(d) {
            return `${d.filename} · ${d.mode === "free" ? _t("merge.mode_free") : _t("merge.mode_music")}`;
        }

        const onKey = (e) => {
            if (e.key !== "Escape") return;
            const modals = document.querySelectorAll(".tk-modal");
            if (modals.length && modals[modals.length - 1] === dlg.overlay) dlg.close();
        };
        dlg = K().modal(_t("merge.modal_title", { branch: data.branch.name }), body, {
            wide: true,
            onClose: () => document.removeEventListener("keydown", onKey),
        });
        document.addEventListener("keydown", onKey);
        const box = dlg.overlay.querySelector(".tk-box");
        if (box) box.classList.add("mg-box");
        validateAndDraw();
    }

    window.H3Merge = { open };
})();
