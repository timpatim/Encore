// 0.53, « Images à retoucher »: the names of the frames, the frames cut for the clips chosen, where the retouched
// pictures go (and what is refused), the anchors they become.
global.H3I18n = { t: (k, v) => k + (v ? " " + JSON.stringify(v) : ""), decimal: () => "," };
global.H3 = require("../../ui/plan_core.js");
const R = require("../../ui/plan_retouch.js");
const assert = require("assert");

// file names: first frame, last frame, keyframe; text after the name allowed; other names refused
assert.deepStrictEqual(R.parseName("clip03_debut.png"), { clip: 3, kind: "first", at: null });
assert.deepStrictEqual(R.parseName("clip3_début (1).jpg"), { clip: 3, kind: "first", at: null });
assert.deepStrictEqual(R.parseName("clip03_fin_v2.png"), { clip: 3, kind: "last", at: null });
assert.deepStrictEqual(R.parseName("clip03_04.500s.png"), { clip: 3, kind: "key", at: 4.5 });
assert.deepStrictEqual(R.parseName("C:\\retouche\\clip12_7,25s-final.webp"), { clip: 12, kind: "key", at: 7.25 });
for (const bad of ["clip03_final.png", "photo.png", "clip03_fin.psd", "clip_fin.png", "clip03.png"]) assert.strictEqual(R.parseName(bad), null, bad);

// an edited video: 3 clips cut on its shots (the 3rd continues the 2nd), a 4th after the segment
const plan = {
    version: 8, mode: "free", files: { source: { kind: "video" }, rue: { kind: "image", file: "refs/images/rue.png" } },
    subjects: { rue: { kind: "place", pictures: [{ file: "rue" }] } },
    edit_video: { ref: "source", start: 0, end: 21 },
    clips: [{ name: "a", frames: 209, description: "<Video 1> @rue" }, { name: "b", frames: 192, description: "<Video 1>" },
        { name: "c", frames: 102, continue: true, description: "<Video 1>" }, { name: "d", frames: 102, continue: true, description: "x" }],
};
const rows = H3.timeline(plan);
assert.deepStrictEqual(rows.map((r) => r.context), [0, 0, 39, 39]);      // 0.64: a new scene has no lead-in
// default: the first frame of each scene (not of a clip that continues), the last frame of each clip; never clip 4
let picks = R.picksFor(plan, [1, 2, 3, 4]);
assert.deepStrictEqual(picks.map((p) => `${p.clip}${p.kind}`), ["1first", "1last", "2first", "2last", "3last"]);
// one frame every 3 s of new picture, in the clips with at least 6 s of it, on the 24 fps grid (0.64: times from the
// visible start of the clip)
picks = R.picksFor(plan, [1, 2, 3], { first: false, last: false, every: 3 });
assert.deepStrictEqual(picks.map((p) => [p.clip, p.at]), [[1, 3], [1, 6], [2, 3], [2, 6]]);

// the retouched pictures dropped: placed by their names, with what is refused and why
const files = ["clip01_debut.png", "clip02_fin.png", "clip02_04.625s.png", "clip03_debut.png", "clip04_fin.png", "clip09_fin.png",
    "photo.png", "clip01_20.000s.png", "clip02_fin_v2.png"].map((name) => ({ name }));
const got = R.placements(plan, files);
const state = Object.fromEntries(got.map((r) => [r.file.name, r.ok ? "ok" : r.why.split(" ")[0]]));
assert.deepStrictEqual(state, {
    "clip01_debut.png": "ok", "clip02_fin.png": "retouch.why_twice", "clip02_04.625s.png": "ok", "clip03_debut.png": "retouch.why_continues",
    "clip04_fin.png": "retouch.why_not_edited", "clip09_fin.png": "retouch.why_no_clip", "photo.png": "retouch.why_name",
    "clip01_20.000s.png": "retouch.why_time", "clip02_fin_v2.png": "ok",
});
// a generated (locked) clip takes no anchor
assert.ok(!R.placements(plan, [{ name: "clip01_fin.png" }], (i0) => i0 === 0)[0].ok);
// an anchor already there is replaced (same place), not added
const anchored = JSON.parse(JSON.stringify(plan));
anchored.files.old = { kind: "image", file: "refs/images/old.png" };
anchored.clips[1].anchors = { last: "old", keyframes: [{ at: 4.625, file: "old" }] };
assert.deepStrictEqual(R.placements(anchored, [{ name: "clip02_fin.png" }, { name: "clip02_4.625s.png" }, { name: "clip02_2s.png" }]).map((r) => r.replaces), [true, true, false]);
const c = R.place(JSON.parse(JSON.stringify(anchored.clips[1])), [{ kind: "last", label: "n1" }, { kind: "key", at: 4.625, label: "n2" }, { kind: "key", at: 2, label: "n3" }]);
assert.deepStrictEqual(c.anchors, { last: "n1", keyframes: [{ at: 2, file: "n3" }, { at: 4.625, file: "n2" }] });
// H3's limit of 9 pictures: a clip that would pass it takes none of them
const many = JSON.parse(JSON.stringify(plan));
for (let k = 0; k < 8; k++) { many.files[`p${k}`] = { kind: "image", file: `refs/images/p${k}.png` }; many.subjects[`s${k}`] = { kind: "object", pictures: [{ file: `p${k}` }] }; }
many.clips[0].description += " " + [...Array(8).keys()].map((k) => `@s${k}`).join(" ");
const full = R.placements(many, [{ name: "clip01_debut.png" }, { name: "clip01_fin.png" }, { name: "clip02_fin.png" }]);
assert.deepStrictEqual(full.map((r) => !!r.ok), [false, false, true]);
assert.ok(full[0].why.startsWith("retouch.why_refs"));
console.log("retouch: ok");
