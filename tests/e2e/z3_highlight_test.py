"""0.63.1: the plan's text coloured, and the clips a subject is used in.
The clip's fields (and H3's prompt) stay textareas; a layer behind each draws the same text coloured: @subjects by kind
(an unknown one marked), the speaker mark (S), the lines <d>…</d>, [Shot N], the times, the words of the trade; H3's
<Picture N> and section names. The layer lies exactly under the text (same font, wrapping, padding). Each subject of
the list says its clips (« 2, 5, 7–9 »), a click goes to the clip, hovering lights them in the list; the same in its
window. The plan window of a take colours its texts too."""
import asyncio, json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, plan_screen  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8280"; M = "http://127.0.0.1:8771"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"); os.makedirs(OUT, exist_ok=True)
OK = []
def check(name, cond, info=""):
    OK.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
def call(base, path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-Encore": "1"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r: return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code}

root = tmp("h3s_z3"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8280", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL, stderr=open("z3_srv.log", "w"))
time.sleep(1.5)
P = "/api/projects/rue"
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    plan = json.load(open(fixture("rue_test_v1.plan.json"), encoding="utf-8"))
    plan["clips"][0]["description"] = ("[Shot 1] Close-up of @fillette (S) who says <d>[French] Bonjour !</d> At 00:03.600 the camera slowly glides "
                                       "toward @inconnu in @rue. The shot ends with @fillette smiling.")
    call(S, P + "/import-plan?filename=rue.json&branch=b1", raw=json.dumps(plan).encode(), method="POST")
    # what H3 gets for each clip (its @mentions, its dialogue's speakers, its subject settings), as the page computes it
    js = ("const H3=require(process.argv[1]);const p=JSON.parse(require('fs').readFileSync(0,'utf8'));const o={};"
          "p.clips.forEach((c,i)=>{for(const n of H3.clipSubjects(p,c,i+1))(o[n]=o[n]||[]).push(i+1)});process.stdout.write(JSON.stringify(o))")
    want = json.loads(subprocess.run(["node", "-e", js, os.path.join(ENCORE, "ui", "plan_core.js")], input=json.dumps(plan), capture_output=True,
                                     text=True, check=True).stdout)

    async def ui():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1500, "height": 950})
            await page.goto(S + "/"); await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(2000)
            await plan_screen(page, master=True); await page.wait_for_timeout(800)
            await page.click("#list .clipitem[data-clip='1']"); await page.wait_for_timeout(900)
            sel = "[data-field='description'] .hl-back"
            spans = await page.evaluate(f"""(() => {{ const b = document.querySelector("{sel}"); if (!b) return null;
                return [...b.querySelectorAll('span')].map(s => [s.className, s.textContent]); }})()""")
            cls = {c for c, _t in spans or []}
            check("the description coloured: the subject by its kind, the unknown one marked, (S), the line, its language, [Shot 1], the time, the words",
                  spans and ["hl-at hl-k-person", "@fillette"] in spans and ["hl-at hl-unknown", "@inconnu"] in spans and ["hl-at hl-k-place", "@rue"] in spans
                  and {"hl-speaker", "hl-d", "hl-lang", "hl-shot", "hl-time", "hl-word"} <= cls
                  and ["hl-word", "Close-up"] in spans and ["hl-word", "slowly glides"] in spans and ["hl-word", "The shot ends with"] in spans, spans)
            geo = await page.evaluate(f"""(() => {{ const ta = document.querySelector("[data-field='description'] textarea"), b = document.querySelector("{sel}");
                const a = ta.getBoundingClientRect(), c = b.getBoundingClientRect(), s = getComputedStyle(ta), t = getComputedStyle(b);
                return [Math.round(a.left - c.left), Math.round(a.top - c.top), Math.round(a.width - c.width), Math.round(a.height - c.height),
                        s.color, s.fontFamily === t.fontFamily, s.fontSize === t.fontSize, s.paddingLeft === t.paddingLeft, s.lineHeight === t.lineHeight]; }})()""")
            check("…the layer lies under the textarea (same box, font, padding, line height); the textarea's text transparent",
                  geo[:4] == [0, 0, 0, 0] and geo[4] in ("rgba(0, 0, 0, 0)", "transparent") and all(geo[5:]), geo)
            # the text drawn on the layer wraps like the textarea's: the caret at the end of the text and the last character drawn meet
            await page.click("[data-field='description'] textarea"); await page.keyboard.press("Control+End")
            await page.keyboard.type(" Then @rue")
            await page.wait_for_timeout(300)
            last = await page.evaluate(f"""(() => {{ const b = document.querySelector("{sel}"); const s = [...b.querySelectorAll('.hl-at')].pop(); return [s.className, s.textContent]; }})()""")
            check("…typing colours as it goes (a mention typed)", last == ["hl-at hl-k-place", "@rue"], last)
            await page.screenshot(path=os.path.join(OUT, "z3_highlight.png"), clip={"x": 300, "y": 80, "width": 900, "height": 600})
            # H3's prompt
            await page.click(".sx-tab-h3"); await page.wait_for_timeout(1500)
            h3 = await page.evaluate("(() => { const b = document.querySelector('.hl-h3 .hl-back'); return b ? [...b.querySelectorAll('.hl-ref, .hl-section')].map(s => s.textContent) : null; })()")
            check("H3's prompt coloured: <Picture N>, its section names", h3 and any(x.startswith("<Picture") for x in h3) and "summary:" in h3, h3)
            over = await page.evaluate("(() => { const c = (window.H3Editor && H3Editor.state && H3Editor.state.plan) ? H3Editor.state.plan.clips[0] : null; return c ? c.prompt_override || null : 'n/a'; })()")
            check("…colouring it does not write a prompt by hand", over in (None, "n/a"), over)
            await page.click(".sx-tabs button:first-child"); await page.wait_for_timeout(600)
            # the clips of each subject
            lines = await page.evaluate("Object.fromEntries([...document.querySelectorAll('.sx-lib-subject')].map(d => [d.dataset.subject, (d.querySelector('.sx-uses-clips') || {}).textContent || '']))")
            def runs(lst):
                out, i = [], 0
                while i < len(lst):
                    j = i
                    while j + 1 < len(lst) and lst[j + 1] == lst[j] + 1: j += 1
                    out.append(str(lst[i]) if i == j else f"{lst[i]}, {lst[j]}" if j == i + 1 else f"{lst[i]}–{lst[j]}"); i = j + 1
                return ", ".join(out)
            check("each subject says its clips («2, 5, 7–9»)", all(runs(want[n]) in lines.get(n, "") for n in plan["subjects"]), (lines, want))
            target = want["rue"][-1]
            await page.hover(".sx-lib-subject[data-subject='rue'] .sx-uses-clips"); await page.wait_for_timeout(200)
            lit = await page.evaluate("[...document.querySelectorAll('#list .clipitem.hl-uses')].map(e => Number(e.dataset.clip))")
            check("…hovering it lights its clips in the list", lit == want["rue"], (lit, want["rue"]))
            await page.click(f".sx-lib-subject[data-subject='rue'] .sx-uses-clip:text-is('{target}')"); await page.wait_for_timeout(700)
            on = await page.evaluate("Number((document.querySelector('#list .clipitem.sel') || {dataset: {}}).dataset.clip)")
            check("…a click goes to the clip", on == target, on)
            await page.click(".sx-lib-subject[data-subject='fillette'] .sx-edit"); await page.wait_for_timeout(500)
            win = await page.evaluate("(document.querySelector('.sx-subject-form .sx-uses-clips') || {}).textContent || ''")
            check("…the same in the subject's window", runs(want["fillette"]) in win, win)
            await b.close()
    asyncio.run(ui())
finally:
    srv.terminate()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
