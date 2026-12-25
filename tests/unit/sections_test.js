// The plan screen's helpers (plan v7): the subjects a clip names, the files it uses (in the server's order), the
// label of a project file, renaming a subject, the settings of a subject in a clip, the checks of the page.
global.H3 = require("../../ui/plan_core.js");
const X = require("../../ui/plan_sections.js");
const assert = require("assert");
const fresh = () => JSON.parse(JSON.stringify(require("../fixtures/rue_test_v1.plan.json")));

// subjects named by a clip: texts in order, then the speakers of its dialogue
let p = fresh();
assert.deepStrictEqual(H3.clipSubjects(p, p.clips[0], 1), ["fillette", "homme", "rue"]);
assert.deepStrictEqual(H3.mentions("@a, @b-c. mail@x @é_1 @d-"), ["a", "b-c", "é_1", "d"]);
// a prompt written by hand: its own subjects only
assert.deepStrictEqual(H3.clipSubjects(p, { ...p.clips[0], prompt_override: "x @rue", dialogue: [] }, 1), ["rue"]);

// files of a clip, as the server numbers them: pictures of the subjects, then the anchors
p.files.start = { kind: "image", file: "refs/images/start.png" };
p.clips[0].anchors = { first: "start", keyframes: [{ at: 2, file: "rue" }] };
assert.deepStrictEqual(H3.clipFiles(p, p.clips[0], 1).pictures, ["fillette", "rue", "start"]);

// a clip's own definitions win
p.clips[1].defs = { subjects: { fillette: { kind: "person", pictures: [{ file: "start" }] } } };
assert.deepStrictEqual(H3.clipFiles(p, p.clips[1], 2).pictures.slice(0, 1), ["start"]);

// labels of project files: made once, unique, ASCII
p = fresh();
assert.strictEqual(X.fileLabel(p, "refs/images/rue.png", "image"), "rue");
assert.strictEqual(X.fileLabel(p, "refs/images/Été 2.png", "image"), "Ete_2");
assert.strictEqual(X.fileLabel(p, "refs/images/Été 2.png", "image"), "Ete_2");
assert.strictEqual(X.fileLabel(p, "refs/voices/rue.wav", "voice"), "rue_voice");
X.pruneFiles(p);
assert.deepStrictEqual(Object.keys(p.files).sort(), ["fillette", "rue"]);

// renaming a subject: everywhere from clip `from` on, speakers and settings included
p = fresh();
p.clips[2].subjects = [{ name: "fillette", keep: "partial" }];
X.renameSubject(p, "fillette", "léa", 1);
assert.ok(p.clips[0].description.includes("@fillette") && p.clips[1].description.includes("@léa"));
assert.strictEqual(p.clips[1].dialogue.find((d) => d.text.startsWith("Mais")).speaker, "léa");
assert.strictEqual(p.clips[2].subjects[0].name, "léa");
assert.ok("léa" in p.subjects && !("fillette" in p.subjects));

// settings of a subject in a clip: only what differs from the defaults is kept
const c = { };
X.setUse(c, "rue", "keep", "loose", "identical");
assert.deepStrictEqual(c.subjects, [{ name: "rue", keep: "loose" }]);
X.setUse(c, "rue", "keep", "identical", "identical");
assert.strictEqual(c.subjects, undefined);

// the checks of the page
p = fresh();
assert.deepStrictEqual(H3.validate(p), []);
p.clips[1].summary += " @chien";
p.clips[1].anchors = { first: "rue" };
p.clips[2].subjects = [{ name: "rue", keep: "bad" }];
const texts = H3.validate(p).map((m) => `${m.clip} ${m.text}`);
assert.deepStrictEqual(texts, ["2 check.unknown_subject", "2 check.anchor_first_on_continue", "3 check.subject_keep"]);

// 0.66: structured shots & unified dialogues round-trip on real fixtures
p = fresh();
const parsed0 = X.parseDescription(p.clips[0].description, { free: true, dialogue: p.clips[0].dialogue, defaultLang: "French" });
assert.ok(parsed0.style.startsWith("The target video is a cinematic"));
assert.strictEqual(parsed0.shots.length, 1);
assert.strictEqual(parsed0.orphans.length, 0);
const lineBlocks0 = parsed0.shots[0].blocks.filter((b) => b.type === "line");
assert.strictEqual(lineBlocks0.length, 2);
assert.strictEqual(lineBlocks0[0].speaker, "fillette");
assert.strictEqual(lineBlocks0[0].tone, "excited and breathless");
assert.strictEqual(lineBlocks0[0].language, "French");
assert.strictEqual(lineBlocks0[0].text, "Papa ! Papa ! Regarde, j'ai eu une étoile à la dictée !");
assert.strictEqual(lineBlocks0[1].speaker, "homme");
assert.strictEqual(lineBlocks0[1].tone, "off-screen, amused and warm");
// Re-serialize produces exact valid H3 format
const reser0 = X.serializeDescription(parsed0.style, parsed0.shots);
assert.strictEqual(reser0, p.clips[0].description);

