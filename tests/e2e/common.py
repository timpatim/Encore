"""Shared settings of the end-to-end tests (Encore's server + the fake ComfyUI + a headless Chrome)."""
import os
import socket
import subprocess
import sys
import tempfile
import time

E2E = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.dirname(E2E)
ENCORE = os.path.dirname(TESTS)                      # the Encore folder (python -m encore runs from here)
FIX = os.path.join(TESTS, "fixtures")
MOCK = os.path.join(TESTS, "mock")
TMP = tempfile.gettempdir()
_MOCK_PID = os.path.join(TMP, "encore_mock_studio.pid")


def tmp(*parts):
    return os.path.join(TMP, *parts)


def _default_chrome():
    env = os.environ.get("CHROME")
    if env:
        return env
    if os.name == "nt":
        for candidate in (
            os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LocalAppData", ""), "Google", "Chrome", "Application", "chrome.exe"),
        ):
            if candidate and os.path.isfile(candidate):
                return candidate
    return None


CHROME = _default_chrome()             # None on Linux: the Chromium installed by « playwright install »
MOCK_PORT = 8771


def fixture(name):
    return os.path.join(FIX, name)


def _port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def stop_mock():
    """Stops any running fake ComfyUI (portable Linux/Windows)."""
    if os.name != "nt":
        subprocess.run(["pkill", "-f", "mock_studio.py"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        if os.path.isfile(_MOCK_PID):
            try:
                pid = int(open(_MOCK_PID, encoding="utf-8").read().strip())
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, ValueError):
                pass
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"CommandLine LIKE '%mock_studio.py%'\" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    try:
        os.remove(_MOCK_PID)
    except OSError:
        pass


def restart_mock():
    """A fresh fake ComfyUI (empty queue, history and folders) on MOCK_PORT."""
    stop_mock()
    for _ in range(50):
        if not _port_open(MOCK_PORT):
            break
        time.sleep(0.1)
    env = dict(os.environ, MOCK_PORT=str(MOCK_PORT))
    out_dir = os.path.join(E2E, "out")
    os.makedirs(out_dir, exist_ok=True)
    log = open(os.path.join(out_dir, "mock.log"), "a")
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen([sys.executable, os.path.join(MOCK, "mock_studio.py")], cwd=MOCK, env=env, stdout=log, stderr=log, **kw)
    with open(_MOCK_PID, "w", encoding="utf-8") as fh:
        fh.write(str(proc.pid))
    for _ in range(100):
        if _port_open(MOCK_PORT):
            return
        time.sleep(0.1)
    raise RuntimeError("the fake ComfyUI did not start: see tests/e2e/out/mock.log")


# ---- chantier A (0.42): the Takes screen is the main screen; the plan editor is the plan screen
async def plan_screen(page, master=False, wait=900):
    """Opens the plan screen: the plan of the selection (or the master plan of the selected branch)."""
    if await page.is_visible("#studioBackBtn"):
        return
    await page.wait_for_selector(".tk-twigplan, .tk-master", timeout=15000)
    await page.click(".tk-master" if master else ".tk-twigplan")
    await page.wait_for_timeout(wait)


async def takes_screen(page, wait=900):
    """Back to the Takes screen (the plan screen saves what changed)."""
    if await page.is_visible("#studioBackBtn"):
        await page.click("#studioBackBtn")
        await page.wait_for_timeout(wait)


async def launch_go(page, wait=900):
    """The launch panel opened by a click on a take, a « + » box or « nouvelle prise »: generate."""
    await page.wait_for_selector("#launchPanel .launch-foot button.primary:not([disabled])", timeout=15000)
    await page.wait_for_timeout(400)
    await page.click("#launchPanel .launch-foot button.primary")
    await page.wait_for_timeout(wait)
