"""0.72.1: Per-column contour layout for the Takes dependency graph — E2E + algorithm invariant test:
- Disjoint forks along the master line share row 1 (no right-to-left descending staircase)
- Multiple forks in the same column stack cleanly on rows 1, 2, ...
- Extending an earlier fork so it overlaps a later fork's column shifts it cleanly below with zero overlap
- Algorithm invariants: zero card overlaps and zero edge crossings on 18-clip staircase, 3-sibling, nested, and multi-root graphs
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CHROME, ENCORE, fixture, restart_mock, takes_screen, tmp  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

S = "http://127.0.0.1:8268"
M = "http://127.0.0.1:8771"
OK = []


def check(name, cond, info=""):
    OK.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name, "" if cond else info)


def call(base, path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(
        base + path, data=data, method=method or ("POST" if data is not None else "GET"),
        headers={"Content-Type": "application/json", "X-Encore": "1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}


P = "/api/projects/layout"


def drain():
    for _ in range(120):
        time.sleep(0.25)
        try:
            call(M, "/test/run", {})
        except Exception:
            pass
        if not any(j["status"] in ("queued", "running", "harvest") for j in call(S, P + "/jobs")["jobs"]):
            break
    time.sleep(0.4)


def takes_by_clip():
    out = {}
    for c in call(S, P + "/takes")["clips"]:
        for t in c["takes"]:
            r = t["record"]
            out.setdefault(r["clip"], []).append(r)
    for k in out:
        out[k].sort(key=lambda r: r.get("saved_at", 0))
    return out


restart_mock()
root = tmp("h3s_z11")
shutil.rmtree(root, ignore_errors=True)
os.makedirs(root)
cfg = root + "/config.json"
json.dump(
    {"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"},
    open(cfg, "w", encoding="utf-8"),
)
srv = subprocess.Popen(
    [sys.executable, "-m", "encore", "--port", "8268", "--no-browser", "--config", cfg],
    cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z11_srv.log", "w"),
)
time.sleep(1.5)

try:
    call(S, "/api/projects", {"name": "layout", "mode": "free"})
    # 6-clip continuous plan so all master takes form a single tree
    plan = {
        "version": 8,
        "mode": "free",
        "files": {},
        "subjects": {},
        "clips": [
            {"name": f"clip_{i}", "frames": 107 if i == 1 else 102, "continue": i > 1, "description": f"Shot {i}."}
            for i in range(1, 7)
        ],
    }
    res = call(S, P + "/plan?branch=b1", {"plan": plan}, method="PUT")
    check("6-clip plan saved", not res.get("error"), res)

    # Generate full 6-clip master line
    fill = call(S, P + "/branches/b1/fill", {"dry_run": False, "assemble": False})
    check("master line launched (6 clips)", len(fill.get("launched") or []) == 6, fill)
    drain()
    by_clip = takes_by_clip()
    master = {i: by_clip[i][0]["id"] for i in range(1, 7)}
    check("all 6 master takes ready", len(master) == 6, by_clip)

    # Create disjoint forks along the master line:
    # - clip 6 fork (cols 6 + slot 7)
    # - clip 4 fork (cols 4 + slot 5)
    # - clip 2 fork A (cols 2 + slot 3)
    # - clip 2 fork B (cols 2 + slot 3)
    for clip_idx, pred_id, seed in [
        (6, master[5], 10061),
        (4, master[3], 10041),
        (2, master[1], 10021),
        (2, master[1], 10022),
    ]:
        r = call(S, P + "/generate", {"branch": "b1", "clip": clip_idx, "after": pred_id, "seed": seed})
        assert not r.get("error"), r
    drain()
    by_clip = takes_by_clip()
    fork6 = [r["id"] for r in by_clip[6] if r["id"] != master[6]][0]
    fork4 = [r["id"] for r in by_clip[4] if r["id"] != master[4]][0]
    forks2 = [r["id"] for r in by_clip[2] if r["id"] != master[2]]
    check("4 alternative takes created", len(forks2) == 2 and fork4 and fork6, (forks2, fork4, fork6))

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1800, "height": 1000})
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/")
            await page.evaluate("localStorage.setItem('h3studio.project','layout')")
            await page.reload()
            await page.wait_for_timeout(1200)
            await takes_screen(page)
            await page.wait_for_timeout(1200)

            async def card_ys(ids):
                return await page.evaluate(
                    """(ids) => Object.fromEntries(ids.map((id) => {
                        const el = document.querySelector(`.tk-card[data-take="${id}"]`);
                        return [id, el ? parseFloat(el.style.top) : null];
                    }))""",
                    ids,
                )

            ys = await card_ys(list(master.values()) + [fork6, fork4] + forks2)
            master_ys = {round(ys[master[i]]) for i in range(1, 7)}
            check("master line is a single straight row", len(master_ys) == 1, master_ys)
            row0 = next(iter(master_ys))

            # Key fix: disjoint first forks (clip 2, clip 4, clip 6) all share row 1 (no staircase!)
            check(
                "disjoint forks on clips 2, 4, 6 all share row 1",
                round(ys[forks2[0]]) == round(ys[fork4]) == round(ys[fork6]) and ys[fork6] > row0,
                {"row0": row0, "f2a": ys[forks2[0]], "f4": ys[fork4], "f6": ys[fork6]},
            )
            check(
                "second fork on clip 2 sits below first fork (row 2)",
                ys[forks2[1]] > ys[forks2[0]] + 150,
                {"f2a": ys[forks2[0]], "f2b": ys[forks2[1]]},
            )

            # Verify zero overlapping cards in the entire rendered DOM
            overlaps = await page.evaluate("""() => {
                const cards = [...document.querySelectorAll('#takesView .tk-card')].map((el) => ({
                    cls: el.className,
                    x: parseFloat(el.style.left), y: parseFloat(el.style.top),
                    w: parseFloat(el.style.width), h: parseFloat(el.style.height),
                })).filter((c) => Number.isFinite(c.x) && Number.isFinite(c.y));
                const bad = [];
                for (let i = 0; i < cards.length; i++) {
                    for (let j = i + 1; j < cards.length; j++) {
                        const a = cards[i], b = cards[j];
                        if (a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h) bad.push([a, b]);
                    }
                }
                return bad;
            }""")
            check("zero card overlaps in rendered DOM (disjoint forks)", len(overlaps) == 0, overlaps)

            # Extend clip 2's first fork to clip 3 (adjacent to fork4 in col 4, no slot stealing col 4 -> still row 1!)
            r = call(S, P + "/generate", {"branch": "b1", "clip": 3, "after": forks2[0], "seed": 10031})
            assert not r.get("error"), r
            drain()
            await page.evaluate("H3Takes.rescan()")
            await page.wait_for_timeout(1200)
            by2 = takes_by_clip()
            ext3 = [t["id"] for t in by2[3] if t["id"] != master[3]][0]

            ys_adj = await card_ys([forks2[0], ext3, fork4, fork6])
            check(
                "0.73.3: adjacent alternative takes (col 3 and col 4) share row 1 without an intrusive + slot",
                round(ys_adj[forks2[0]]) == round(ys_adj[ext3]) == round(ys_adj[fork4]) == round(ys_adj[fork6]),
                ys_adj,
            )

            # Now extend ext3 into clip 4 (actually sharing col 4 with fork4 -> shifts clip 2 chain below fork4!)
            r4 = call(S, P + "/generate", {"branch": "b1", "clip": 4, "after": ext3, "seed": 10042})
            assert not r4.get("error"), r4
            drain()
            await page.evaluate("H3Takes.rescan()")
            await page.wait_for_timeout(1200)
            by3 = takes_by_clip()
            ext4 = [t["id"] for t in by3[4] if t["id"] not in (master[4], fork4)][0]

            ys2 = await card_ys([master[1], forks2[0], ext3, ext4, forks2[1], fork4, fork6])
            check(
                "extending clip 2 fork into col 4 keeps fork4 & fork6 on row 1 and shifts clip 2 chain below fork4",
                round(ys2[fork4]) == round(ys2[fork6])
                and round(ys2[forks2[0]]) == round(ys2[ext3]) == round(ys2[ext4])
                and ys2[forks2[0]] > ys2[fork4] + 150
                and ys2[forks2[1]] > ys2[forks2[0]] + 150,
                ys2,
            )

            overlaps2 = await page.evaluate("""() => {
                const cards = [...document.querySelectorAll('#takesView .tk-card')].map((el) => ({
                    x: parseFloat(el.style.left), y: parseFloat(el.style.top),
                    w: parseFloat(el.style.width), h: parseFloat(el.style.height),
                })).filter((c) => Number.isFinite(c.x) && Number.isFinite(c.y));
                const bad = [];
                for (let i = 0; i < cards.length; i++) {
                    for (let j = i + 1; j < cards.length; j++) {
                        const a = cards[i], b = cards[j];
                        if (a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h) bad.push([a, b]);
                    }
                }
                return bad;
            }""")
            check("zero card overlaps after overlapping chain extension", len(overlaps2) == 0, overlaps2)

            # Algorithmic invariant suite on _layoutForest (18-clip screenshot topology, 3-sibling, nested, multi-root)
            inv = await page.evaluate("""() => {
                const CARD_H = 158, VG = 22, TOP = 54, xOf = (c) => c * 240;
                function verify(items) {
                    const children = {};
                    const byKey = {};
                    for (const it of items) byKey[it.key] = it;
                    for (const it of items) if (it.parent) (children[it.parent] = children[it.parent] || []).push(it);
                    for (const list of Object.values(children)) list.sort((a, b) => a.order - b.order);
                    H3Takes._layoutForest(items, children, TOP, CARD_H, VG, xOf);
                    // 1. No vertical overlap in any column
                    const byCol = {};
                    for (const it of items) (byCol[it.index] = byCol[it.index] || []).push(it);
                    for (const [col, list] of Object.entries(byCol)) {
                        list.sort((a, b) => a.y - b.y);
                        for (let i = 1; i < list.length; i++) {
                            if (list[i].y < list[i - 1].y + CARD_H + VG - 0.5) {
                                return { ok: false, why: `overlap in col ${col}` };
                            }
                        }
                    }
                    // 2. No edge crossings between adjacent columns
                    const edges = items.filter((it) => it.parent).map((it) => ({ a: byKey[it.parent], b: it }));
                    for (let i = 0; i < edges.length; i++) {
                        for (let j = i + 1; j < edges.length; j++) {
                            const e1 = edges[i], e2 = edges[j];
                            if (e1.a.index !== e2.a.index || e1.b.index !== e2.b.index) continue;
                            if ((e1.a.y - e2.a.y) * (e1.b.y - e2.b.y) < 0) {
                                return { ok: false, why: `edge crossing between ${e1.a.key}->${e1.b.key} and ${e2.a.key}->${e2.b.key}` };
                            }
                        }
                    }
                    return { ok: true, yOf: Object.fromEntries(items.map((it) => [it.key, it.y])) };
                }

                // Case 1: exact 18-clip screenshot topology
                const items1 = [];
                for (let c = 1; c <= 18; c++) items1.push({ key: `m${c}`, index: c, parent: c > 1 ? `m${c - 1}` : null, order: -1 });
                // forks at 6 (x2 + slots at 7), 8->9 (+slot 10), 11 (+slot 12), 14 (+slot 15), 18 (ghost)
                items1.push({ key: "f6a", index: 6, parent: "m5", order: 1 }, { key: "s6a", index: 7, parent: "f6a", order: 99 });
                items1.push({ key: "f6b", index: 6, parent: "m5", order: 2 }, { key: "s6b", index: 7, parent: "f6b", order: 99 });
                items1.push({ key: "f8", index: 8, parent: "m7", order: 1 }, { key: "f9", index: 9, parent: "f8", order: 1 }, { key: "s9", index: 10, parent: "f9", order: 99 });
                items1.push({ key: "f11", index: 11, parent: "m10", order: 1 }, { key: "s11", index: 12, parent: "f11", order: 99 });
                items1.push({ key: "f14", index: 14, parent: "m13", order: 1 }, { key: "s14", index: 15, parent: "f14", order: 99 });
                items1.push({ key: "f18", index: 18, parent: "m17", order: 1 });
                const r1 = verify(items1);
                const row1 = TOP + CARD_H + VG, row2 = TOP + 2 * (CARD_H + VG);
                const stairOk = r1.ok
                    && ["f6a", "f8", "f9", "f11", "f14", "f18"].every((k) => r1.yOf[k] === row1)
                    && r1.yOf["f6b"] === row2;

                // Case 2: 3 siblings with mixed lengths + nested sub-fork + disconnected second root
                const items2 = [];
                for (let c = 1; c <= 8; c++) items2.push({ key: `m${c}`, index: c, parent: c > 1 ? `m${c - 1}` : null, order: -1 });
                // fork at col 7 (row 1) + 2nd fork at col 7 (row 2)
                items2.push({ key: "f7a", index: 7, parent: "m6", order: 1 }, { key: "f7b", index: 7, parent: "m6", order: 2 });
                // sibling 1 of m2: short (cols 2..4)
                items2.push({ key: "a2", index: 2, parent: "m1", order: 1 }, { key: "a3", index: 3, parent: "a2", order: 1 }, { key: "a4", index: 4, parent: "a3", order: 1 });
                // sibling 2 of m2: long (cols 2..7), colliding with f7b at col 7
                for (let c = 2; c <= 7; c++) items2.push({ key: `b${c}`, index: c, parent: c === 2 ? "m1" : `b${c - 1}`, order: 2 });
                // nested sub-fork on b3 reaching col 6
                items2.push({ key: "bn4", index: 4, parent: "b3", order: 2 }, { key: "bn5", index: 5, parent: "bn4", order: 1 }, { key: "bn6", index: 6, parent: "bn5", order: 1 });
                // disconnected second root at col 4..6
                items2.push({ key: "r4", index: 4, parent: null, order: 10 }, { key: "r5", index: 5, parent: "r4", order: 1 }, { key: "r6", index: 6, parent: "r5", order: 1 });
                const r2 = verify(items2);
                const mixOk = r2.ok && r2.yOf["a2"] === row1 && r2.yOf["b2"] === TOP + 3 * (CARD_H + VG);

                return { r1, stairOk, r2, mixOk };
            }""")
            check("18-clip staircase topology packs all first forks on row 1 with 0 crossings", inv["stairOk"], inv["r1"])
            check("3-sibling + nested sub-fork + multi-root passes all overlap/crossing invariants", inv["mixOk"], inv["r2"])
            check("no page errors", len(errs) == 0, errs)
            await b.close()

    asyncio.run(main())
finally:
    srv.terminate()
    try:
        srv.wait(timeout=5)
    except Exception:
        srv.kill()

print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
