// ---------------------------------------------------------------------------------------------
// H3Sections (plan v7, chantier B): the editor of a clip (anchors, texts with @subjects, the settings of the subjects
// it uses, the H3 prompt composed by the server or written by hand) and the library of the plan screen (subjects of the
// plan, files of the project). The H3 wording itself (numbers, sections, retention markers) is the server's
// (POST /plan/compose); this module never writes it.
// ---------------------------------------------------------------------------------------------
const H3Sections = (() => {
    const _t = typeof H3I18n !== "undefined" ? H3I18n.t : (id) => id;
    const KIND_ICON = { person: "👤", place: "🏞", scene: "🎬", object: "📦", outfit: "👗", style: "🎨", action: "🏃", pose: "🧍" };
    const view = { tab: "fields", files: "images", anchorsOpen: false, musicOpen: false };       // the tab of the prompt card, the tab of the library's files

    // ------------------------------------------------------------------ pure helpers (tested in node)
    // the label of a project file in plan.files (made from its name the first time it is used)
    function fileLabel(plan, rel, kind) {
        plan.files = plan.files || {};
        for (const [label, item] of Object.entries(plan.files)) if (item && item.file === rel && item.kind === kind) return label;
        const stem = String(rel || "").split("/").pop().replace(/\.[^.]*$/, "");
        let base = stem.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^A-Za-z0-9_-]+/g, "_").replace(/^[_-]+|_+$/g, "") || kind;
        if (!/^[A-Za-z0-9]/.test(base)) base = kind + "_" + base;
        if (kind === "voice" && !/voice$/.test(base)) base += "_voice";
        let label = base, k = 2;
        while (label in plan.files) label = `${base}_${k++}`;
        plan.files[label] = { kind, file: rel };
        return label;
    }
    // files no subject, anchor or video of the plan names any more (the 'defs' of generated clips keep their own)
    function pruneFiles(plan) {
        const used = new Set();
        for (const s of Object.values(plan.subjects || {})) {
            for (const p of (s && s.pictures) || []) if (p && p.file) used.add(p.file);
            if (s && s.voice) used.add(s.voice);
        }
        for (const c of plan.clips || []) {
            const a = (c && c.anchors) || {};
            for (const f of [a.first, a.last, ...(a.keyframes || []).map((k) => k && k.file)]) if (f) used.add(f);
        }
        for (const v of [plan.start_video, plan.edit_video]) if (v && v.ref) used.add(v.ref);
        for (const label of Object.keys(plan.files || {})) if (!used.has(label)) delete plan.files[label];
    }
    function escapeRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }
    // @old -> @new in the texts of the clips from `from` on (the generated ones keep theirs), the edit instruction,
    // the dialogue speakers and the subject settings
    function renameSubject(plan, oldName, newName, from = 0) {
        const re = new RegExp(`(?<![\\p{L}\\p{N}_@])@${escapeRe(oldName)}(?![\\p{L}\\p{N}_-])`, "gu");
        const swap = (t) => (typeof t === "string" ? t.replace(re, "@" + newName) : t);
        if (plan.subjects && oldName in plan.subjects) {
            plan.subjects = Object.fromEntries(Object.entries(plan.subjects).map(([k, v]) => [k === oldName ? newName : k, v]));
        }
        if (plan.edit_video && typeof plan.edit_video.instruction === "string") plan.edit_video.instruction = swap(plan.edit_video.instruction);
        (plan.clips || []).forEach((c, i) => {
            if ((typeof from === "function" ? from(i) : i < from) || !c) return;   // from: a locked clip (0.49: a function)
            for (const k of [...H3.TEXT_KEYS, "prompt_override"]) if (typeof c[k] === "string") c[k] = swap(c[k]);
            for (const d of c.dialogue || []) if (d && d.speaker === oldName) d.speaker = newName;
            for (const u of c.subjects || []) if (u && u.name === oldName) u.name = newName;
        });
    }
    // the settings of a subject in a clip (created when first changed; removed when back to the defaults)
    function useOf(clip, name) { return (clip.subjects || []).find((u) => u && u.name === name) || { name }; }
    function setUse(clip, name, key, value, def) {
        clip.subjects = (clip.subjects || []).filter((u) => u && u.name);
        let u = clip.subjects.find((x) => x.name === name);
        if (!u) { u = { name }; clip.subjects.push(u); }
        if (value === def || value === "" || value == null) delete u[key]; else u[key] = value;
        clip.subjects = clip.subjects.filter((x) => Object.keys(x).length > 1);
        if (!clip.subjects.length) delete clip.subjects;
    }
    // a next clip: the subjects, settings, style and soundscape of the one before, without what was its own
    function inheritedClip(prev, clip) {
        for (const k of ["subjects"]) if (prev[k]) clip[k] = JSON.parse(JSON.stringify(prev[k]));
        const style = String(prev.description || "").split(/\[Shot \d+\]/)[0].trim();
        clip.description = (style ? style + "\n" : "") + "[Shot 1] ";
        clip.summary = "";
        if (prev.soundscape) clip.soundscape = prev.soundscape;
        if (prev.music) clip.music = prev.music;
        return clip;
    }

    // ------------------------------------------------------------------ 0.66: structured shots & unified dialogues
    const SPEECH_VERB_RE = /^(says|whispers|shouts|asks|replies|calls|mutters|yells|cries|answers|speaks|murmurs|exclaims|sings|groans|sighs|adds|continues|laughs(?:\s+and\s+says)?)\b/i;
    const LINE_INTRO_RE = /@([\p{L}\p{N}](?:[\p{L}\p{N}_-]*[\p{L}\p{N}_])?)(?:\s*\(S\d*\))?(?:\s*,\s*([^:<>\n@]{1,120}?)\s*,?)?(?:\s+((?:says|whispers|shouts|asks|replies|calls|mutters|yells|cries|answers|speaks|murmurs|exclaims|sings|groans|sighs|adds|continues|laughs(?:\s+and\s+says)?)(?:\s+[A-Za-z][A-Za-z\s,'-]{0,40})?))?\s*:?\s*$/iu;

    function formatShotTime(seconds) {
        const ms = Math.max(0, Math.round((Number(seconds) || 0) * 1000));
        const m = Math.floor(ms / 60000);
        const s = Math.floor((ms % 60000) / 1000);
        const r = ms % 1000;
        return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(r).padStart(3, "0")}`;
    }
    function parseShotTime(value) {
        if (typeof value === "number" && Number.isFinite(value) && value >= 0) return Math.round(value * 1000) / 1000;
        const s = String(value ?? "").trim().replace(",", ".");
        if (!s) return null;
        const mm = /^(\d{1,2}):(\d{2}(?:\.\d+)?)$/.exec(s);
        if (mm) return Math.round((Number(mm[1]) * 60 + Number(mm[2])) * 1000) / 1000;
        const n = Number(s);
        return Number.isFinite(n) && n >= 0 ? Math.round(n * 1000) / 1000 : null;
    }
    const PREP_BEFORE_RE = /\b(?:at|in|on|from|to|near|by|with|toward|towards|behind|of|inside|outside|around|against|beside|past|under|over|through|into|onto|across|between)\s+$/i;

    function parseShotBlocks(body, free, dialogue, defaultLang, subjects) {
        body = String(body || "");
        if (!free) return [{ type: "action", text: body }];
        const blocks = [];
        const re = /<d>(?:\s*\[([^\]\n]{1,30})\])?\s*([\s\S]*?)<\/d>/g;
        const subMap = subjects && typeof subjects === "object" ? subjects : null;
        let cursor = 0, m;
        while ((m = re.exec(body)) !== null) {
            let before = body.slice(cursor, m.index);
            const lang = (m[1] || defaultLang || "French").trim();
            const lineText = m[2].trim();
            let dlgFound = false, dlgSpeaker = "";
            if (dialogue && dialogue.length) {
                const sq = H3.squash(lineText);
                const hit = dialogue.find((d) => d && H3.squash(d.text || "") && sq.includes(H3.squash(d.text || "")));
                if (hit) { dlgFound = true; dlgSpeaker = String(hit.speaker || ""); }
            }
            let speaker = "", tone = "";
            const intro = LINE_INTRO_RE.exec(before);
            let useIntro = false;
            if (intro && !(dlgFound && !dlgSpeaker)) {
                const cand = intro[1];
                const prefix = before.slice(0, intro.index);
                const hasExplicitS = /\(S\d*\)/.test(intro[0]);
                const subKind = subMap && subMap[cand] ? (subMap[cand].kind || "person") : null;
                const isNonPerson = subKind && subKind !== "person";
                const afterPrep = PREP_BEFORE_RE.test(prefix);
                const conflictsDlg = dlgSpeaker && cand !== dlgSpeaker;
                if (!afterPrep && !conflictsDlg && (!isNonPerson || hasExplicitS || cand === dlgSpeaker)) {
                    useIntro = true;
                }
            }
            if (useIntro) {
                speaker = intro[1];
                const commaTone = (intro[2] || "").trim().replace(/,\s*$/, "");
                const verb = (intro[3] || "").trim();
                const isBareSays = /^says$/i.test(verb);
                if (commaTone && verb && !isBareSays) tone = `${commaTone}, ${verb}`;
                else if (commaTone) tone = commaTone;
                else if (verb && !isBareSays) tone = verb;
                before = before.slice(0, intro.index);
            } else if ((dlgFound && !dlgSpeaker) || (!dlgFound && !lineText)) {
                // Explicitly subjectless dialogue line (or brand-new empty subjectless line): keep speaker empty
                speaker = "";
                const anonIntro = /(?:^|(?<=[.!?\n]\s*))([^@.<>\n!?]{1,100}?)\s*:\s*$/.exec(before);
                if (anonIntro && anonIntro[1].trim()) {
                    tone = anonIntro[1].trim();
                    before = before.slice(0, anonIntro.index);
                }
            } else {
                // Inline prose introduction: keep the action text intact and resolve speaker cleanly
                speaker = dlgSpeaker;
                if (!speaker) {
                    const lastBound = Math.max(before.lastIndexOf(". "), before.lastIndexOf("! "), before.lastIndexOf("? "), before.lastIndexOf("\n"));
                    const sent = lastBound >= 0 ? before.slice(lastBound + 1) : before;
                    const explicit = [...sent.matchAll(/@([\p{L}\p{N}](?:[\p{L}\p{N}_-]*[\p{L}\p{N}_])?)\s*\(S\d*\)/gu)];
                    if (explicit.length) speaker = explicit[explicit.length - 1][1];
                    else {
                        const mentions = H3.mentions(sent);
                        const person = subMap ? mentions.find((n) => !subMap[n] || (subMap[n].kind || "person") === "person") : mentions[0];
                        speaker = person || "";
                    }
                }
            }
            const cleanBefore = before.trim();
            if (cleanBefore) blocks.push({ type: "action", text: cleanBefore });
            blocks.push({ type: "line", speaker, language: lang, tone, text: lineText });
            cursor = m.index + m[0].length;
        }
        const tail = body.slice(cursor).trim();
        if (tail) blocks.push({ type: "action", text: tail });
        if (!blocks.length) blocks.push({ type: "action", text: "" });
        return blocks;
    }
    function parseDescription(description, { free = false, dialogue = [], defaultLang = "French", subjects = null } = {}) {
        const raw = String(description || "");
        const pieces = raw.split(/\[Shot \d+\]/);
        const style = pieces.length > 1 ? pieces[0].trim() : "";
        const rawShots = pieces.length > 1 ? pieces.slice(1).map((s) => s.trim()) : [raw.trim()];
        const shots = rawShots.map((body, idx) => {
            let at = idx === 0 ? 0 : null;
            let text = body;
            if (idx > 0) {
                const tm = /^\s*[Aa]t\s+(\d{1,2}):(\d{2}(?:\.\d+)?)\s*(?:,\s*|:\s*)?/.exec(body);
                if (tm) {
                    at = Math.round((Number(tm[1]) * 60 + Number(tm[2])) * 1000) / 1000;
                    text = body.slice(tm[0].length);
                }
            }
            return { at, blocks: parseShotBlocks(text, free, dialogue, defaultLang, subjects) };
        });
        const orphans = [];
        if (free && Array.isArray(dialogue) && dialogue.length) {
            const placed = H3.squash(shots.flatMap((sh) => sh.blocks.map((b) => b.text || "")).join(" "));
            for (const d of dialogue) {
                if (!d || !String(d.text || "").trim()) continue;
                if (!placed.includes(H3.squash(d.text))) orphans.push({ speaker: d.speaker || "", text: String(d.text).trim(), language: d.language || defaultLang || "French" });
            }
        }
        return { style, shots, orphans };
    }
    function formatLineBlock(b, prevText = "") {
        const txt = String(b.text || "").trim();
        const lang = String(b.language || "").trim();
        const tag = lang ? `[${lang}] ` : "";
        const sp = b.speaker ? `@${b.speaker} (S)` : "";
        const tn = String(b.tone || "").trim();
        if (!sp) return tn ? `${tn}: <d>${tag}${txt}</d>` : `<d>${tag}${txt}</d>`;
        if (!tn && prevText && /:\s*$/.test(prevText)) {
            const spRe = new RegExp(`(?<![\\p{L}\\p{N}_@])@${escapeRe(b.speaker)}(?![\\p{L}\\p{N}_-])`, "u");
            if (spRe.test(prevText)) return `<d>${tag}${txt}</d>`;
        }
        if (!tn) return `${sp} says: <d>${tag}${txt}</d>`;
        if (SPEECH_VERB_RE.test(tn)) return `${sp} ${tn}: <d>${tag}${txt}</d>`;
        return `${sp}, ${tn}, says: <d>${tag}${txt}</d>`;
    }
    function serializeDescription(style, shots) {
        const lines = [];
        const st = String(style || "").trim();
        if (st) lines.push(st);
        (shots || []).forEach((sh, i) => {
            const pieces = [];
            for (const b of sh.blocks || []) {
                const prev = pieces.length ? pieces[pieces.length - 1] : "";
                const part = b.type === "line" ? formatLineBlock(b, prev) : String(b.text || "").trim();
                if (part) pieces.push(part);
            }
            const body = pieces.join(" ");
            if (i === 0) lines.push(`[Shot 1]${body ? " " + body : ""}`);
            else {
                const pref = sh.at != null && Number.isFinite(sh.at) ? `At ${formatShotTime(sh.at)}, ` : "";
                lines.push(`[Shot ${i + 1}] ${pref}${body}`.trimEnd());
            }
        });
        return lines.join("\n");
    }
    function syncDialogueFromShots(clip, shots, orphans = []) {
        const out = [];
        for (const sh of shots || []) {
            for (const b of sh.blocks || []) {
                if (b.type !== "line") continue;
                const text = String(b.text || "").trim();
                if (!text) continue;
                const entry = { speaker: b.speaker || "", text };
                if (String(b.language || "").trim()) entry.language = String(b.language).trim();
                out.push(entry);
            }
        }
        for (const o of orphans || []) {
            if (!o || !String(o.text || "").trim()) continue;
            const entry = { speaker: o.speaker || "", text: String(o.text).trim() };
            if (String(o.language || "").trim()) entry.language = String(o.language).trim();
            out.push(entry);
        }
        clip.dialogue = out;
    }
    function wordCount(text) {
        const t = String(text || "").trim();
        return t ? t.split(/\s+/).length : 0;
    }
    function shotSpeechStats(shots, visibleSeconds) {
        const dur = Number.isFinite(visibleSeconds) && visibleSeconds > 0 ? visibleSeconds : null;
        const perShot = (shots || []).map((sh, i) => {
            const start = i === 0 ? 0 : (sh.at != null && Number.isFinite(sh.at) ? sh.at : null);
            let end = null;
            if (i + 1 < shots.length) {
                const nextAt = shots[i + 1].at;
                end = nextAt != null && Number.isFinite(nextAt) ? nextAt : null;
            } else end = dur;
            const length = start != null && end != null && end > start ? end - start : null;
            const words = (sh.blocks || []).reduce((acc, b) => acc + (b.type === "line" ? wordCount(b.text) : 0), 0);
            const rate = length && words ? words / length : 0;
            const status = !words ? "none" : rate > 3.0 ? "bad" : rate > 2.5 ? "brisk" : "ok";
            const timingBad = i > 0 && (start == null || start <= 0 || (dur != null && start >= dur) || (i > 0 && shots[i - 1].at != null && start <= shots[i - 1].at));
            return { index: i + 1, start, end, duration: length, words, rate, status, timingBad };
        });
        const totalWords = perShot.reduce((a, s) => a + s.words, 0);
        const totalRate = dur && totalWords ? totalWords / dur : 0;
        const totalStatus = !totalWords ? "none" : totalRate > 3.0 ? "bad" : totalRate > 2.5 ? "brisk" : "ok";
        return { perShot, totalWords, totalDuration: dur, totalRate, totalStatus };
    }
    function fitShotTimestamps(shots, visibleSeconds) {
        if (!shots || shots.length <= 1 || !(visibleSeconds > 0.2)) return shots;
        const n = shots.length;
        const raw = shots.slice(1).map((s) => s.at);
        const validOrdered = raw.every((t, k) => t != null && Number.isFinite(t) && t > 0 && (k === 0 || t > raw[k - 1]));
        const margin = Math.min(0.4, visibleSeconds / (n * 2));
        if (validOrdered && raw[raw.length - 1] > 0) {
            const scale = (visibleSeconds - margin) / Math.max(raw[raw.length - 1], visibleSeconds - margin);
            for (let i = 1; i < n; i++) {
                let t = Math.round(raw[i - 1] * scale * 10) / 10;
                const minT = i === 1 ? 0.1 : Math.round((shots[i - 1].at + 0.1) * 10) / 10;
                const maxT = Math.round((visibleSeconds - 0.1 * (n - i)) * 10) / 10;
                shots[i].at = Math.max(minT, Math.min(maxT, t));
            }
        } else {
            for (let i = 1; i < n; i++) {
                shots[i].at = Math.round(((visibleSeconds * i) / n) * 10) / 10;
            }
        }
        return shots;
    }

    // ------------------------------------------------------------------ DOM helpers
    function h(tag, attrs = {}, ...kids) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === undefined || v === null || v === false) continue;
            if (k === "class") node.className = v;
            else if (k === "style") node.style.cssText = v;
            else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
            else if (k === "value") node.value = v;
            else if (k === "selected") node.selected = !!v;
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) node.append(kid instanceof Node ? kid : String(kid));
        return node;
    }
    function autosize(ta) {
        ta.style.height = "auto";
        ta.style.height = Math.max(ta.scrollHeight + 2, ta.classList.contains("sx-one") ? 30 : 44) + "px";
        if (ta._hlSync) ta._hlSync();
    }

    // ------------------------------------------------------------------ 0.63.1: the text coloured
    // @subjects (by kind; unknown ones marked), the speaker mark (S), the lines <d>…</d> (their [Language] dimmed),
    // [Shot N], the times (At 00:03.600), the words of the trade (shot sizes, camera moves, sound); in H3's prompt
    // its <Picture N> / <Audio N> and its section names
    const HL_WORDS = ["extreme close-up", "medium close-up", "close-up", "medium-wide shot", "medium shot", "extreme wide shot",
        "wide shot", "over-the-shoulder", "two-shot", "POV", "tracking shot", "push in", "pushes in", "pull back", "pulls back",
        "zoom in", "zooms in", "zoom out", "zooms out", "dolly", "crane", "handheld", "static camera", "slowly glides", "glides",
        "pan", "pans", "tilt", "tilts", "Instrumental", "nobody sings", "nobody speaks", "No music at all", "silence",
        "The shot ends with"];
    const escHl = (t) => String(t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    const HL_WORD_SRC = "(?<![\\p{L}\\p{N}_-])(?:" + HL_WORDS.slice().sort((a, b) => b.length - a.length)
        .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")(?![\\p{L}\\p{N}_-])";
    const HL_PARTS = [
        "(?<mention>(?<![\\p{L}\\p{N}_@])@([\\p{L}\\p{N}](?:[\\p{L}\\p{N}_-]*[\\p{L}\\p{N}_])?))(?<speaker>\\s*\\(S\\d*\\))?",
        "(?<shot>\\[Shot \\d+\\])",
        "(?<time>(?:\\bAt )?\\b\\d{1,2}:\\d{2}(?:\\.\\d{1,3})?\\b)",
        "(?<word>" + HL_WORD_SRC + ")",
    ];
    const HL_H3 = ["(?<ref><(?:Picture|Audio|Video|Subject) \\d+>|<video sound>)",
        "(?<section>^(?:subject_definitions|summary|retention_analysis|detailed_description|overall_soundscape|non_diegetic_music):)"];
    const hlRe = { plain: new RegExp(HL_PARTS.join("|"), "gimu"), h3: new RegExp(HL_PARTS.concat(HL_H3).join("|"), "gimu") };
    function hlPlain(text, subjects, h3) {
        let out = "", at = 0;
        for (const m of text.matchAll(h3 ? hlRe.h3 : hlRe.plain)) {
            out += escHl(text.slice(at, m.index));
            const g = m.groups;
            if (g.mention) {
                const s = subjects ? subjects[m[2]] : undefined;
                out += s ? `<span class="hl-at hl-k-${escHl(s.kind || "person")}">${escHl(g.mention)}</span>` : `<span class="hl-at hl-unknown">${escHl(g.mention)}</span>`;
                if (g.speaker) out += `<span class="hl-speaker">${escHl(g.speaker)}</span>`;
            } else if (g.shot) out += `<span class="hl-shot">${escHl(g.shot)}</span>`;
            else if (g.time) out += `<span class="hl-time">${escHl(g.time)}</span>`;
            else if (g.word) out += `<span class="hl-word">${escHl(g.word)}</span>`;
            else if (g.ref) out += `<span class="hl-ref">${escHl(g.ref)}</span>`;
            else if (g.section) out += `<span class="hl-section">${escHl(g.section)}</span>`;
            else out += escHl(m[0]);
            at = m.index + m[0].length;
        }
        return out + escHl(text.slice(at));
    }
    // the HTML of a text coloured (subjects: the plan's, for their kinds); opts.h3: H3's prompt
    function highlight(text, subjects, opts = {}) {
        text = String(text ?? "");
        let out = "", at = 0;
        for (const m of text.matchAll(/<d>([\s\S]*?)(<\/d>|$)/g)) {
            if (!m[0]) break;
            out += hlPlain(text.slice(at, m.index), subjects, opts.h3);
            const lang = /^(\s*)(\[[^\]\n]{1,30}\])/.exec(m[1]);
            const inner = lang ? escHl(lang[1]) + `<span class="hl-lang">${escHl(lang[2])}</span>` + escHl(m[1].slice(lang[0].length)) : escHl(m[1]);
            out += `<span class="hl-d"><span class="hl-tag">&lt;d&gt;</span>${inner}` + (m[2] ? `<span class="hl-tag">&lt;/d&gt;</span>` : "") + "</span>";
            at = m.index + m[0].length;
        }
        return out + hlPlain(text.slice(at), subjects, opts.h3);
    }
    // a textarea coloured: the same text drawn behind it (same font, wrapping and padding), its own text transparent;
    // the autocompletion, the drops and the caret stay the textarea's
    function colorize(ta, getSubjects, opts = {}) {
        const back = h("div", { class: "hl-back", "aria-hidden": "true" });
        const wrap = h("div", { class: "hl-wrap" + (opts.h3 ? " hl-h3" : "") });
        ta.classList.add("hl-ta");
        const draw = () => { back.innerHTML = highlight(ta.value, getSubjects(), opts) + "\n"; back.scrollTop = ta.scrollTop; };
        const copyBox = () => {
            const cs = getComputedStyle(ta);
            for (const k of ["fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "wordSpacing", "paddingTop", "paddingRight",
                "paddingBottom", "paddingLeft", "borderTopWidth", "borderRightWidth", "borderBottomWidth", "borderLeftWidth", "tabSize", "textIndent"]) back.style[k] = cs[k];
        };
        ta._hlSync = () => { copyBox(); draw(); };
        ta.addEventListener("input", draw);
        ta.addEventListener("scroll", () => { back.scrollTop = ta.scrollTop; });
        requestAnimationFrame(() => { if (ta.isConnected) { copyBox(); draw(); } });
        wrap.append(back, ta);
        draw();
        return wrap;
    }

    // ------------------------------------------------------------------ 0.63.1: the clips a subject is used in
    // (what H3 gets for each clip: H3.clipSubjects — its @mentions, its dialogue's speakers, its subject settings)
    function usage(plan) {
        const out = {};
        (plan.clips || []).forEach((c, i) => { for (const n of H3.clipSubjects(plan, c, i + 1)) (out[n] = out[n] || []).push(i + 1); });
        return out;
    }
    // [2, 5, 7, 8, 9] -> clickable « 2, 5, 7–9 »
    function usageLine(ctx, list, onEnter, onLeave) {
        const box = h("div", { class: "sx-uses-clips hint" });
        if (!list || !list.length) { box.append(_t("sx.used_in_none")); return box; }
        box.append(_t("sx.used_in", { count: list.length }) + " ");
        const runs = [];
        for (const k of list) { const last = runs[runs.length - 1]; if (last && k === last[1] + 1) last[1] = k; else runs.push([k, k]); }
        runs.forEach(([a, b], i) => {
            if (i) box.append(", ");
            const link = (k, text) => h("a", { href: "#", class: "sx-uses-clip", title: _t("sx.used_in_go", { index: k }),
                onclick: (e) => { e.preventDefault(); if (ctx.selectClip) ctx.selectClip(k); } }, text);
            if (a === b) box.append(link(a, String(a)));
            else box.append(link(a, String(a)), b === a + 1 ? ", " : "–", link(b, String(b)));
        });
        if (onEnter) { box.addEventListener("mouseenter", onEnter); box.addEventListener("mouseleave", onLeave); }
        return box;
    }

    // ------------------------------------------------------------------ "@" completion
    let ac = null;    // {ta, start, items, active, node}
    function closeAc() { if (ac) { ac.node.remove(); ac = null; } }
    // pixel position of the caret inside a textarea (mirror element)
    function caretXY(ta, pos) {
        const cs = getComputedStyle(ta);
        const div = document.createElement("div");
        for (const p of ["fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "paddingTop", "paddingLeft", "paddingRight", "borderTopWidth", "borderLeftWidth", "boxSizing", "tabSize"]) div.style[p] = cs[p];
        Object.assign(div.style, { position: "absolute", visibility: "hidden", whiteSpace: "pre-wrap", wordWrap: "break-word", width: ta.clientWidth + "px", top: "0", left: "-9999px" });
        div.textContent = ta.value.slice(0, pos);
        const mark = document.createElement("span");
        mark.textContent = "​";
        div.append(mark);
        document.body.append(div);
        const x = mark.offsetLeft, y = mark.offsetTop + mark.offsetHeight;
        div.remove();
        const r = ta.getBoundingClientRect();
        return { x: r.left + x - ta.scrollLeft, y: r.top + y - ta.scrollTop + 2 };
    }
    function insertAt(ta, start, end, text) {
        const v = ta.value;
        const after = v.slice(end);
        const glue = /\s$/.test(text) ? "" : after && !/^[\s.,;:!?)]/.test(after) ? " " : (after ? "" : " ");
        ta.value = v.slice(0, start) + text + glue + after;
        const pos = start + text.length + glue.length;
        ta.focus();
        ta.setSelectionRange(pos, pos);
        ta.dispatchEvent(new Event("input", { bubbles: true }));
    }
    function attachAc(ta, getItems) {
        const update = () => {
            const pos = ta.selectionStart;
            if (pos !== ta.selectionEnd) { closeAc(); return; }
            const before = ta.value.slice(0, pos);
            const m = /(^|[^\p{L}\p{N}_@{-])@([\p{L}\p{N}_-]*)$/u.exec(before);
            const cam = m ? null : /(^|\s)\/([\p{L}\p{N}_ -]*)$/u.exec(before);      // « / »: camera moves, cuts, framing
            if (!m && !cam) { if (ac && ac.ta === ta) closeAc(); return; }
            const q = (m || cam)[2].toLowerCase();
            const pool = m ? getItems() : cameraItems(ta, cam.index + cam[1].length);
            const items = pool.filter((it) => !q || (it.label + " " + (it.hint || "")).toLowerCase().includes(q)).slice(0, cam ? 30 : 10);
            if (!items.length) { closeAc(); return; }
            const start = pos - (m || cam)[2].length - 1;
            if (!ac || ac.ta !== ta) {
                closeAc();
                ac = { ta, node: h("div", { class: "sx-ac", role: "listbox" }) };
                document.body.append(ac.node);
            }
            ac.start = start; ac.end = pos; ac.items = items; ac.active = Math.min(ac.active || 0, items.length - 1);
            drawAc();
            const xy = caretXY(ta, start);
            const w = ac.node.offsetWidth, hgt = ac.node.offsetHeight;
            ac.node.style.left = Math.max(8, Math.min(xy.x, window.innerWidth - w - 8)) + "px";
            ac.node.style.top = (xy.y + hgt > window.innerHeight - 8 ? Math.max(8, xy.y - hgt - 22) : xy.y) + "px";
        };
        ta.addEventListener("input", update);
        ta.addEventListener("click", update);
        ta.addEventListener("keydown", (e) => {
            if (!ac || ac.ta !== ta) return;
            if (e.key === "ArrowDown") { e.preventDefault(); ac.active = (ac.active + 1) % ac.items.length; drawAc(); }
            else if (e.key === "ArrowUp") { e.preventDefault(); ac.active = (ac.active - 1 + ac.items.length) % ac.items.length; drawAc(); }
            else if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); pick(ac.items[ac.active]); }
            else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeAc(); }
        });
        ta.addEventListener("blur", () => setTimeout(() => { if (ac && ac.ta === ta && document.activeElement !== ta) closeAc(); }, 150));
    }
    function pick(item) {
        if (!ac || !item) return;
        if (item.more) {          // a camera move: then its amplitude and speed
            ac.items = item.more();
            ac.active = 0;
            drawAc();
            return;
        }
        const { ta, start, end } = ac;
        closeAc();
        insertAt(ta, start, end, item.ins);
        if (item.select) {        // a value to type at once (the time of a cut)
            const at = ta.value.indexOf(item.select, start);
            if (at >= 0) ta.setSelectionRange(at, at + item.select.length);
        }
    }
    // ---- « / » in a text: the camera vocabulary of MiniMax's guide (moves with their amplitude and speed), cuts to a
    // new shot, framings. What is inserted is plain English text, ready to finish.
    const MOVES = [
        ["push_in", "The camera pushes in{a}{s} toward "], ["pull_out", "The camera pulls out{a}{s}, revealing "],
        ["zoom_in", "The camera zooms in{a}{s} on "], ["zoom_out", "The camera zooms out{a}{s}, revealing "],
        ["pan_left", "The camera pans left{a}{s}, "], ["pan_right", "The camera pans right{a}{s}, "],
        ["truck_left", "The camera trucks left{a}{s}, following "], ["truck_right", "The camera trucks right{a}{s}, following "],
        ["tilt_up", "The camera tilts up{a}{s} to "], ["tilt_down", "The camera tilts down{a}{s} to "],
        ["pedestal_up", "The camera pedestals up{a}{s}, "], ["pedestal_down", "The camera pedestals down{a}{s}, "],
        ["arc", "The camera moves in an arc shot{a}{s} around "], ["tracking", "The camera follows in a tracking shot{s} as "],
        ["roll_cw", "The camera rolls clockwise{a}{s}, "], ["roll_ccw", "The camera rolls counterclockwise{a}{s}, "],
    ];
    const FIXED = [
        ["static", "The camera holds a static shot as "], ["shake_slightly", "The camera shakes slightly. "],
        ["shake_strongly", "The camera shakes strongly. "], ["pov", "Point-of-view shot: "],
    ];
    const FRAMINGS = [["extreme_close_up", "Extreme close-up on "], ["close_up", "Close-up on "], ["medium_shot", "Medium shot of "],
        ["medium_wide_shot", "Medium-wide shot of "], ["wide_shot", "Wide shot of "], ["over_shoulder", "Over-the-shoulder shot of "]];
    const AMPS = [["", "amp_medium"], [" with small amplitude", "amp_small"], [" with large amplitude", "amp_large"]];
    const SPEEDS = [["", "speed_normal"], [" at slow speed", "speed_slow"], [" at fast speed", "speed_fast"]];
    function cameraItems(ta, slash) {
        const out = [];
        const shots = Math.max(Number(ta.dataset.shot || 0), (ta.value.slice(0, slash).match(/\[Shot \d+\]/g) || []).length);
        if (ta.dataset.sec === "description" || ta.id === "rawPrompt") {
            const time = "00:00.000";
            out.push({ kind: "C", label: _t("sx.cam_cut"), hint: `[Shot ${shots + 1}] At ${time}, the shot cuts to …`,
                ins: `${slash > 0 && ta.value[slash - 1] !== "\n" ? "\n" : ""}[Shot ${shots + 1}] At ${time}, the shot cuts to `, select: time });
        }
        for (const [key, text] of MOVES) {
            const label = _t("sx.cam_" + key);
            out.push({ kind: "C", label, hint: text.replace("{a}", "").replace("{s}", "").trim() + " …", more: () => {
                const list = [];
                for (const [a, al] of key === "tracking" ? [AMPS[0]] : AMPS) for (const [sp, sl] of SPEEDS) {
                    const ins = text.replace("{a}", a).replace("{s}", sp);
                    list.push({ kind: "C", label: `${label} · ${_t("sx.cam_" + al)} · ${_t("sx.cam_" + sl)}`, hint: ins.trim() + " …", ins });
                }
                return list;
            } });
        }
        for (const [key, ins] of FIXED) out.push({ kind: "C", label: _t("sx.cam_" + key), hint: ins.trim(), ins });
        for (const [key, ins] of FRAMINGS) out.push({ kind: "F", label: _t("sx.cam_" + key), hint: ins.trim() + " …", ins });
        return out;
    }
    function drawAc() {
        ac.node.replaceChildren(...ac.items.map((it, i) => h("div", { class: `sx-ac-item${i === ac.active ? " on" : ""}`, role: "option",
            onmousedown: (e) => { e.preventDefault(); pick(it); },
            onmousemove: () => { if (ac.active !== i) { ac.active = i; drawAc(); } } },
            h("span", { class: `sx-k sx-k${it.kind}` }, it.kind),
            it.img ? zoom(h("img", { src: it.img, alt: "" }), it.label) : null,
            h("span", { class: "sx-ac-label" }, it.label),
            it.hint ? h("span", { class: "sx-ac-hint" }, it.hint) : null)));
    }


    // ------------------------------------------------------------------ what can be inserted
    const subjectsOf = (ctx) => H3.definitions(ctx.plan, ctx.clip).subjects;
    function fileUrl(ctx, label) {
        const item = H3.definitions(ctx.plan, ctx.clip).files[label];
        return item && item.file && ctx.media && ctx.media.fileUrl ? ctx.media.fileUrl(item.file) : null;
    }
    // 0.52.2: a picture's thumbnail shows it large when hovered (as in Resources)
    function zoom(img, label) { return window.H3Takes && window.H3Takes.zoomable ? window.H3Takes.zoomable(img, label) : img; }
    function subjectThumb(ctx, name, subjects) {
        const s = (subjects || subjectsOf(ctx))[name];
        const pic = s && (s.pictures || [])[0];
        return pic ? fileUrl(ctx, pic.file) : null;
    }
    function snippets(ctx, first) {
        const who = first ? "@" + first : "";
        const lang = ctx.lastLanguage();
        const list = [];
        if (ctx.free) {
            list.push({ label: _t("sections.silent_character"), ins: `${who} never speaks and keeps its mouth closed.` });
            list.push({ label: _t("sections.silent_ending"), ins: "End with a quiet half second without speech." });
        } else {
            list.push({ label: _t("sections.silent_character"), ins: `${who} never sings and keeps its mouth closed.` });
            list.push({ label: _t("sections.off_screen_singer"), ins: "Nobody sings on screen; the song is performed by an off-screen singer." });
            list.push({ label: _t("sections.music_sync"), ins: "The visible performance stays synchronized to it." });
        }
        list.push({ label: _t("sections.ending_in_motion"), ins: "End with the motion still in progress, so the next clip continues the same shot." });
        if (!ctx.free) list.push({ label: "<d>…</d>", ins: `<d>[${lang}] </d>` });
        return list;
    }
    function dialogueItems(ctx) {
        const c = ctx.clip, out = [];
        if (ctx.free) {
            for (const d of c.dialogue || []) {
                if (!String(d.text || "").trim()) continue;
                out.push({ label: _t("sections.line_of", { v0: d.speaker || "?" }), hint: d.text,
                    ins: `@${d.speaker} says: <d>[${d.language || ctx.lastLanguage()}] ${String(d.text).trim()}</d>` });
            }
        } else if (String(c.lyrics || "").trim()) {
            const first = H3.clipSubjects(ctx.plan, c, ctx.index)[0];
            out.push({ label: _t("sections.clip_lyrics"), hint: c.lyrics,
                ins: `${first ? "@" + first + " " : ""}sings with clearly readable mouth and jaw articulation: <d>[${ctx.lastLanguage()}] ${String(c.lyrics).trim()}</d>` });
        }
        return out;
    }
    function items(ctx) {
        const subjects = subjectsOf(ctx);
        const out = Object.entries(subjects).map(([n, s]) => ({ kind: "S", label: "@" + n, hint: `${KIND_ICON[s.kind || "person"] || ""} ${s.description || ""}`,
            ins: "@" + n, img: subjectThumb(ctx, n, subjects) }));
        dialogueItems(ctx).forEach((d) => out.push({ kind: "D", ...d }));
        snippets(ctx, H3.clipSubjects(ctx.plan, ctx.clip, ctx.index)[0]).forEach((p) => out.push({ kind: "P", label: p.label, hint: p.ins, ins: p.ins }));
        return out;
    }
    const dragText = (text) => (e) => { e.dataTransfer.setData("text/x-h3", text); e.dataTransfer.setData("text/plain", text); e.dataTransfer.effectAllowed = "copy"; };
    // character index under a point of a textarea (mirror element, one span per character)
    function indexFromPoint(ta, x, y) {
        const cs = getComputedStyle(ta), r = ta.getBoundingClientRect();
        const div = document.createElement("div");
        for (const p of ["fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "paddingTop", "paddingLeft", "paddingRight", "paddingBottom", "borderTopWidth", "borderLeftWidth", "borderRightWidth", "borderStyle", "boxSizing", "tabSize"]) div.style[p] = cs[p];
        Object.assign(div.style, { position: "fixed", left: r.left + "px", top: (r.top - ta.scrollTop) + "px", width: r.width + "px", whiteSpace: "pre-wrap", wordWrap: "break-word", visibility: "hidden", borderColor: "transparent" });
        const spans = [...ta.value].map((ch) => { const sp = document.createElement("span"); sp.textContent = ch; return sp; });
        div.append(...spans);
        document.body.append(div);
        let best = ta.value.length, bestD = Infinity;
        spans.forEach((sp, i) => {
            const b = sp.getBoundingClientRect();
            if (!b.height) return;
            const dy = y < b.top ? b.top - y : y > b.bottom ? y - b.bottom : 0;
            const dx = x < b.left ? b.left - x : x > b.right ? x - b.right : 0;
            const d = dy * 1000 + dx;
            if (d < bestD) { bestD = d; best = i + (x > b.left + b.width / 2 ? 1 : 0); }
        });
        div.remove();
        return best;
    }
    function acceptDrops(ta) {
        ta.addEventListener("dragover", (e) => { if ([...e.dataTransfer.types].includes("text/x-h3")) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
        ta.addEventListener("drop", (e) => {
            const text = e.dataTransfer.getData("text/x-h3");
            if (!text) return;
            e.preventDefault();
            const i = indexFromPoint(ta, e.clientX, e.clientY);
            const before = ta.value.slice(0, i);
            insertAt(ta, i, i, (before && !/[\s(]$/.test(before) ? " " : "") + text);
        });
    }


    // a project file dragged from the library (onto an anchor or a subject): {rel, kind}
    const dragFile = (rel, kind) => (e) => { e.dataTransfer.setData("text/x-h3-file", JSON.stringify({ rel, kind })); e.dataTransfer.effectAllowed = "copy"; };
    // 0.48.2: files dragged from the computer (Explorer, Finder) are imported into the project first; single: only the
    // first one (a place that takes one file: a missing picture, a picture to replace, an anchor)
    const isOsDrag = (e) => [...e.dataTransfer.types].includes("Files");
    const FOLDER_OF_KIND = { image: "images", voice: "voices" };
    const fitsKind = (file, kind) => (file.type || "").startsWith(kind === "image" ? "image/" : "audio/")
        || (kind === "image" ? /\.(png|jpe?g|webp|gif|bmp)$/i : /\.(wav|mp3|flac|ogg|m4a|aac)$/i).test(file.name);
    async function importDropped(e, kind, single) {
        const media = (window.H3Editor && window.H3Editor.media) || {};
        const files = [...e.dataTransfer.files];
        const ok = files.filter((f) => fitsKind(f, kind));
        if (!ok.length) { alert(_t(kind === "image" ? "sx.drop_an_image" : "sx.drop_a_voice")); return []; }
        if (!media.importDropped) return [];
        return media.importDropped(FOLDER_OF_KIND[kind], single ? ok.slice(0, 1) : ok);
    }
    function dropFile(node, kind, onFile, { single = false } = {}) {
        node.addEventListener("dragover", (e) => {
            if ([...e.dataTransfer.types].includes("text/x-h3-file") || isOsDrag(e)) { e.preventDefault(); e.stopPropagation(); node.classList.add("sx-over"); }
        });
        node.addEventListener("dragleave", () => node.classList.remove("sx-over"));
        node.addEventListener("drop", async (e) => {
            node.classList.remove("sx-over");
            if (isOsDrag(e) && e.dataTransfer.files.length) {
                e.preventDefault(); e.stopPropagation();
                for (const rel of await importDropped(e, kind, single)) onFile(rel);
                return;
            }
            const raw = e.dataTransfer.getData("text/x-h3-file");
            if (!raw) return;
            e.preventDefault(); e.stopPropagation();
            const f = JSON.parse(raw);
            if (f.kind !== kind) { alert(_t(kind === "image" ? "sx.drop_an_image" : "sx.drop_a_voice")); return; }
            onFile(f.rel);
        });
    }
    const KIND_OF_FOLDER = { images: "image", voices: "voice" };
    // a picture chosen among the project's images, or imported from the computer: a small window of thumbnails
    function pickImage() {
        const media = (window.H3Editor && window.H3Editor.media) || {};
        const res = media.resources ? media.resources() : { images: [] };
        return new Promise((resolve) => {
            const overlay = h("div", { class: "tk-modal sx-picker", style: "z-index:80" });
            const done = (rel) => { overlay.remove(); document.removeEventListener("keydown", onKey, true); resolve(rel || null); };
            const onKey = (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(null); } };
            const grid = h("div", { class: "sx-picker-grid" }, res.images.map((f) => h("button", { class: "sx-picker-item", title: f.name, onclick: () => done(f.path) },
                zoom(h("img", { src: media.fileUrl(f.path), alt: "", class: "sx-thumb" }), f.name), h("div", { class: "sx-file-name" }, f.name))));
            const box = h("div", { class: "tk-box tk-form wide" },
                h("div", { class: "tk-box-head" }, h("b", {}, _t("sx.pick_image")), h("span", { style: "flex:1" }),
                    media.importFiles ? h("button", { class: "primary sx-picker-import", onclick: async () => { const [p] = await media.importFiles("images"); if (p) done(p); } }, _t("sx.import_from_computer")) : null,
                    h("button", { onclick: () => done(null) }, _t("plan.close"))),
                h("div", { class: "hint" }, _t("sx.pick_image_hint")),
                res.images.length ? grid : h("div", { class: "hint" }, _t("sx.no_file")));
            dropFile(box, "image", (rel) => done(rel), { single: true });
            overlay.append(box);
            overlay.addEventListener("click", (e) => { if (e.target === overlay) done(null); });
            document.addEventListener("keydown", onKey, true);
            document.body.append(overlay);
        });
    }

    // ------------------------------------------------------------------ the editor of a clip
    // ctx: plan, clip, index, free, prevClip, changed(structural), toast, media, messages, compose (the server's result
    // for this clip, or null), lastLanguage(), locked (a generated clip, read-only)
    function render(card, ctx) {
        const c = ctx.clip;
        const override = typeof c.prompt_override === "string" && c.prompt_override.trim() !== "";
        const tabs = h("span", { class: "tabs sx-tabs" },
            h("button", { class: view.tab === "fields" ? "on" : "", onclick: () => { view.tab = "fields"; ctx.redraw(); } }, _t("sx.tab_fields")),
            h("button", { class: `sx-tab-h3 ${view.tab === "h3" ? "on" : ""}`, onclick: () => { view.tab = "h3"; ctx.redraw(); } },
                _t("sx.tab_h3") + (override ? " ✎" : "")));
        card.append(h("h2", {}, h("span", { class: "grow" }, _t("plan.prompt")), tabs));
        if (override) card.append(h("div", { class: "sx-warn sx-override" }, h("span", {}, _t(view.tab === "fields" ? "sx.override_fields" : "sx.override_h3")),
            h("button", { class: "small", onclick: () => { delete c.prompt_override; ctx.changed(true); } }, _t("sx.back_to_composed"))));
        if (view.tab === "h3") { renderH3(card, ctx); return; }
        card.append(anchorsRow(ctx));
        const getItems = () => items(ctx);
        const area = (key, label, hint, { one = false } = {}) => {
            const t = h("textarea", { class: `sx-ta${one ? " sx-one" : ""}`, "data-sec": key, spellcheck: "false", placeholder: hint, value: c[key] ?? "" });
            t.addEventListener("input", () => { if (t.value) c[key] = t.value; else delete c[key]; autosize(t); ctx.changed(false); });
            attachAc(t, getItems);
            acceptDrops(t);
            requestAnimationFrame(() => autosize(t));
            return h("div", { class: "sx-box", "data-field": key }, h("div", { class: "sx-head" }, h("span", { class: "sx-code" }, label), h("span", { class: "sx-hint" }, hint)),
                colorize(t, () => (ctx.plan || {}).subjects || {}));
        };
        if (ctx.edits) {
            // 0.52.4: a clip that edits a video: the common instruction (in the summary of every edited clip), read-only here
            card.append(h("div", { class: "sx-box sx-edit-instr" }, h("div", { class: "sx-head" }, h("span", { class: "sx-code" }, _t("sx.edit_common")),
                h("span", { class: "sx-hint" }, _t("sx.edit_common_hint")),
                ctx.locked || !ctx.editCommon ? null : h("button", { class: "small sx-edit-common", onclick: () => ctx.editCommon() }, _t("plan.common_instruction_edit")),
                ctx.locked || !ctx.retouch ? null : h("button", { class: "small rt-open", title: _t("retouch.entry_hint"), onclick: () => ctx.retouch() }, _t("retouch.open"))),
                h("div", { class: ctx.editInstruction ? "sx-edit-instr-text" : "hint" }, ctx.editInstruction || _t("plan.common_instruction_empty"))));
        }
        card.append(area("summary", _t("sx.summary"), ctx.edits ? _t("sx.summary_hint_edit") : _t("sx.summary_hint"), { one: true }));
        card.append(renderShotsAssistant(ctx, getItems));
        card.append(area("soundscape", _t("sx.soundscape"), ctx.free ? _t("sx.soundscape_hint_free") : _t("sx.soundscape_hint_music"), { one: true }));
        const musicBox = area("music", _t("sx.music"), ctx.free ? _t("sx.music_hint_free") : _t("sx.music_hint_music"), { one: true });
        if (ctx.free && !String(c.music || "").trim()) {
            const det = h("details", { class: "sx-box sx-fold sx-music-fold", open: view.musicOpen || null },
                h("summary", { class: "sx-fold-head" }, h("span", { class: "sx-code" }, _t("sx.music")),
                    h("span", { class: "sx-hint" }, _t("sx.music_fold_empty"))),
                musicBox);
            det.addEventListener("toggle", () => { view.musicOpen = det.open; if (det.open) { const ta = det.querySelector("textarea"); if (ta) requestAnimationFrame(() => autosize(ta)); } });
            card.append(det);
        } else {
            card.append(musicBox);
        }
        const uses = h("div", { class: "sx-box", id: "sxUses" });
        card.append(uses);
        drawUses(ctx, uses);
    }

    // ---- 0.66: Shot Assistant (style + mini-timeline + per-shot cards + unified dialogue blocks + camera tools)
    const TONE_PRESETS = ["delighted", "excited and breathless", "whispers softly", "shouts excitedly",
        "asks softly", "laughing", "off-screen, warm", "serious and calm", "surprised", "pleading", "tired"];
    const fmtDec = (v, d = 2) => Number(v || 0).toFixed(d).replace(".", typeof H3I18n !== "undefined" ? H3I18n.decimal() : ".");

    function renderShotsAssistant(ctx, getItems) {
        const c = ctx.clip;
        const subjects = subjectsOf(ctx);
        const subjectNames = Object.keys(subjects).sort((a, b) => ((subjects[a]?.kind || "person") === "person" ? 0 : 1) - ((subjects[b]?.kind || "person") === "person" ? 0 : 1));
        const model = parseDescription(c.description, { free: ctx.free, dialogue: c.dialogue || [], defaultLang: ctx.lastLanguage ? ctx.lastLanguage() : "French", subjects });
        const rows = H3.framesLegal(ctx.plan) ? H3.timeline(ctx.plan) : null;
        const row = rows ? rows[ctx.index - 1] : null;
        const visibleSec = Number.isInteger(c.frames) && c.frames > 0 ? c.frames / H3.FPS : (row ? row.shown / H3.FPS : 0);
        const clipStartSec = row ? row.visible / H3.FPS : 0;
        const contextSec = row ? row.context / H3.FPS : 0;
        const continues = !!c.continue && (ctx.index > 1 || !!ctx.plan.start_video);

        const wrap = h("div", { class: "sx-shots-wrap" });
        const miniTlHost = h("div", { class: "sx-minitl" });
        const speechBarHost = h("div", { class: "sx-speech-bar", id: "sxSpeechBar" });
        const listHost = h("div", { class: "sx-shot-list" });
        const rateBadges = [];   // per-shot live speech rate elements
        const timeBadges = [];   // per-shot live time/duration elements
        const shotTimeInputs = []; // per-shot { numIn, slider, maxAt } synced when dragging mini-timeline handles

        // Datalist of optional delivery/tone presets (created once per document)
        if (typeof document !== "undefined" && !document.getElementById("sxTonePresets")) {
            document.body.append(h("datalist", { id: "sxTonePresets" }, ...TONE_PRESETS.map((p) => h("option", { value: p }))));
        }

        function commit(structural = false) {
            const text = serializeDescription(model.style, model.shots);
            if (text) c.description = text; else delete c.description;
            if (ctx.free) syncDialogueFromShots(c, model.shots, model.orphans);
            ctx.changed(structural);
            if (!structural) {
                drawMiniTimeline();
                drawSpeechBar();
                updateShotBadges();
            }
        }

        function drawMiniTimeline() {
            const stats = shotSpeechStats(model.shots, visibleSec);
            const hasTimingIssue = stats.perShot.some((s) => s.timingBad);
            const keyframes = ((c.anchors && c.anchors.keyframes) || []).filter((k) => k && typeof k.at === "number");
            const head = h("div", { class: "sx-minitl-head" },
                h("span", { class: "sx-code" }, _t("sx.shots_title")),
                visibleSec > 0 ? h("span", { class: "sx-hint" }, _t("sx.minitl_span", { dur: fmtDec(visibleSec, 2) })) : null,
                contextSec > 0 ? h("span", { class: "sx-ctx-pill", title: _t("sx.minitl_ctx_title", { ctx: fmtDec(contextSec, 3) }) },
                    _t("sx.minitl_ctx_pill", { ctx: fmtDec(contextSec, 2) })) : null);
            const track = h("div", { class: "sx-minitl-track" });
            const tip = h("div", { class: "sx-minitl-tip", hidden: true });
            const segEls = [];
            if (visibleSec > 0) {
                const segColors = ["sx-seg-0", "sx-seg-1", "sx-seg-2", "sx-seg-3", "sx-seg-4"];
                stats.perShot.forEach((st, idx) => {
                    const s0 = st.start != null ? Math.max(0, Math.min(visibleSec, st.start)) : 0;
                    const s1 = st.end != null ? Math.max(s0, Math.min(visibleSec, st.end)) : visibleSec;
                    const leftPct = (s0 / visibleSec) * 100;
                    const widthPct = Math.max(2, ((s1 - s0) / visibleSec) * 100);
                    const seg = h("button", {
                        type: "button",
                        class: `sx-minitl-seg ${segColors[idx % segColors.length]}${st.timingBad ? " bad" : ""}${st.status === "bad" ? " fast" : ""}`,
                        style: `left:${leftPct.toFixed(2)}%;width:${widthPct.toFixed(2)}%`,
                        title: _t("sx.minitl_seg_title", { n: idx + 1, a: fmtDec(s0, 2), b: fmtDec(s1, 2), d: fmtDec(Math.max(0, s1 - s0), 2) }),
                        onmouseenter: () => {
                            const card = listHost.querySelector(`.sx-shot-card[data-shot-idx="${idx}"]`);
                            if (card) card.classList.add("sx-shot-hover");
                        },
                        onmouseleave: () => {
                            const card = listHost.querySelector(`.sx-shot-card[data-shot-idx="${idx}"]`);
                            if (card) card.classList.remove("sx-shot-hover");
                        },
                        onclick: () => {
                            const card = listHost.querySelector(`.sx-shot-card[data-shot-idx="${idx}"]`);
                            if (card) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
                        },
                    }, `P${idx + 1} · ${fmtDec(Math.max(0, s1 - s0), 1)}s`);
                    segEls[idx] = seg;
                    track.append(seg);
                });
                // Draggable seam handles between Shot i and Shot i+1
                if (!ctx.locked) {
                    for (let si = 1; si < model.shots.length; si++) {
                        const atVal = model.shots[si].at;
                        if (atVal == null || !Number.isFinite(atVal)) continue;
                        const pct = Math.max(0, Math.min(100, (atVal / visibleSec) * 100));
                        const handle = h("div", {
                            class: "sx-minitl-handle",
                            "data-shot-handle": String(si),
                            style: `left:${pct.toFixed(2)}%`,
                            title: _t("sx.minitl_drag_hint", { a: si, b: si + 1 }),
                        });
                        handle.addEventListener("mouseenter", () => {
                            for (const k of [si - 1, si]) {
                                const card = listHost.querySelector(`.sx-shot-card[data-shot-idx="${k}"]`);
                                if (card) card.classList.add("sx-shot-hover");
                            }
                        });
                        handle.addEventListener("mouseleave", () => {
                            if (handle.classList.contains("dragging")) return;
                            for (const k of [si - 1, si]) {
                                const card = listHost.querySelector(`.sx-shot-card[data-shot-idx="${k}"]`);
                                if (card) card.classList.remove("sx-shot-hover");
                            }
                        });
                        handle.addEventListener("pointerdown", (e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            if (handle.setPointerCapture) try { handle.setPointerCapture(e.pointerId); } catch (_) { /* synthetic */ }
                            handle.classList.add("dragging");
                            const rect = track.getBoundingClientRect();
                            const prevStart = si - 1 === 0 ? 0 : (model.shots[si - 1].at || 0);
                            const nextEnd = si + 1 < model.shots.length && Number.isFinite(model.shots[si + 1].at) ? model.shots[si + 1].at : visibleSec;
                            const minAt = Math.round((prevStart + 0.1) * 10) / 10;
                            const maxAt = Math.max(minAt, Math.round((nextEnd - 0.1) * 10) / 10);
                            let moved = false;
                            const applyAt = (val) => {
                                const clamped = Math.max(minAt, Math.min(maxAt, val));
                                if (clamped === model.shots[si].at) return;
                                moved = true;
                                model.shots[si].at = clamped;
                                const p = (clamped / visibleSec) * 100;
                                handle.style.left = `${p.toFixed(2)}%`;
                                tip.hidden = false;
                                tip.style.left = `${p.toFixed(2)}%`;
                                tip.textContent = `${fmtDec(clamped, 2)} s${contextSec > 0 ? " · H3 " + formatShotTime(clamped + contextSec) : ""}`;
                                if (segEls[si - 1]) {
                                    const d0 = Math.max(0, clamped - prevStart);
                                    segEls[si - 1].style.width = `${Math.max(2, (d0 / visibleSec) * 100).toFixed(2)}%`;
                                    segEls[si - 1].textContent = `P${si} · ${fmtDec(d0, 1)}s`;
                                }
                                if (segEls[si]) {
                                    const d1 = Math.max(0, nextEnd - clamped);
                                    segEls[si].style.left = `${p.toFixed(2)}%`;
                                    segEls[si].style.width = `${Math.max(2, (d1 / visibleSec) * 100).toFixed(2)}%`;
                                    segEls[si].textContent = `P${si + 1} · ${fmtDec(d1, 1)}s`;
                                }
                                const inp = shotTimeInputs[si];
                                if (inp) {
                                    inp.numIn.value = String(clamped);
                                    inp.slider.value = String(Math.max(0.1, Math.min(inp.maxAt, clamped)));
                                }
                                updateShotBadges();
                                drawSpeechBar();
                            };
                            const onMove = (ev) => {
                                if (!rect.width) return;
                                const raw = ((ev.clientX - rect.left) / rect.width) * visibleSec;
                                const step = ev.altKey ? 20 : 10;
                                applyAt(Math.round(raw * step) / step);
                            };
                            const onUp = () => {
                                window.removeEventListener("pointermove", onMove);
                                window.removeEventListener("pointerup", onUp);
                                window.removeEventListener("pointercancel", onUp);
                                handle.classList.remove("dragging");
                                tip.hidden = true;
                                for (const k of [si - 1, si]) {
                                    const card = listHost.querySelector(`.sx-shot-card[data-shot-idx="${k}"]`);
                                    if (card) card.classList.remove("sx-shot-hover");
                                }
                                if (moved) commit(true);
                            };
                            window.addEventListener("pointermove", onMove);
                            window.addEventListener("pointerup", onUp);
                            window.addEventListener("pointercancel", onUp);
                        });
                        track.append(handle);
                    }
                }
                keyframes.forEach((kf, kfi) => {
                    const pct = Math.max(0, Math.min(100, (kf.at / visibleSec) * 100));
                    const pin = h("span", {
                        class: `sx-minitl-kf${ctx.locked ? "" : " drag"}`,
                        style: `left:${pct.toFixed(2)}%`,
                        title: _t("sx.minitl_kf_title", { at: fmtDec(kf.at, 2), file: kf.file }),
                    }, "◆");
                    if (!ctx.locked) {
                        pin.addEventListener("pointerdown", (e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            const rect = track.getBoundingClientRect();
                            let moved = false;
                            const onMove = (ev) => {
                                if (!rect.width) return;
                                const raw = ((ev.clientX - rect.left) / rect.width) * visibleSec;
                                const clamped = Math.max(0.1, Math.min(Math.round((visibleSec - 0.1) * 10) / 10, Math.round(raw * 10) / 10));
                                if (clamped === kf.at) return;
                                moved = true;
                                kf.at = clamped;
                                const p = (clamped / visibleSec) * 100;
                                pin.style.left = `${p.toFixed(2)}%`;
                                tip.hidden = false;
                                tip.style.left = `${p.toFixed(2)}%`;
                                tip.textContent = `◆ ${kf.file} · ${fmtDec(clamped, 2)} s`;
                            };
                            const onUp = () => {
                                window.removeEventListener("pointermove", onMove);
                                window.removeEventListener("pointerup", onUp);
                                window.removeEventListener("pointercancel", onUp);
                                tip.hidden = true;
                                if (moved) ctx.changed(true);
                            };
                            window.addEventListener("pointermove", onMove);
                            window.addEventListener("pointerup", onUp);
                            window.addEventListener("pointercancel", onUp);
                        });
                    }
                    track.append(pin);
                });
            }
            const trackWrap = h("div", { class: "sx-minitl-trackwrap" }, track, tip);
            const bar = h("div", { class: "sx-minitl-row" },
                contextSec > 0 ? h("div", { class: "sx-minitl-ctx", title: _t("sx.minitl_ctx_title", { ctx: fmtDec(contextSec, 3) }) }, `↪ +${fmtDec(contextSec, 2)}s`) : null,
                trackWrap);
            const warnRow = hasTimingIssue ? h("div", { class: "sx-minitl-warn" },
                h("span", {}, _t("sx.minitl_warn_overflow")),
                ctx.locked ? null : h("button", { type: "button", class: "small", onclick: () => { fitShotTimestamps(model.shots, visibleSec); commit(true); } }, _t("sx.minitl_fit"))) : null;
            miniTlHost.replaceChildren(...[head, visibleSec > 0 ? bar : null, warnRow].filter(Boolean));
        }

        function drawSpeechBar() {
            if (!ctx.free) { speechBarHost.replaceChildren(); speechBarHost.hidden = true; return; }
            speechBarHost.hidden = false;
            const stats = shotSpeechStats(model.shots, visibleSec);
            const parts = [];
            if (stats.totalWords > 0 && visibleSec > 0) {
                const statusText = stats.totalStatus === "bad" ? _t("plan.too_fast_max_3")
                    : stats.totalStatus === "brisk" ? _t("plan.brisk") : _t("plan.comfortable");
                parts.push(h("div", { class: `sx-speech-total ${stats.totalStatus}` },
                    _t("plan.words_for_of_new_picture_words", { words: stats.totalWords, v1: `${fmtDec(visibleSec, 2)} s`, v2: fmtDec(stats.totalRate, 1), v3: statusText })));
                const fastShots = stats.perShot.filter((s) => s.status === "bad");
                if (fastShots.length) {
                    parts.push(h("div", { class: "sx-speech-warn" },
                        ...fastShots.map((s) => h("span", { class: "sx-speech-pill bad" },
                            _t("sx.shot_rate_warn", { n: s.index, words: s.words, dur: fmtDec(s.duration, 1), rate: fmtDec(s.rate, 1) })))));
                }
            } else {
                parts.push(h("div", { class: "hint" }, _t("sx.speech_empty_hint")));
            }
            if (model.orphans.length) {
                parts.push(h("div", { class: "sx-orphans" },
                    h("span", {}, _t("sx.orphans_notice", { count: model.orphans.length })),
                    ...model.orphans.map((o, oi) => h("div", { class: "sx-orphan-row" },
                        h("b", {}, `@${o.speaker || "?"}`), " « ", o.text, " » ",
                        ctx.locked ? null : h("button", { type: "button", class: "small", onclick: () => {
                            model.shots[0].blocks.push({ type: "line", speaker: o.speaker, language: o.language, tone: "", text: o.text });
                            model.orphans.splice(oi, 1);
                            commit(true);
                        } }, _t("sx.orphan_place")),
                        ctx.locked ? null : h("button", { type: "button", class: "small danger", onclick: () => {
                            model.orphans.splice(oi, 1);
                            commit(true);
                        } }, "✕")))));
            }
            speechBarHost.replaceChildren(...parts);
        }

        function updateShotBadges() {
            const stats = shotSpeechStats(model.shots, visibleSec);
            stats.perShot.forEach((st, i) => {
                const rb = rateBadges[i];
                if (rb) {
                    if (ctx.free && st.words > 0) {
                        rb.hidden = false;
                        rb.className = `sx-shot-rate ${st.status}`;
                        rb.textContent = st.duration != null
                            ? _t("sx.shot_rate_badge", { words: st.words, rate: fmtDec(st.rate, 1) })
                            : _t("sx.shot_words_only", { words: st.words });
                    } else rb.hidden = true;
                }
                const tb = timeBadges[i];
                if (tb) {
                    if (i === 0) {
                        tb.textContent = st.duration != null
                            ? _t("sx.shot1_span", { end: fmtDec(st.end, 2), dur: fmtDec(st.duration, 2) })
                            : "0,00 s";
                    } else if (st.start != null) {
                        const vidT = clipStartSec + st.start;
                        let txt = st.duration != null ? `${fmtDec(st.duration, 2)} s · ` : "";
                        txt += _t("sx.shot_video_at", { t: fmtDec(vidT, 2) });
                        if (contextSec > 0) txt += ` · H3 ${formatShotTime(st.start + contextSec)}`;
                        tb.textContent = txt;
                        tb.className = `sx-shot-timeinfo${st.timingBad ? " bad" : ""}`;
                    } else {
                        tb.textContent = _t("sx.shot_no_time");
                        tb.className = "sx-shot-timeinfo bad";
                    }
                }
            });
        }

        // Visual style field (per clip, inherited when creating the next clip)
        const styleTa = h("textarea", {
            class: "sx-ta sx-one sx-style", "data-sec": "style", spellcheck: "false",
            placeholder: _t("sx.style_placeholder"), value: model.style,
        });
        styleTa.addEventListener("input", () => { model.style = styleTa.value; autosize(styleTa); commit(false); });
        attachAc(styleTa, getItems);
        acceptDrops(styleTa);
        requestAnimationFrame(() => autosize(styleTa));
        wrap.append(h("div", { class: "sx-box sx-style-box" },
            h("div", { class: "sx-head" }, h("span", { class: "sx-code" }, _t("sx.style")), h("span", { class: "sx-hint" }, _t("sx.style_hint"))),
            colorize(styleTa, () => (ctx.plan || {}).subjects || {})));

        // Mini-timeline & speech summary bar
        wrap.append(miniTlHost, speechBarHost);

        // Continuity preview from previous clip (Requirement #4)
        let prevTail = "";
        if (continues && ctx.prevClip) {
            const pp = parseDescription(ctx.prevClip.description, { free: ctx.free, dialogue: ctx.prevClip.dialogue || [] });
            const lastShot = pp.shots[pp.shots.length - 1];
            const rawPrev = lastShot ? lastShot.blocks.map((b) => (b.type === "line" ? `« ${b.text} »` : b.text)).filter(Boolean).join(" ") : "";
            prevTail = rawPrev.length > 160 ? "…" + rawPrev.slice(-160).trim() : rawPrev;
        }

        // Helper to insert a camera/framing/snippet phrase into a shot's active action textarea
        function insertPhraseIntoShot(shotIdx, targetTaGetter, phrase) {
            const ta = targetTaGetter();
            if (!ta) return;
            const pos = ta.selectionStart != null ? ta.selectionStart : ta.value.length;
            const before = ta.value.slice(0, pos);
            const lead = before && !/\s$/.test(before) ? " " : "";
            insertAt(ta, pos, ta.selectionEnd != null ? ta.selectionEnd : pos, lead + phrase);
        }

        // Build each shot card
        model.shots.forEach((shot, si) => {
            let lastActionTa = null;
            const actionTas = [];
            const timeInfo = h("span", { class: "sx-shot-timeinfo" });
            const rateBadge = h("span", { class: "sx-shot-rate", hidden: true });
            timeBadges[si] = timeInfo;
            rateBadges[si] = rateBadge;

            // Timestamp controls for Shot > 1
            let timeControls = null;
            if (si > 0) {
                const maxAt = Math.max(0.2, Math.round((visibleSec - 0.1) * 10) / 10);
                const curAt = shot.at != null && Number.isFinite(shot.at) ? shot.at : "";
                const numIn = h("input", {
                    type: "number", class: "sx-shot-at", step: "0.1", min: "0.1", max: visibleSec > 0 ? String(maxAt) : null,
                    value: curAt === "" ? "" : String(curAt), placeholder: "0.0", title: _t("sx.shot_at_title"),
                });
                const slider = h("input", {
                    type: "range", class: "sx-shot-slider", step: "0.1", min: "0.1", max: String(maxAt),
                    value: curAt === "" ? String(Math.round(maxAt * 5) / 10) : String(Math.max(0.1, Math.min(maxAt, curAt))),
                });
                numIn.addEventListener("input", () => {
                    const v = parseShotTime(numIn.value);
                    shot.at = v;
                    if (v != null && visibleSec > 0) slider.value = String(Math.max(0.1, Math.min(maxAt, v)));
                    commit(false);
                });
                numIn.addEventListener("change", () => commit(true));
                slider.addEventListener("input", () => {
                    const v = Math.round(Number(slider.value) * 10) / 10;
                    shot.at = v;
                    numIn.value = String(v);
                    commit(false);
                });
                slider.addEventListener("change", () => commit(true));
                shotTimeInputs[si] = { numIn, slider, maxAt };
                timeControls = h("span", { class: "sx-shot-timewrap" },
                    h("label", { class: "sx-hint" }, _t("sx.shot_at_label")), numIn, h("span", { class: "sx-hint" }, "s"),
                    visibleSec > 0 ? slider : null);
            }

            // Quick Framing / Camera / H3 Tips dropdowns (Requirement #3)
            const getTargetTa = () => lastActionTa || actionTas[actionTas.length - 1] || null;
            const makeToolSelect = (cls, label, opts) => {
                const sel = h("select", { class: `sx-tool ${cls}`, title: label, onchange: () => {
                    if (!sel.value) return;
                    const val = sel.value;
                    sel.value = "";
                    insertPhraseIntoShot(si, getTargetTa, val);
                } }, h("option", { value: "" }, label), ...opts.map(([lbl, ins]) => h("option", { value: ins }, lbl)));
                return sel;
            };
            const framingSel = makeToolSelect("sx-tool-framing", _t("sx.tool_framing"), [
                ...FRAMINGS.map(([k, ins]) => [_t("sx.cam_" + k), ins]),
                [_t("sx.cam_pov"), "Point-of-view shot: "],
            ]);
            const cameraSel = makeToolSelect("sx-tool-camera", _t("sx.tool_camera"), [
                ...FIXED.filter(([k]) => k !== "pov").map(([k, ins]) => [_t("sx.cam_" + k), ins]),
                ...MOVES.map(([k, txt]) => [_t("sx.cam_" + k), txt.replace("{a}", "").replace("{s}", "")]),
            ]);
            const tipSel = makeToolSelect("sx-tool-tips", _t("sx.tool_tips"),
                snippets(ctx, H3.clipSubjects(ctx.plan, c, ctx.index)[0]).filter((p) => p.label !== "<d>…</d>").map((p) => [p.label, p.ins]));

            const head = h("div", { class: "sx-shot-head" },
                h("span", { class: "sx-shot-badge" }, _t("sx.shot_n", { n: si + 1 })),
                timeControls,
                timeInfo,
                h("span", { style: "flex:1" }),
                rateBadge,
                h("button", { type: "button", class: "small", title: _t("plan.move_up"), disabled: si === 0 || null, onclick: () => {
                    const prevAt = model.shots[si - 1].at, curAt = model.shots[si].at;
                    [model.shots[si - 1], model.shots[si]] = [model.shots[si], model.shots[si - 1]];
                    model.shots[0].at = 0;
                    if (si - 1 > 0) { model.shots[si - 1].at = prevAt; model.shots[si].at = curAt; }
                    else model.shots[1].at = curAt || (visibleSec ? Math.round(visibleSec * 5) / 10 : 3);
                    commit(true);
                } }, "↑"),
                h("button", { type: "button", class: "small", title: _t("plan.move_down"), disabled: si === model.shots.length - 1 || null, onclick: () => {
                    const curAt = model.shots[si].at, nextAt = model.shots[si + 1].at;
                    [model.shots[si], model.shots[si + 1]] = [model.shots[si + 1], model.shots[si]];
                    model.shots[0].at = 0;
                    if (si > 0) { model.shots[si].at = curAt; model.shots[si + 1].at = nextAt; }
                    else model.shots[1].at = nextAt || (visibleSec ? Math.round(visibleSec * 5) / 10 : 3);
                    commit(true);
                } }, "↓"),
                h("button", { type: "button", class: "small danger", title: _t("sx.shot_delete"), disabled: model.shots.length <= 1 || null, onclick: () => {
                    model.shots.splice(si, 1);
                    if (model.shots.length) model.shots[0].at = 0;
                    commit(true);
                } }, "✕"));

            const toolsRow = ctx.locked ? null : h("div", { class: "sx-shot-tools" }, framingSel, cameraSel, tipSel);

            const contBanner = si === 0 && continues && ctx.prevClip
                ? h("div", { class: "sx-cont-banner" },
                    h("b", {}, _t("sx.cont_from_prev", { name: ctx.prevClip.name || `clip ${ctx.index - 1}` })),
                    prevTail ? h("span", { class: "sx-cont-tail" }, " — " + prevTail) : null)
                : null;

            // Ordered blocks inside this shot (Action / Dialogue Line)
            const blockNodes = shot.blocks.map((blk, bi) => {
                if (blk.type === "line" && ctx.free) {
                    const spList = [...new Set([...subjectNames, blk.speaker].filter(Boolean))];
                    const spSel = h("select", { class: "sx-line-speaker", title: _t("sx.line_speaker_title"), onchange: (e) => { blk.speaker = e.target.value; commit(true); } },
                        h("option", { value: "", selected: !blk.speaker || null }, _t("sx.line_no_speaker")),
                        spList.map((s) => h("option", { value: s, selected: s === blk.speaker || null }, `${KIND_ICON[(subjects[s] || {}).kind || "person"] || ""} @${s}`)));
                    const toneIn = h("input", {
                        class: "sx-line-tone", list: "sxTonePresets", value: blk.tone || "",
                        placeholder: _t("sx.line_tone_placeholder"), title: _t("sx.line_tone_title"),
                        oninput: (e) => { blk.tone = e.target.value; commit(false); },
                    });
                    const langIn = h("input", {
                        class: "sx-line-lang", value: blk.language || "",
                        placeholder: "French", title: _t("sx.line_lang_title"),
                        oninput: (e) => { blk.language = e.target.value; commit(false); },
                    });
                    const txtIn = h("textarea", {
                        class: "sx-line-text", rows: "1", value: blk.text || "",
                        placeholder: _t("sx.line_text_placeholder"),
                        oninput: (e) => { blk.text = e.target.value; autosize(e.target); commit(false); },
                    });
                    requestAnimationFrame(() => autosize(txtIn));
                    return h("div", { class: "sx-line-block" },
                        h("div", { class: "sx-line-top" },
                            h("span", { class: "sx-line-ico" }, "💬"),
                            spSel, toneIn, langIn,
                            h("span", { class: "sx-block-acts" },
                                h("button", { type: "button", class: "small", title: _t("plan.move_up"), disabled: bi === 0 || null, onclick: () => { [shot.blocks[bi - 1], shot.blocks[bi]] = [shot.blocks[bi], shot.blocks[bi - 1]]; commit(true); } }, "↑"),
                                h("button", { type: "button", class: "small", title: _t("plan.move_down"), disabled: bi === shot.blocks.length - 1 || null, onclick: () => { [shot.blocks[bi], shot.blocks[bi + 1]] = [shot.blocks[bi + 1], shot.blocks[bi]]; commit(true); } }, "↓"),
                                h("button", { type: "button", class: "small danger", title: _t("plan.delete"), onclick: () => { shot.blocks.splice(bi, 1); if (!shot.blocks.length) shot.blocks.push({ type: "action", text: "" }); commit(true); } }, "✕"))),
                        txtIn);
                }
                // Action block
                const isFirstDesc = si === 0 && bi === 0;
                const ta = h("textarea", {
                    class: "sx-ta sx-shot-ta",
                    "data-sec": isFirstDesc ? "description" : null,
                    "data-shot": String(si + 1),
                    spellcheck: "false",
                    placeholder: ctx.edits ? _t("sx.description_hint_edit") : _t("sx.shot_action_placeholder"),
                    value: blk.text ?? "",
                });
                ta.addEventListener("focus", () => { lastActionTa = ta; });
                ta.addEventListener("input", () => { blk.text = ta.value; autosize(ta); commit(false); });
                attachAc(ta, getItems);
                acceptDrops(ta);
                requestAnimationFrame(() => autosize(ta));
                actionTas.push(ta);
                const multi = shot.blocks.length > 1;
                return h("div", { class: "sx-act-block" },
                    colorize(ta, () => (ctx.plan || {}).subjects || {}),
                    multi && !ctx.locked ? h("div", { class: "sx-act-acts" },
                        h("button", { type: "button", class: "small", title: _t("plan.move_up"), disabled: bi === 0 || null, onclick: () => { [shot.blocks[bi - 1], shot.blocks[bi]] = [shot.blocks[bi], shot.blocks[bi - 1]]; commit(true); } }, "↑"),
                        h("button", { type: "button", class: "small", title: _t("plan.move_down"), disabled: bi === shot.blocks.length - 1 || null, onclick: () => { [shot.blocks[bi], shot.blocks[bi + 1]] = [shot.blocks[bi + 1], shot.blocks[bi]]; commit(true); } }, "↓"),
                        h("button", { type: "button", class: "small danger", title: _t("plan.delete"), onclick: () => { shot.blocks.splice(bi, 1); if (!shot.blocks.length) shot.blocks.push({ type: "action", text: "" }); commit(true); } }, "✕")) : null);
            });

            const lastBlk = shot.blocks[shot.blocks.length - 1];
            const nextContinues = si === model.shots.length - 1 && ctx.nextClip && ctx.nextClip.continue;
            const foot = h("div", { class: "sx-shot-foot" },
                ctx.free && !ctx.locked ? h("button", { type: "button", class: "small sx-add-line", onclick: () => {
                    const clipSubs = H3.clipSubjects(ctx.plan, c, ctx.index);
                    const clipPerson = clipSubs.find((n) => !subjects[n] || (subjects[n].kind || "person") === "person");
                    const anyPerson = subjectNames.find((n) => (subjects[n] && (subjects[n].kind || "person") === "person"));
                    const lastLine = [...shot.blocks].reverse().find((b) => b.type === "line");
                    const lastSp = lastLine ? (lastLine.speaker || "") : (clipPerson || anyPerson || "");
                    shot.blocks.push({ type: "line", speaker: lastSp, language: ctx.lastLanguage ? ctx.lastLanguage() : "French", tone: "", text: "" });
                    commit(true);
                    requestAnimationFrame(() => {
                        const cards = document.querySelectorAll(`.sx-shot-card[data-shot-idx="${si}"] .sx-line-text`);
                        if (cards.length) cards[cards.length - 1].focus();
                    });
                } }, _t("sx.add_line")) : null,
                !ctx.locked && lastBlk && lastBlk.type === "line" ? h("button", { type: "button", class: "small sx-add-act", onclick: () => {
                    shot.blocks.push({ type: "action", text: "" });
                    commit(true);
                    requestAnimationFrame(() => {
                        const tas = document.querySelectorAll(`.sx-shot-card[data-shot-idx="${si}"] .sx-shot-ta`);
                        if (tas.length) tas[tas.length - 1].focus();
                    });
                } }, _t("sx.add_action")) : null,
                h("span", { style: "flex:1" }),
                nextContinues ? h("span", { class: "sx-hint" }, _t("sx.cont_to_next")) : null);

            listHost.append(h("div", { class: "sx-shot-card", "data-shot-idx": String(si) }, head, contBanner, toolsRow, ...blockNodes, foot));
        });

        wrap.append(listHost);
        if (!ctx.locked) {
            wrap.append(h("div", { class: "sx-shots-addrow" },
                h("button", { type: "button", class: "small sx-add-shot", onclick: () => {
                    const prevAt = model.shots[model.shots.length - 1].at || 0;
                    let suggested = visibleSec > 0 ? Math.round(((prevAt + visibleSec) / 2) * 10) / 10 : Math.round((prevAt + 3) * 10) / 10;
                    if (visibleSec > 0 && suggested >= visibleSec) suggested = Math.max(0.1, Math.round((visibleSec - 0.5) * 10) / 10);
                    if (suggested <= prevAt) suggested = Math.round((prevAt + 0.5) * 10) / 10;
                    model.shots.push({ at: suggested, blocks: [{ type: "action", text: "" }] });
                    commit(true);
                    requestAnimationFrame(() => {
                        const tas = document.querySelectorAll(".sx-shot-card:last-child .sx-shot-ta");
                        if (tas.length) tas[tas.length - 1].focus();
                    });
                } }, _t("sx.add_shot"))));
        }

        drawMiniTimeline();
        drawSpeechBar();
        updateShotBadges();
        return wrap;
    }
    // ---- anchors: first frame, keyframes, last frame (pictures of the project dropped or chosen)
    function anchorsRow(ctx) {
        const c = ctx.clip;
        const continues = !!c.continue && (ctx.index > 1 || !!ctx.plan.start_video);
        const a = c.anchors || {};
        const set = (mut) => { c.anchors = { ...(c.anchors || {}) }; mut(c.anchors); for (const k of ["first", "last"]) if (!c.anchors[k]) delete c.anchors[k];
            if (c.anchors.keyframes && !c.anchors.keyframes.length) delete c.anchors.keyframes; if (!Object.keys(c.anchors).length) delete c.anchors;
            pruneFiles(ctx.plan); ctx.changed(true); };
        const images = (ctx.media && ctx.media.resources ? ctx.media.resources().images : null) || [];
        const slot = (title, label, onSet, onClear, disabledWhy) => {
            const url = label ? fileUrl(ctx, label) : null;
            const choose = h("select", { class: "sx-anchor-pick", disabled: !!disabledWhy || null, title: disabledWhy || _t("sx.anchor_choose"),
                onchange: (e) => { if (e.target.value) onSet(fileLabel(ctx.plan, e.target.value, "image")); } },
                h("option", { value: "" }, label ? "…" : "+"), images.map((f) => h("option", { value: f.path }, f.name)));
            const node = h("div", { class: `sx-anchor${disabledWhy ? " off" : ""}`, title: disabledWhy || "" },
                h("div", { class: "sx-anchor-t" }, title),
                url ? zoom(h("img", { src: url, alt: "", class: "sx-thumb" }), title) : h("div", { class: "sx-thumb sx-thumb-empty" }, disabledWhy ? "🔒" : "—"),
                h("div", { class: "sx-row" }, choose, label ? h("button", { class: "small", title: _t("sx.anchor_remove"), onclick: onClear }, "✕") : null));
            if (!disabledWhy) dropFile(node, "image", (rel) => onSet(fileLabel(ctx.plan, rel, "image")));
            return node;
        };
        const keys = (a.keyframes || []).map((k, i) => {
            const at = h("input", { type: "number", class: "sx-at", step: "0.1", min: 0, value: k.at ?? "", title: _t("sx.keyframe_at_hint"),
                onchange: (e) => set((x) => { x.keyframes = [...x.keyframes]; x.keyframes[i] = { ...x.keyframes[i], at: Math.round((+e.target.value || 0) * 1000) / 1000 }; }) });
            const s = slot(_t("sx.anchor_keyframe"), k.file, (label) => set((x) => { x.keyframes = [...x.keyframes]; x.keyframes[i] = { ...x.keyframes[i], file: label }; }),
                () => set((x) => { x.keyframes = x.keyframes.filter((_y, j) => j !== i); }));
            s.append(h("div", { class: "sx-row sx-hint" }, _t("sx.keyframe_at"), at, "s"));
            return s;
        });
        const secs = Number.isInteger(c.frames) && c.frames > 0 ? c.frames / H3.FPS : 0;     // 0.64: visible length
        const anchorCount = (a.first ? 1 : 0) + (a.last ? 1 : 0) + (a.keyframes ? a.keyframes.length : 0);
        const det = h("details", { class: "sx-box sx-anchors sx-fold", open: anchorCount > 0 || view.anchorsOpen || null },
            h("summary", { class: "sx-fold-head" },
                h("span", { class: "sx-code" }, _t("sx.anchors")),
                h("span", { class: "sx-hint" }, anchorCount > 0 ? _t("sx.anchors_count", { count: anchorCount }) : _t("sx.anchors_empty")),
                h("span", { class: "sx-hint", style: "margin-left:auto" }, _t("sx.anchors_hint"))),
            h("div", { class: "sx-anchor-row" },
                slot(_t("sx.anchor_first"), a.first, (label) => set((x) => { x.first = label; }), () => set((x) => { delete x.first; }),
                    continues ? _t("sx.anchor_first_off") : null),
                ...keys,
                h("button", { class: "small sx-addkey", title: _t("sx.add_keyframe_hint"), onclick: () => {
                    const first = images[0];
                    if (!first) { alert(_t("sx.import_pictures_first")); return; }
                    set((x) => { x.keyframes = [...(x.keyframes || []), { at: Math.round(secs * 500) / 1000 || 1, file: fileLabel(ctx.plan, first.path, "image") }]; });
                } }, _t("sx.add_keyframe")),
                slot(_t("sx.anchor_last"), a.last, (label) => set((x) => { x.last = label; }), () => set((x) => { delete x.last; }))));
        det.addEventListener("toggle", () => { view.anchorsOpen = det.open; });
        return det;
    }
    // ---- the subjects of the clip (the ones its texts name), with their settings, and the counts H3 allows
    function drawUses(ctx, node) {
        const box = node || document.getElementById("sxUses");
        if (!box) return;
        const c = ctx.clip;
        const subjects = subjectsOf(ctx);
        const names = H3.clipSubjects(ctx.plan, c, ctx.index);
        const rows = names.map((name) => {
            const s = subjects[name];
            if (!s) return h("div", { class: "sx-row sx-use" }, h("span", { class: "sx-chip sx-chipX" }, "@" + name),
                h("span", { class: "sx-hint" }, _t("sx.unknown_subject")),
                ctx.locked ? null : h("button", { class: "small", onclick: () => editSubject(ctx, null, name) }, _t("sx.create_subject", { name })));
            const u = useOf(c, name);
            const defKeep = H3.defaultKeepFor ? H3.defaultKeepFor(s.kind) : (s.kind === "scene" ? "partial" : "identical");
            const keep = h("select", { class: "sx-keep", title: _t("sx.keep_hint"), onchange: (e) => { setUse(c, name, "keep", e.target.value, defKeep); ctx.changed(true); } },
                H3.KEEPS.map((k) => h("option", { value: k, selected: (u.keep || defKeep) === k || null, title: _t("sx.keep_h3_" + k) }, _t("sx.keep_" + k))));
            const voice = ctx.free && s.voice ? h("select", { class: "sx-voicekeep", title: _t("sx.voice_keep_hint"),
                onchange: (e) => { setUse(c, name, "voice_keep", e.target.value, "timbre"); ctx.changed(true); } },
                H3.VOICE_KEEPS.map((k) => h("option", { value: k, selected: (u.voice_keep || "timbre") === k || null }, "🎙 " + _t("sx.voice_keep_" + k)))) : null;
            // 0.62.4: when its voice goes with this clip
            const voiceUse = ctx.free && s.voice ? h("select", { class: "sx-voiceuse", title: _t("sx.voice_use_hint"),
                onchange: (e) => { setUse(c, name, "voice_use", e.target.value, "auto"); ctx.changed(true); } },
                H3.VOICE_USES.map((k) => h("option", { value: k, selected: (u.voice_use || "auto") === k || null }, _t("sx.voice_use_" + k)))) : null;
            const note = h("input", { class: "sx-note", value: u.note || "", placeholder: _t("sx.note_placeholder"), title: _t("sx.note_hint"),
                oninput: (e) => { setUse(c, name, "note", e.target.value.trim() ? e.target.value : "", ""); ctx.changed(false); } });
            const img = subjectThumb(ctx, name, subjects);
            const spk = ctx.compose && (ctx.compose.speakers || []).find(([n]) => n === name);
            return h("div", { class: "sx-row sx-use", "data-subject": name },
                spk ? h("span", { class: "sx-speaker", title: _t("sx.speaker_hint", { k: spk[1] }) }, `🗣 S${spk[1]}`) : null,
                h("span", { class: "sx-chip sx-chipS", draggable: "true", ondragstart: dragText("@" + name), title: s.description || "" },
                    img ? zoom(h("img", { src: img, alt: "" }), "@" + name) : h("span", {}, KIND_ICON[s.kind || "person"]), "@" + name),
                keep, voiceUse, voice, note);
        });
        const got = H3.clipFiles(ctx.plan, c, ctx.index);
        const edits = !!H3.editSlice(ctx.plan, ctx.index);
        const total = got.pictures.length + got.voices.length + (edits ? 1 : 0);
        const count = (n, max, label) => h("span", { class: n > max ? "sx-over-limit" : "" }, `${n}/${max} ${label}`);
        // 0.52.2: drawn again while typing (the composed prompt came back): the field being typed in keeps the focus
        // and the caret
        const act = document.activeElement;
        const was = act && box.contains(act) && act.closest(".sx-use") ? { subject: act.closest(".sx-use").dataset.subject,
            cls: [...act.classList].find((k) => k.startsWith("sx-")), start: act.selectionStart, end: act.selectionEnd } : null;
        box.replaceChildren(h("div", { class: "sx-head" }, h("span", { class: "sx-code" }, _t("sx.clip_subjects")), h("span", { class: "sx-hint" }, _t("sx.clip_subjects_hint"))),
            rows.length ? h("div", {}, ...rows) : h("div", { class: "hint" }, _t("sx.no_subject_named")),
            h("div", { class: "sx-quota" }, count(got.pictures.length, H3.MAX_REFS, "🖼"), " · ",
                ctx.free ? count(got.voices.length, H3.MAX_VOICES, "🎙") : null, ctx.free ? " · " : null,
                count(total, H3.MAX_REF_FILES, _t("sx.files"))));
        if (was && was.cls) {
            const again = [...box.querySelectorAll(".sx-use")].find((r) => r.dataset.subject === was.subject);
            const field = again && again.querySelector("." + was.cls);
            if (field) {
                field.focus();
                if (was.start != null && field.setSelectionRange) try { field.setSelectionRange(was.start, was.end); } catch (_) { /* a select */ }
            }
        }
    }
    // ---- the H3 prompt: composed by the server, editable (prompt_override); the numbers of the clip beside it
    function renderH3(card, ctx) {
        const c = ctx.clip;
        const made = ctx.compose;
        const override = typeof c.prompt_override === "string" && c.prompt_override.trim() !== "";
        const legend = h("div", { class: "sx-legend", id: "sxLegend" });
        const ta = h("textarea", { class: "sx-ta sx-h3", spellcheck: "false", id: "rawPrompt",
            value: override ? c.prompt_override : made ? made.prompt : "" });
        ta.addEventListener("input", () => { c.prompt_override = ta.value; autosize(ta); ctx.changed(false); });
        attachAc(ta, () => items(ctx));
        requestAnimationFrame(() => autosize(ta));
        card.append(h("div", { class: "hint" }, _t(override ? "sx.h3_hint_override" : "sx.h3_hint")), legend,
            made || override ? colorize(ta, () => (ctx.plan || {}).subjects || {}, { h3: true }) : h("div", { class: "hint" }, _t("sx.composing")));
        drawLegend(ctx, legend);
    }
    function drawLegend(ctx, node) {
        const box = node || document.getElementById("sxLegend");
        if (!box) return;
        const made = ctx.compose;
        if (!made) { box.replaceChildren(); return; }
        const L = made.legend;
        const subjects = subjectsOf(ctx);
        const fileName = (label) => { const f = H3.definitions(ctx.plan, ctx.clip).files[label]; return f && f.file ? f.file.split("/").pop() : label; };
        box.replaceChildren(
            ...L.subjects.map((n, i) => h("span", { class: "sx-chip sx-chipS", title: (subjects[n] || {}).description || "" }, `<Subject ${i + 1}> = @${n}`)),
            ...L.pictures.map((f, i) => h("span", { class: "sx-chip sx-chipR", title: fileName(f) },
                fileUrl(ctx, f) ? zoom(h("img", { src: fileUrl(ctx, f), alt: "" }), `<Picture ${i + 1}>`) : null, `<Picture ${i + 1}>`)),
            ...L.audio.map((f, i) => h("span", { class: "sx-chip sx-chipD", title: f === "<video sound>" ? _t("sx.video_sound") : fileName(f) },
                `<Audio ${i + 1}> ${f === "<video sound>" ? "🎞" : "🎙 " + fileName(f)}`)),
            ...(L.video ? [h("span", { class: "sx-chip sx-chipP" }, `<Video 1> 🎞`)] : []),
            ...(made.speakers || []).map(([n, k]) => h("span", { class: "sx-chip sx-chipD", title: _t("sx.speaker_hint", { k }) }, `(S${k}) = @${n}`)));
    }
    // the parts of the editor that follow the server's answer (the whole editor is not drawn again: the caret stays)
    function refreshCompose(ctx) {
        drawLegend(ctx);
        const ta = document.querySelector("textarea.sx-h3");
        const c = ctx.clip;
        if (ta && !(typeof c.prompt_override === "string" && c.prompt_override.trim()) && ctx.compose && document.activeElement !== ta) {
            ta.value = ctx.compose.prompt;
            autosize(ta);
        }
        drawUses(ctx);
        refreshChecks(ctx);
    }

    // ------------------------------------------------------------------ a subject of the plan (window)
    // name null: a new subject (`suggest`: the name typed in a text)
    function editSubject(ctx, name, suggest) {
        const plan = ctx.plan;
        plan.subjects = plan.subjects || {};
        const isNew = !name;
        const s = JSON.parse(JSON.stringify(isNew ? { kind: "person", description: "", pictures: [] } : plan.subjects[name]));
        const media = ctx.media || {};
        const res = media.resources ? media.resources() : { images: [], voices: [] };
        const nameIn = h("input", { class: "sx-sname", value: name || suggest || "", placeholder: _t("sx.subject_name_placeholder") });
        const kind = h("select", { class: "sx-skind" }, H3.SUBJECT_KINDS.map((k) => h("option", { value: k, selected: (s.kind || "person") === k || null }, `${KIND_ICON[k]} ${_t("sx.kind_" + k)}`)));
        const desc = h("textarea", { class: "sx-ta sx-sdesc", placeholder: _t("sx.subject_desc_placeholder"), value: s.description || "" });
        const pics = h("div", { class: "sx-pics" });
        const frozen = !isNew && (ctx.frozenSubjects || []).includes(name);
        // 0.48.2: a file the plan declares without an image yet (an imported plan) gets one here; applied on « save »,
        // under its own label: its note, the role of the picture and every other use of the label keep it
        const fills = {};
        const relOf = (label) => fills[label] || (plan.files[label] || {}).file || null;
        const drawPics = () => {
            pics.replaceChildren(...(s.pictures || []).map((p, i) => {
                const rel = relOf(p.file);
                const note = (plan.files[p.file] || {}).note || "";
                // an empty label gets the image; a picture already there is replaced for this subject only
                const setRel = (r) => { if (!r) return; if (rel) p.file = fileLabel(plan, r, "image"); else fills[p.file] = r; drawPics(); };
                const choose = async () => { if (!frozen) setRel(await pickImage()); };
                const thumb = rel
                    ? zoom(h("img", { src: media.fileUrl ? media.fileUrl(rel) : "", alt: "", class: "sx-thumb sx-pic-thumb", title: frozen ? "" : _t("sx.replace_picture"), onclick: choose }), p.role || rel.split("/").pop())
                    : h("div", { class: "sx-thumb sx-pic-missing", title: _t("sx.missing_picture_title", { label: p.file }) + (note ? "\n" + note : ""), onclick: choose },
                        h("b", {}, p.file), note ? h("span", {}, note) : null, h("span", { class: "sx-pic-missing-act" }, _t("sx.missing_picture_choose")));
                const item = h("div", { class: `sx-pic${rel ? "" : " missing"}`, "data-label": p.file },
                    thumb,
                    h("input", { class: "sx-role", value: p.role || "", placeholder: _t("sx.role_placeholder", { v0: _t("sx.role_default_" + kind.value) }),
                        oninput: (e) => { if (e.target.value.trim()) p.role = e.target.value; else delete p.role; } }),
                    h("button", { class: "small", title: _t("sx.remove_picture"), onclick: () => { s.pictures.splice(i, 1); drawPics(); } }, "✕"));
                if (!frozen) dropFile(item, "image", setRel, { single: true });
                return item;
            }),
            h("div", { class: "sx-pic sx-pic-add" },
                h("select", { class: "sx-addpic", onchange: (e) => { if (e.target.value) { s.pictures = [...(s.pictures || []), { file: fileLabel(plan, e.target.value, "image") }]; drawPics(); } } },
                    h("option", { value: "" }, _t("sx.add_picture")), res.images.map((f) => h("option", { value: f.path }, f.name))),
                media.importFiles ? h("button", { class: "small", onclick: async () => {
                    const paths = await media.importFiles("images");
                    for (const p of paths || []) s.pictures = [...(s.pictures || []), { file: fileLabel(plan, p, "image") }];
                    drawPics();
                } }, _t("sx.import")) : null,
                h("span", { class: "hint" }, _t("sx.or_drop_a_picture"))));
        };
        if (!frozen) dropFile(pics, "image", (rel) => { s.pictures = [...(s.pictures || []), { file: fileLabel(plan, rel, "image") }]; drawPics(); });
        kind.addEventListener("change", drawPics);
        drawPics();
        // a voice the plan declares without a file yet stays chosen (« to supply ») until another one is picked
        const missingVoice = s.voice && !relOf(s.voice) ? s.voice : null;
        const voice = h("select", { class: "sx-svoice", disabled: !ctx.free || null, title: ctx.free ? "" : _t("sx.voice_music_video") },
            h("option", { value: "" }, _t("sx.no_voice")),
            missingVoice ? h("option", { value: "label:" + missingVoice, selected: true }, _t("sx.voice_to_supply", { label: missingVoice })) : null,
            res.voices.map((f) => h("option", { value: f.path, selected: (s.voice && relOf(s.voice) === f.path) || null }, f.name)));
        if (ctx.free && !frozen) dropFile(voice, "voice", (rel) => { voice.append(h("option", { value: rel, selected: true }, rel.split("/").pop())); voice.value = rel; }, { single: true });
        const body = h("div", { class: "sx-subject-form" },
            h("div", { class: "grid2" }, h("label", {}, _t("sx.subject_name")), nameIn, h("label", {}, _t("sx.subject_kind")), kind),
            isNew ? null : usageLine({ ...ctx, selectClip: (k) => { overlay.remove(); if (ctx.selectClip) ctx.selectClip(k); } }, usage(plan)[name]),
            h("label", {}, _t("sx.subject_desc")), desc,
            h("label", {}, _t("sx.subject_pictures")), h("div", { class: "hint" }, _t("sx.subject_pictures_hint")), pics,
            h("label", {}, _t("sx.subject_voice")), h("div", { class: "sx-row" }, voice,
                media.importFiles && ctx.free ? h("button", { class: "small", onclick: async () => {
                    const [p] = await media.importFiles("voices");
                    if (p) { voice.append(h("option", { value: p, selected: true }, p.split("/").pop())); voice.value = p; }
                } }, _t("sx.import")) : null));
        const overlay = h("div", { class: "tk-modal", style: "z-index:70" });
        const close = () => overlay.remove();
        const save = () => {
            const newName = nameIn.value.trim();
            if (!H3.SUBJECT_NAME_RE.test(newName)) { alert(_t("sx.subject_name_invalid")); return; }
            if (newName !== name && newName in plan.subjects) { alert(_t("sx.subject_name_taken", { name: newName })); return; }
            for (const [label, rel] of Object.entries(fills)) if (plan.files[label]) plan.files[label].file = rel;
            s.kind = kind.value;
            if (desc.value.trim()) s.description = desc.value.trim(); else delete s.description;
            if (voice.value.startsWith("label:")) s.voice = voice.value.slice(6);
            else if (voice.value && missingVoice && plan.files[missingVoice]) { plan.files[missingVoice].file = voice.value; s.voice = missingVoice; }   // the declared voice gets its file
            else if (voice.value) s.voice = fileLabel(plan, voice.value, "voice"); else delete s.voice;
            if (!isNew && newName !== name) renameSubject(plan, name, newName, ctx.isLocked || ctx.lockedCount || 0);
            plan.subjects[newName] = s;
            pruneFiles(plan);
            close();
            ctx.changed(true);
            if (isNew && ctx.toast) ctx.toast(_t("sx.subject_created", { name: newName }));
        };
        const remove = async () => {
            const users = (plan.clips || []).filter((c, i) => !(ctx.isLocked ? ctx.isLocked(i) : i < (ctx.lockedCount || 0)) && H3.clipSubjects(plan, c, i + 1).includes(name)).length;
            if (!(await H3Dialog.confirm(users ? _t("sx.delete_subject_used", { name, count: users }) : _t("sx.delete_subject", { name })))) return;
            delete plan.subjects[name];
            pruneFiles(plan);
            close();
            ctx.changed(true);
        };
        // 0.48: a subject of a master plan frozen by the takes of its branch is shown, not changed
        if (frozen) {
            for (const el of body.querySelectorAll("input, textarea, select, button")) { el.disabled = true; if (el.tagName !== "SELECT") el.readOnly = true; }
            body.prepend(h("div", { class: "locked-banner sx-frozen-subject" }, _t("sx.subject_frozen")));
        }
        overlay.append(h("div", { class: "tk-box tk-form wide" },
            h("div", { class: "tk-box-head" }, h("b", {}, isNew ? _t("sx.new_subject") : _t("sx.subject_title", { name })), h("span", { style: "flex:1" }),
                isNew || frozen ? null : h("button", { class: "danger", onclick: remove }, _t("sx.delete")),
                h("button", { onclick: close }, _t("plan.close")), frozen ? null : h("button", { class: "primary sx-save", onclick: save }, _t("sx.save"))),
            body));
        overlay.addEventListener("click", (e) => { if (e.target === overlay) close(); });
        document.body.append(overlay);
        requestAnimationFrame(() => { autosize(desc); (isNew ? nameIn : desc).focus(); });
    }

    // ------------------------------------------------------------------ the library (right column)
    function palette(side, ctx) {
        const plan = ctx.plan;
        const sect = (title, ...kids) => h("section", { class: "box sx-pal" }, h("h2", {}, title), ...kids);
        const media = ctx.media || {};
        // subjects of the plan
        const subjects = plan.subjects || {};
        const used = ctx.clip ? H3.clipSubjects(plan, ctx.clip, ctx.index) : [];
        const where = usage(plan);
        const list = Object.entries(subjects).map(([n, s]) => {
            const thumbs = (s.pictures || []).map((p) => { const rel = (plan.files[p.file] || {}).file; return rel && media.fileUrl ? zoom(h("img", { src: media.fileUrl(rel), alt: "", title: p.role || "", class: "sx-mini" }), p.role || rel.split("/").pop())
                : h("span", { class: "sx-mini sx-mini-missing", title: _t("sx.missing_picture_title", { label: p.file }) }, "?"); });
            const lit = () => ctx.lightClips && ctx.lightClips(where[n] || []), unlit = () => ctx.lightClips && ctx.lightClips([]);
            return h("div", { class: `sx-lib-subject${used.includes(n) ? " in-clip" : ""}`, "data-subject": n, onmouseenter: lit, onmouseleave: unlit },
                h("span", { class: "sx-chip sx-chipS", draggable: "true", ondragstart: dragText("@" + n), title: _t("sx.drag_subject") }, `${KIND_ICON[s.kind || "person"]} @${n}`),
                h("span", { class: "sx-lib-thumbs" }, ...thumbs, s.voice ? h("span", { title: _t("sx.has_voice") }, "🎙") : null),
                h("button", { class: "small sx-edit", title: (ctx.frozenSubjects || []).includes(n) ? _t("sx.subject_frozen_short") : _t("sx.edit_subject"), onclick: () => editSubject(ctx, n) },
                    (ctx.frozenSubjects || []).includes(n) ? "🔒" : "✎"),
                h("div", { class: "sx-desc" }, s.description || ""),
                usageLine(ctx, where[n]));
        });
        side.append(sect(_t("sx.library_subjects"),
            h("div", { class: "hint" }, _t("sx.library_subjects_hint")),
            list.length ? h("div", {}, ...list) : h("div", { class: "hint" }, _t("sx.no_subject_yet")),
            h("button", { class: "small sx-newsubject", onclick: () => editSubject(ctx, null) }, _t("sx.new_subject_button"))));
        // 0.48.2: the files the plan declares without an image or a voice yet (an imported plan): filled here, under their label
        const missing = Object.entries(plan.files || {}).filter(([, f]) => f && !f.file && (f.kind === "image" || (f.kind === "voice" && ctx.free)));
        if (missing.length && media.fileUrl) {
            const users = (label) => Object.entries(subjects).filter(([, s]) => (s.pictures || []).some((p) => p.file === label) || s.voice === label).map(([n]) => "@" + n);
            const set = (label) => (rel) => { if (!rel || !plan.files[label]) return; plan.files[label].file = rel; ctx.changed(true); };
            side.append(sect(_t("sx.missing_files"), h("div", { class: "hint" }, _t("sx.missing_files_hint")),
                ...missing.map(([label, f]) => {
                    const row = h("div", { class: "sx-missing", "data-label": label },
                        h("div", { class: "sx-missing-head" }, h("b", {}, (f.kind === "voice" ? "🎙 " : "🖼 ") + label),
                            h("span", { class: "hint" }, users(label).join(" ")), h("span", { style: "flex:1" }),
                            f.kind === "image" ? h("button", { class: "small", onclick: async () => set(label)(await pickImage()) }, _t("sx.missing_picture_choose"))
                                : media.importFiles ? h("button", { class: "small", onclick: async () => { const [p] = await media.importFiles("voices"); set(label)(p); } }, _t("sx.import")) : null),
                        f.note ? h("div", { class: "hint" }, f.note) : null);
                    dropFile(row, f.kind, set(label), { single: true });
                    return row;
                })));
        }
        // files of the project
        const res = media.resources ? media.resources() : null;
        if (res) {
            const tab = (k) => h("button", { class: view.files === k ? "on" : "", onclick: () => { view.files = k; ctx.redraw(); } }, _t("sx.files_" + k));
            const files = (res[view.files] || []).map((f) => {
                const kind = KIND_OF_FOLDER[view.files];
                const url = media.fileUrl(f.path);
                return h("div", { class: "sx-file", draggable: "true", ondragstart: dragFile(f.path, kind), title: f.name },
                    kind === "image" ? zoom(h("img", { src: url, alt: f.name, class: "sx-thumb" }), f.name) : h("div", { class: "sx-thumb sx-thumb-empty" }, "🎙"),
                    h("div", { class: "sx-file-name" }, f.name),
                    kind === "voice" ? playButton(url) : null);
            });
            const box = sect(_t("sx.library_files"),
                h("div", { class: "tabs sx-filetabs" }, tab("images"), tab("voices"),
                    media.importFiles ? h("button", { class: "small", onclick: async () => { await media.importFiles(view.files); ctx.redraw(); } }, _t("sx.import")) : null),
                h("div", { class: "hint" }, _t("sx.library_files_hint")),
                files.length ? h("div", { class: "sx-files" }, ...files) : h("div", { class: "hint" }, _t("sx.no_file")));
            // files dropped from the computer are imported (images, or voices on the voices tab)
            box.classList.add("sx-files-box");
            box.addEventListener("dragover", (e) => { if (isOsDrag(e)) { e.preventDefault(); box.classList.add("sx-over"); } });
            box.addEventListener("dragleave", () => box.classList.remove("sx-over"));
            box.addEventListener("drop", async (e) => {
                box.classList.remove("sx-over");
                if (!isOsDrag(e) || !e.dataTransfer.files.length) return;
                e.preventDefault();
                const done = await importDropped(e, KIND_OF_FOLDER[view.files], false);
                if (done.length) ctx.redraw();
            });
            side.append(box);
        }
        if (ctx.clip) {
            if (!ctx.free) {
                const dl = dialogueItems(ctx);
                if (dl.length) side.append(sect(_t("sections.lyrics"), ...dl.map((d) => h("div", { class: "sx-dl" },
                    h("span", { class: "sx-chip sx-chipD", draggable: "true", ondragstart: dragText(d.ins), title: d.ins }, `⠿ ${d.label}`),
                    h("div", { class: "sx-dltext" }, d.hint)))));
            }
            side.append(sect(_t("sections.stock_sentences"), h("div", { class: "sx-chips" }, snippets(ctx, used[0]).map((p) =>
                h("span", { class: "sx-chip sx-chipP", draggable: "true", ondragstart: dragText(p.ins), title: p.ins }, p.label)))));
            side.append(checksBox(ctx));
        }
    }
    function checksBox(ctx) {
        const checks = (ctx.messages || []).map((m) => ({ level: m.level, text: m.text }));
        return h("section", { class: "box sx-pal", id: "sxChecks" }, h("h2", {}, _t("sections.clip_checks")),
            checks.length ? h("ul", { class: "vlist" }, checks.map((m) => h("li", { class: m.level }, m.text)))
                : h("div", { class: "hint", style: "color:var(--ok)" }, _t("sections.nothing_to_report")));
    }
    function refreshChecks(ctx) {
        const old = document.getElementById("sxChecks");
        if (old) old.replaceWith(checksBox(ctx));
    }
    function playButton(url) {
        const audio = h("audio", { src: url, preload: "none" });
        const b = h("button", { class: "small", title: _t("sections.play_the_voice"), onclick: (e) => { e.stopPropagation(); if (audio.paused) { audio.currentTime = 0; audio.play(); } else audio.pause(); } }, _t("sections.voice_2"));
        audio.addEventListener("play", () => { b.textContent = _t("sections.voice_3"); });
        audio.addEventListener("pause", () => { b.textContent = _t("sections.voice_2"); });
        audio.addEventListener("ended", () => { b.textContent = _t("sections.voice_2"); });
        return h("span", {}, b, audio);
    }

    return {
        highlight, colorize, usage,
        fileLabel, pruneFiles, renameSubject, useOf, setUse, inheritedClip,
        formatShotTime, parseShotTime, parseDescription, formatLineBlock, serializeDescription,
        syncDialogueFromShots, shotSpeechStats, fitShotTimestamps,
        render, palette, refreshChecks, refreshCompose, editSubject, closeAc, attachAc, acceptDrops, KIND_ICON,
    };
})();
if (typeof module !== "undefined") module.exports = H3Sections;
