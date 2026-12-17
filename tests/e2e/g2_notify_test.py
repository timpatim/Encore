"""0.51: notifications on the phone through ntfy (a fake ntfy server here): one per generation over, per assembly
over and per error (not for the generations cancelled with it), each with the state of the queue; « Send a test »;
nothing sent when they are off; the settings on the home screen; and the branch card that stays at the top."""
import asyncio, json, os, shutil, subprocess, sys, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); from common import tmp, ENCORE, CHROME, fixture, takes_screen, restart_mock  # noqa: E402
from playwright.async_api import async_playwright
S = "http://127.0.0.1:8255"; M = "http://127.0.0.1:8771"; P = "/api/projects/rue"; N = 8256
OK = []
def check(name, cond, info=""):
    OK.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name, "" if cond else info)
def call(base, path, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-Encore": "1"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code, **json.loads(e.read() or b"{}")}
SENT = []
CMDS = []                     # (0.52) what was published on the commands topic, streamed to Encore
LISTENERS = []
COND = threading.Condition()
class Ntfy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.strip("/"):                       # a plain message on a topic: a command
            with COND:
                CMDS.append({"id": f"m{len(CMDS)}", "event": "message", "topic": self.path.strip("/"), "message": raw.decode()}); COND.notify_all()
        else:
            SENT.append(dict(json.loads(raw or b"{}"), auth=self.headers.get("Authorization")))
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
    def do_GET(self):                                  # the stream of a topic (« …/json »)
        topic = self.path.split("/")[1]
        LISTENERS.append((topic, self.headers.get("Authorization")))
        self.send_response(200); self.send_header("Content-Type", "application/x-ndjson"); self.end_headers()
        self.wfile.write(json.dumps({"id": "o", "event": "open", "topic": topic}).encode() + b"\n"); self.wfile.flush()
        k = len(CMDS)
        try:
            while True:
                with COND:
                    COND.wait(1.0)
                    new = CMDS[k:]; k = len(CMDS)
                for m in new:
                    if m["topic"] == topic:
                        self.wfile.write(json.dumps(m).encode() + b"\n"); self.wfile.flush()
                self.wfile.write(json.dumps({"id": "k", "event": "keepalive"}).encode() + b"\n"); self.wfile.flush()
        except OSError:
            return
    def log_message(self, *a): pass
ntfy = ThreadingHTTPServer(("127.0.0.1", N), Ntfy); threading.Thread(target=ntfy.serve_forever, daemon=True).start()
def drain():
    for _ in range(150):
        time.sleep(0.3)
        try: call(M, "/test/run", {})
        except Exception: pass
        if not any(j["status"] in ("queued", "running", "harvest") for j in call(S, P + "/jobs")["jobs"]): break
    time.sleep(2.5)
def wait_sent(n, timeout=10):
    end = time.time() + timeout
    while time.time() < end and len(SENT) < n: time.sleep(0.2)
restart_mock()
root = tmp("h3s_g2"); shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
cfg = root + "/config.json"; json.dump({"projects_root": root + "/projets", "comfy_url": M, "configured": True, "setup_done": True, "language": "en"}, open(cfg, "w"))
srv = subprocess.Popen([sys.executable, "-m", "encore", "--port", "8255", "--no-browser", "--config", cfg], cwd=ENCORE, stdout=subprocess.DEVNULL,
                       stderr=open(os.path.join(ENCORE, "tests", "e2e", "out", "g2_srv.log"), "w"))
time.sleep(1.5)
try:
    call(S, "/api/projects", {"name": "rue", "mode": "free"})
    call(S, P + "/import-plan?filename=rue.json", raw=open(fixture("rue_test_v1.plan.json"), "rb").read(), method="POST")
    for f in (fixture("fillette.png"), fixture("rue.png")):
        call(S, f"{P}/resources?kind=images&filename={os.path.basename(f)}", raw=open(f, "rb").read(), method="POST")
    # ---------------- off: nothing is sent
    call(S, P + "/generate", {"clip": 1, "branch": "b1"}); drain()
    check("notifications off: nothing sent", SENT == [], SENT)
    # ---------------- settings
    bad = call(S, "/api/config", {"ntfy_topic": "a b"})
    check("a topic with a space is refused", bad.get("HTTP") == 400, bad)
    call(S, "/api/config", {"ntfy_enabled": True, "ntfy_server": f"http://127.0.0.1:{N}", "ntfy_topic": "encore-test", "ntfy_token": "tk"})
    res = call(S, "/api/notify/test", {})
    check("« Send a test »: sent, with the state of the queue", res.get("ok") and SENT and SENT[-1]["topic"] == "encore-test"
          and "Queue: empty" in SENT[-1]["message"] and SENT[-1]["auth"] == "Bearer tk", (res, SENT[-1:]))
    SENT.clear()
    # ---------------- 0.52: a start when nothing ran, an end grouped with the start of the next one, « 📊 State »
    t1 = call(S, P + "/takes")["clips"][0]["takes"][-1]["id"]
    call(S, P + "/generate", {"clip": 2, "after": t1, "branch": "b1"})
    call(S, P + "/generate", {"clip": 2, "after": t1, "branch": "b1"})
    time.sleep(2); call(M, "/test/start", {}); wait_sent(1)
    check("the first generation that starts is told, with the button « 📊 State »", len(SENT) == 1 and SENT[0]["title"] == "▶ Clip 2 started"
          and "rue · Branch 1" in SENT[0]["message"] and "Queue: 1 waiting, 1 running" in SENT[0]["message"], SENT)
    act = (SENT[0].get("actions") or [{}])[0] if SENT else {}
    check("…the button sends « etat » to the commands topic, with the token", act.get("action") == "http" and act.get("url", "").endswith("/encore-test-cmd")
          and act.get("body") == "etat" and act.get("method") == "POST" and (act.get("headers") or {}).get("Authorization") == "Bearer tk", act)
    check("Encore listens to the commands topic, with the token", ("encore-test-cmd", "Bearer tk") in LISTENERS, LISTENERS)
    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{N}/encore-test-cmd", data=b"etat", method="POST"), timeout=5).read()
    wait_sent(2)
    st = SENT[1] if len(SENT) > 1 else {}
    check("« etat »: Encore publishes the state (generation running with its step and %, the queue)", st.get("title") == "Encore: state"
          and "▶ rue · Branch 1 · clip 2" in st.get("message", "") and "%" in st.get("message", "") and "Waiting: 1" in st.get("message", ""), st)
    call(M, "/test/run", {}); time.sleep(2.5); call(M, "/test/start", {}); wait_sent(3)
    g = SENT[2] if len(SENT) > 2 else {}
    check("an end and the start of the next one: one notification", len(SENT) == 3 and g.get("title") == "✓ Clip 2 done · ▶ Clip 2 started"
          and "Take " in g.get("message", "") and "Queue: empty" not in g.get("message", "") and g.get("actions"), SENT[2:])
    drain(); wait_sent(4)
    check("the last end is told alone, the queue empty", len(SENT) == 4 and SENT[3]["title"] == "✓ Clip 2 done" and "Queue: empty" in SENT[3]["message"]
          and not SENT[3].get("actions"), SENT[3:])
    # ---------------- an error: one notification, not for the generation waiting for it
    SENT.clear()
    takes2 = call(S, P + "/takes")["clips"][1]["takes"]
    j3 = call(S, P + "/generate", {"clip": 3, "after": takes2[-1]["id"], "branch": "b1"})
    call(S, P + "/generate", {"clip": 4, "after": j3["take_id"], "branch": "b1"})
    time.sleep(2); call(M, "/test/fail", {}); time.sleep(3); wait_sent(1)
    check("one notification for the error, high priority", len(SENT) == 1 and SENT[0]["title"].startswith("Error: clip 3") and SENT[0]["priority"] == 5
          and "panne simulée" in SENT[0]["message"], SENT)
    check("…which says the generation waiting for it is cancelled", SENT and "1 generation(s) waiting for it are cancelled" in SENT[0]["message"], SENT[:1])
    # ---------------- an assembly over
    SENT.clear()
    call(S, P + "/assemble", {"clip": 2, "take": takes2[-1]["id"]}); drain(); wait_sent(1)
    check("one notification for the assembly over", len(SENT) == 1 and SENT[0]["title"] == "Assembly done" and "2 clips" in SENT[0]["message"], SENT)
    # ---------------- unreachable server: the generation goes on, the settings say why
    SENT.clear()
    call(S, "/api/config", {"ntfy_server": "http://127.0.0.1:9"})
    call(S, P + "/generate", {"clip": 1, "branch": "b1"}); drain(); time.sleep(3)
    jobs = call(S, P + "/jobs")["jobs"]
    last = call(S, "/api/config").get("ntfy_last") or {}
    check("ntfy unreachable: the generation is done all the same, the error is kept", jobs[-1]["status"] == "done" and last.get("ok") is False and last.get("error"),
          (jobs[-1]["status"], last))
    call(S, "/api/config", {"ntfy_server": f"http://127.0.0.1:{N}"})

    async def main():
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            page = await b.new_page(viewport={"width": 1400, "height": 700}); errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            await page.goto(S + "/"); await page.wait_for_timeout(1500)
            if not await page.locator(".ntfy-box").count():
                await page.click("text=☰ Projects"); await page.wait_for_timeout(900)
            box = page.locator(".ntfy-box")
            check("the home screen has the notification settings, filled", await box.count() == 1
                  and await page.input_value(".ntfy-topic") == "encore-test" and await page.is_checked(".ntfy-on"))
            SENT.clear()
            await page.click(".ntfy-test"); await page.wait_for_timeout(1500)
            check("« Send a test » from the screen", len(SENT) == 1 and "sent" in (await page.inner_text(".ntfy-state")).lower(), (SENT, await page.inner_text(".ntfy-state")))
            await page.click(".ntfy-topic + button"); await page.wait_for_timeout(200)
            check("🎲 draws a topic hard to guess", (await page.input_value(".ntfy-topic")).startswith("encore-") and await page.input_value(".ntfy-topic") != "encore-test")
            # 0.67.4: unchecking ntfy saves immediately without clicking Save
            await page.uncheck(".ntfy-on"); await page.wait_for_timeout(300)
            check("unchecking ntfy persists immediately to /api/config", call(S, "/api/config").get("ntfy_enabled") is False)
            await page.reload(); await page.wait_for_timeout(900)
            if not await page.locator(".ntfy-box").count():
                await page.click("text=☰ Projects"); await page.wait_for_timeout(700)
            check("after reopening Projects screen, ntfy stays unchecked", not await page.is_checked(".ntfy-on"))
            # ---------------- the branch card stays at the top while its band is in view
            await page.evaluate("localStorage.setItem('h3studio.project','rue')"); await page.reload(); await page.wait_for_timeout(1500)
            await takes_screen(page); await page.wait_for_timeout(1500)
            # 0.52.1: while it stays at the top it lives in the pinned layer (kept in place by the browser): it does not move
            info = await page.evaluate("""() => new Promise((ok) => {
                const vp = document.querySelector('.tk-viewport');
                const head = () => document.querySelector(".tk-band-head[data-branch='b1']");
                const room = Number(head().dataset.h) - head().offsetHeight;
                const at = (y, then) => { vp.scrollTop = y; vp.dispatchEvent(new Event('scroll')); setTimeout(then, 250); };
                at(60, () => { const a = head().getBoundingClientRect().top, inPin = !!head().closest('.tk-pincanvas');
                    at(110, () => { const b = head().getBoundingClientRect().top, inPin2 = !!head().closest('.tk-pincanvas');
                        at(0, () => ok({ room, a, b, inPin, inPin2, c: head().getBoundingClientRect().top })); }); });
            })""")
            check("scrolled down: the branch card stays still at the top (pinned layer), no jump back at the top", info["room"] < 60 or
                  (info["inPin"] and info["inPin2"] and abs(info["a"] - info["b"]) < 1 and abs(info["c"] - info["a"]) < 1), info)
            check("no page error", not errs, errs)
            await b.close()
    asyncio.run(main())
finally:
    srv.terminate(); ntfy.shutdown()
print(f"\n{sum(OK)}/{len(OK)} passed")
sys.exit(0 if all(OK) else 1)