// Multi-shot parsing, timestamps, verbs, dialogue syncing, per-shot speech stats, and fitShotTimestamps
const multiDesc = "Warm 3D style.\n[Shot 1] Wide shot. @robot (S) whispers softly: <d>[English] Hello there!</d>\n[Shot 2] At 00:03.500, Close-up. @robot (S), delighted, says: <d>[English] One two three four five six seven eight nine ten!</d>";
const mp = X.parseDescription(multiDesc, { free: true, dialogue: [], defaultLang: "English" });
assert.strictEqual(mp.style, "Warm 3D style.");
assert.strictEqual(mp.shots.length, 2);
assert.strictEqual(mp.shots[1].at, 3.5);
assert.strictEqual(mp.shots[0].blocks[1].tone, "whispers softly");
assert.strictEqual(mp.shots[1].blocks[1].tone, "delighted");
assert.strictEqual(X.serializeDescription(mp.style, mp.shots), multiDesc);

const dummyClip = { dialogue: [] };
X.syncDialogueFromShots(dummyClip, mp.shots);
assert.strictEqual(dummyClip.dialogue.length, 2);
assert.deepStrictEqual(dummyClip.dialogue[0], { speaker: "robot", text: "Hello there!", language: "English" });

const stats = X.shotSpeechStats(mp.shots, 6.0);
assert.strictEqual(stats.totalWords, 12);
assert.strictEqual(stats.perShot[0].duration, 3.5);
assert.strictEqual(stats.perShot[0].status, "ok");
assert.strictEqual(stats.perShot[1].duration, 2.5);
assert.strictEqual(stats.perShot[1].words, 10);
assert.strictEqual(stats.perShot[1].status, "bad"); // 4.0 words/s > 3.0

// Overflowing timestamps fit cleanly inside a shorter clip
const overflow = [{ at: 0, blocks: [] }, { at: 4.0, blocks: [] }, { at: 8.0, blocks: [] }];
X.fitShotTimestamps(overflow, 5.0);
assert.ok(overflow[1].at > 0 && overflow[2].at > overflow[1].at && overflow[2].at < 5.0, JSON.stringify(overflow));

// Shot timestamp validation warning in plan_core.js
p = fresh();
p.clips[0].description += "\n[Shot 2] At 00:12.000, too late";
assert.ok(H3.validate(p).some((m) => m.level === "warning" && m.clip === 1 && m.text === "check.shot_time_outside"));

// 0.66.1: inline prose speech intro with a place subject (@side_garm) must NOT steal speaker from @phileas
const subs66 = {
    phileas: { kind: "person" },
    side_garm: { kind: "place" },
    garm: { kind: "person" },
};
const inlineDesc =
    "[Shot 1] Tight medium close-up on @phileas at @side_garm, tapping his goblet gently and announcing warmly: " +
    "<d>[French] Mes amis pour ce Noël j'ai composé un opéra</d>\n" +
    "[Shot 2] At 00:03.200, hard cut to @garm. @garm lowers his mug, sighs quietly, and mutters: " +
    "<d>[French] Oh non pas encore...</d>";
const inlineDlg = [
    { speaker: "phileas", text: "Mes amis pour ce Noël j'ai composé un opéra", language: "French" },
    { speaker: "garm", text: "Oh non pas encore...", language: "French" },
];
const p66 = X.parseDescription(inlineDesc, { free: true, dialogue: inlineDlg, defaultLang: "French", subjects: subs66 });
assert.strictEqual(p66.shots[0].blocks[0].text, "Tight medium close-up on @phileas at @side_garm, tapping his goblet gently and announcing warmly:");
assert.strictEqual(p66.shots[0].blocks[1].speaker, "phileas");
assert.strictEqual(p66.shots[0].blocks[1].tone, "");
assert.strictEqual(p66.shots[1].blocks[1].speaker, "garm");
assert.strictEqual(X.serializeDescription(p66.style, p66.shots), inlineDesc);
// Also works even without dialogue array (uses subject kind=person)
const p66NoDlg = X.parseDescription(inlineDesc, { free: true, dialogue: [], defaultLang: "French", subjects: subs66 });
assert.strictEqual(p66NoDlg.shots[0].blocks[1].speaker, "phileas");
assert.strictEqual(p66NoDlg.shots[1].blocks[1].speaker, "garm");

// 0.72: "scene" subject kind (default keep = partial) & subjectless dialogue lines
assert.ok(H3.SUBJECT_KINDS.includes("scene"));
assert.strictEqual(H3.defaultKeepFor("scene"), "partial");
assert.strictEqual(H3.defaultKeepFor("person"), "identical");
const p72 = fresh();
p72.subjects.salon = { kind: "scene", description: "warm living room with the group", pictures: [{ file: "rue" }] };
p72.clips[0].description = "Look inspired by @salon.\n[Shot 1] @fillette walks across the room. voice-over, warmly: <d>[French] Il était une fois</d>";
p72.clips[0].dialogue = [{ speaker: "", text: "Il était une fois", language: "French" }];
assert.deepStrictEqual(H3.validate(p72).filter((m) => m.level === "error"), []);
assert.deepStrictEqual([...H3.speakersOf(p72.clips[0], H3.clipSubjects(p72, p72.clips[0], 1))], []);
const parsed72 = X.parseDescription(p72.clips[0].description, { free: true, dialogue: p72.clips[0].dialogue, defaultLang: "French", subjects: p72.subjects });
assert.strictEqual(parsed72.shots[0].blocks[0].text, "@fillette walks across the room.");
assert.strictEqual(parsed72.shots[0].blocks[1].speaker, "");
assert.strictEqual(parsed72.shots[0].blocks[1].tone, "voice-over, warmly");
assert.strictEqual(parsed72.shots[0].blocks[1].text, "Il était une fois");
assert.strictEqual(X.serializeDescription(parsed72.style, parsed72.shots), p72.clips[0].description);

console.log("plan screen helpers OK");
