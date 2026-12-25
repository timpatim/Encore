"""Encore - local web server (standard library only).

Serves the interface (web/index.html) and a small JSON API on 127.0.0.1. ComfyUI is reached
through its HTTP API at the address of the configuration.
"""
from __future__ import annotations

from . import i18n, log
from .i18n import t as _t
import argparse
import json
import mimetypes
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import mdpage, engine as engine_mod, comfy_setup, downloads, exports, merge
from . import folders, latents, mobile, notify, plan_core, plans, previews, projects, resources, takeplan, takes, trash
from .projects import StudioError

STUDIO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = STUDIO_ROOT / "web"
CONFIG_PATH = STUDIO_ROOT / "config.json"
MAX_UPLOAD = 2 * 1024 ** 3
MAX_RESOURCE = 256 * 1024 ** 3      # imported files are written as they arrive, never held in memory
_LOCK = threading.RLock()


class ComfyWatch:
    """Checks every few seconds whether ComfyUI answers. `epoch` grows at each reconnection, so the page knows when to
    read again the lists of nodes and models (ComfyUI may have been restarted with new custom nodes)."""
    PERIOD = 3.0

    def __init__(self, studio):
        self.studio = studio
        self.state = {"ok": None, "since": time.time(), "version": None, "url": None, "error": None, "epoch": 0, "checked": 0}
        self.wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True, name="encore-comfywatch").start()

    def _probe(self):
        url = self.studio.config["comfy_url"]
        try:
            with urllib.request.urlopen(url + "/system_stats", timeout=2.5) as response:
                stats = json.loads(response.read().decode("utf-8"))
            version = ((stats.get("system") or {}).get("comfyui_version")) or None
            return True, version, None, url
        except Exception as exc:  # noqa: BLE001
            return False, None, str(getattr(exc, "reason", exc)), url

    def _loop(self):
        while True:
            ok, version, error, url = self._probe()
            st = self.state
            if ok != st["ok"] or url != st["url"]:
                st.update(since=time.time())
                if ok:
                    st["epoch"] += 1
                    engine = self.studio._engine
                    if engine is not None:
                        engine.info = None          # node lists may have changed (restart)
            st.update(ok=ok, version=version, error=error, url=url, checked=time.time())
            self.wake.wait(self.PERIOD)
            self.wake.clear()

    def check_now(self):
        self.wake.set()

    def public(self):
        st = dict(self.state)
        st["for_s"] = round(time.time() - st["since"])
        return st


def migrate_from_h3studio(config_path: Path):
    """Encore was called H3 Studio: on the first start of a new Encore folder, take over the settings, defaults and
    queue of an H3 Studio folder next to it (same parent folder). Projects stay where they are."""
    if config_path.exists():
        return
    for old in ("H3Studio", "H3 Studio", "h3studio"):
        folder = config_path.resolve().parent.parent / old
        if (folder / "config.json").is_file():
            import shutil
            for name in ("config.json", "defaults.json", "queue.json"):
                if (folder / name).is_file() and not (config_path.parent / name).exists():
                    shutil.copy2(folder / name, config_path.parent / name)
            print(_t("server.settings_taken_from", folder=folder))
            return


class Studio:
    def __init__(self, config_path: Path = CONFIG_PATH):
        self.config_path = config_path
        self.host = "127.0.0.1"         # the address Encore listens on (main() sets it)
        migrate_from_h3studio(Path(config_path))
        self.config = projects.load_config(config_path)
        log.setup(config_path)                  # 0.53.1: logs/encore.log beside config.json
        projects.CONFIG = self.config           # 0.53.3: where ffmpeg is, for the length of the project's video
        log.info(f"Encore {projects.STUDIO_VERSION} started", config=str(Path(config_path).resolve()),
                 comfyui=self.config.get("comfy_url"), client=self.config.get("comfy_client_id"))
        i18n.set_language(self.config.get("language", "en"))
        mdpage.THEME[0] = self.config.get("theme", "dark")
        self._engine = None
        self.watch = ComfyWatch(self)
        self.installer = comfy_setup.Installer()
        self.downloads = downloads.Downloads(self)

    @property
    def engine(self):
        if self._engine is None:
            self._engine = engine_mod.Engine(self)
        return self._engine

    @property
    def root(self):
        return Path(self.config["projects_root"])

    def set_config(self, changes):
        config = dict(self.config)
        if "projects_root" in changes:
            root = Path(str(changes["projects_root"]).strip()).expanduser()
            if not str(root).strip():
                raise StudioError(_t("server.empty_projects_folder"))
            try:
                root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StudioError(_t("server.cannot_create", root=root, exc=exc)) from exc
            config["projects_root"] = str(root)
        if "comfy_url" in changes:
            url = str(changes["comfy_url"]).strip().rstrip("/")
            if not re.match(r"^https?://", url):
                raise StudioError(_t("server.invalid_comfyui_address_http_host_port"))
            config["comfy_url"] = url
            if getattr(self, "watch", None):
                self.watch.check_now()
        if "purge_comfy_copy" in changes:
            config["purge_comfy_copy"] = bool(changes["purge_comfy_copy"])
        if "configured" in changes:
            config["configured"] = bool(changes["configured"])
        if "comfy_dir" in changes:
            value = str(changes["comfy_dir"] or "").strip().strip('"')
            if value and comfy_setup.comfy_root(value) is None:
                raise StudioError(_t("server.is_not_a_comfyui_folder_it", value=value))
            config["comfy_dir"] = value
        if "comfy_python" in changes:
            config["comfy_python"] = str(changes["comfy_python"] or "").strip().strip('"')
            config.pop("comfy_python_check", None)
        if "comfy_python_check" in changes:
            config["comfy_python_check"] = changes["comfy_python_check"]
        if "setup_done" in changes:
            config["setup_done"] = bool(changes["setup_done"])
        if "theme" in changes:
            if changes["theme"] not in ("dark", "light"):
                raise StudioError(_t("server.unknown_theme"))
            config["theme"] = mdpage.THEME[0] = changes["theme"]
        if "language" in changes:
            code = str(changes["language"] or "en")
            if code not in {x["code"] for x in i18n.languages()}:
                raise StudioError(_t("server.unknown_language", code=code))
            config["language"] = i18n.set_language(code)
        # 0.51: notifications on the phone (ntfy)
        if "ntfy_enabled" in changes:
            config["ntfy_enabled"] = bool(changes["ntfy_enabled"])
        if "ntfy_server" in changes:
            server = str(changes["ntfy_server"] or "").strip().rstrip("/")
            if server and not re.match(r"^https?://", server):
                raise StudioError(_t("notify.invalid_server"))
            config["ntfy_server"] = server
        if "ntfy_topic" in changes:
            topic = str(changes["ntfy_topic"] or "").strip()
            if topic and not re.match(r"^[A-Za-z0-9_-]{1,64}$", topic):
                raise StudioError(_t("notify.invalid_topic"))
            config["ntfy_topic"] = topic
        if "ntfy_token" in changes:
            config["ntfy_token"] = str(changes["ntfy_token"] or "").strip()
        for key in ("hf_token", "hf_endpoint"):
            if key in changes:
                config[key] = str(changes[key] or "").strip()
        # 0.57: the queue on a phone (local network, read only)
        if "mobile_page" in changes:
            config["mobile_page"] = bool(changes["mobile_page"])
        if "mobile_port" in changes:
            config["mobile_port"] = mobile.clean_port(changes["mobile_port"])
        # 0.62.1: the refined faces blended at the cuts of an assembly
        if "faces_blend" in changes:
            try:
                config["faces_blend"] = max(0, min(24, int(changes["faces_blend"])))
            except (TypeError, ValueError) as exc:
                raise StudioError(_t("faces.bad_blend")) from exc
        if "faces_margin" in changes:
            try:
                config["faces_margin"] = max(0, min(256, int(changes["faces_margin"])))
            except (TypeError, ValueError) as exc:
                raise StudioError(_t("faces.bad_margin")) from exc
        if "faces_plus" in changes:
            config["faces_plus"] = bool(changes["faces_plus"])
        if "faces_tonematch" in changes:
            config["faces_tonematch"] = bool(changes["faces_tonematch"])
        projects.save_config(self.config_path, config)
        self.config = config
        projects.CONFIG = config
        if ("mobile_page" in changes or "mobile_port" in changes) and getattr(self, "mobile", None):
            self.mobile.apply()
        return self.public_config()

    @property
    def defaults_path(self):
        return Path(self.config_path).resolve().parent / "defaults.json"

    def setup_status(self):
        comfy_ok = bool(self.watch.state.get("ok"))
        info = None
        if comfy_ok:
            try:
                info = self.engine._object_info()
            except Exception:  # noqa: BLE001
                comfy_ok = False
        out = comfy_setup.status(self.config, info, comfy_ok)
        out["install"] = self.installer.public()
        out["comfy"] = self.watch.public()
        return out

    def public_config(self):
        return {**self.config, "root_exists": self.root.is_dir(), "studio_version": projects.STUDIO_VERSION,
                "language": i18n.language(), "languages": i18n.languages(), "ntfy_last": dict(notify.LAST),
                "mobile": self.mobile.public() if getattr(self, "mobile", None) else None,
                "faces_blend": engine_mod.assembler.faces_blend(self.config),
                "faces_margin": engine_mod.faces.margin_of(self.config),
                "faces_plus": engine_mod.faces.plus_of(self.config),
                "faces_tonematch": engine_mod.faces.tonematch_of(self.config)}

    # ------------------------------------------------------------------ ComfyUI
    def comfy(self, path, timeout=20):
        url = self.config["comfy_url"] + path
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise StudioError(_t("server.comfyui_unreachable_at", v0=self.config['comfy_url'], v1=getattr(exc, 'reason', exc))) from exc


def make_handler(studio: Studio):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Encore/" + projects.STUDIO_VERSION

        def log_message(self, fmt, *args):  # quieter console
            line = str(args[0]) if args else ""
            if "/favicon.ico" in line:                  # asked by every browser: not an error
                return
            if not str(args[1] if len(args) > 1 else "").startswith(("2", "3")):
                sys.stderr.write("Encore: " + fmt % args + "\n")

        # ---------------------------------------------------------- responses
        def send_json(self, data, status=200):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_html(self, text):
            self.send_bytes(text.encode("utf-8"), "text/html; charset=utf-8")

        def send_bytes(self, data: bytes, content_type: str, cache_control: str = "no-store"):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            self.wfile.write(data)

        def send_page(self):
            """index.html with the chosen language and the locale files put in it"""
            theme = json.dumps(studio.config.get("theme", "dark"))
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8").replace("<!--__I18N__-->", i18n.page_script(), 1) \
                .replace("<!--__THEME__-->", f"<script>window.H3THEME = {theme};</script>", 1)
            data = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def send_file(self, path: Path, cache=False):
            if not path.is_file():
                return self.send_json({"error": _t("server.file_not_found")}, 404)
            size = path.stat().st_size
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            if path.suffix.lower() in (".md", ".json", ".txt"):
                ctype = ("application/json" if path.suffix.lower() == ".json" else "text/plain") + "; charset=utf-8"
            start, end = 0, size - 1
            ranged = False
            header = self.headers.get("Range")
            if header and header.startswith("bytes="):
                try:
                    first, _, last = header[6:].split(",")[0].partition("-")
                    if first:
                        start = int(first)
                        end = int(last) if last else size - 1
                    else:
                        start = max(0, size - int(last))
                    end = min(end, size - 1)
                    ranged = start <= end
                except ValueError:
                    ranged = False
            self.send_response(206 if ranged else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
            if ranged:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            length = end - start + 1 if ranged else size
            self.send_header("Content-Length", str(length))
            self.end_headers()
            with open(path, "rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except ConnectionError:      # the browser stopped reading (a video often does)
                        return
                    remaining -= len(chunk)

        def body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_UPLOAD:
                raise StudioError(_t("server.file_too_big"))
            return self.rfile.read(length) if length else b""

        def json_body(self):
            raw = self.body()
            try:
                return json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError as exc:
                raise StudioError(_t("server.invalid_json_request")) from exc

        def twig_plan(self, name, branch, leaf):
            """The plan of a twig (or the master plan of a branch), with its validation and its timeline."""
            path = projects.project_dir(studio.root, name)
            if not branch:
                meta = projects.read_meta(path)
                known = plans.records_by_id(path)
                if leaf and leaf in known:
                    branch = takes.take_branch(known[leaf][1], None)
                branch = branch or (meta["branches"][0]["id"] if meta["branches"] else None)
            twig = plans.plan_of(path, branch, leaf, pending=studio.engine._pending_takes(name), project_name=name)
            errors, warnings = plan_core.validate(json.loads(json.dumps(twig["plan"])))
            out = dict(twig, branch=branch, leaf=leaf, takes={str(k): v for k, v in twig["takes"].items()},
                       validation={"errors": errors, "warnings": warnings})
            lock = set()
            frozen = twig.get("frozen")
            if not leaf and frozen and plans.timed(twig["plan"]):
                # 0.53.6 / 0.69: free clips whose timing would shift a later launched clip keep their length and link
                lock |= plans.locked_timing_clips(twig["plan"], frozen)
            if lock:
                out["lock_length"] = sorted(lock)
            return out

        def takes_listing(self, name):
            """The takes, with the clip names of the selected twig's plan for the column headers."""
            path = projects.project_dir(studio.root, name)
            names, selected = {}, None
            try:
                selected = projects.selected_plan(path)
                names = {i: c.get("name") for i, c in enumerate((selected["plan"] or {}).get("clips") or [], start=1)}
            except (StudioError, OSError, ValueError):
                pass
            out = takes.listing(path, names)
            out["twig"] = selected
            out["fits"] = plans.fits_map(path)
            # the master line of each branch (0.48): the clips of its master plan, the frozen ones
            out["masters"] = {}
            data = plans.load(path)
            for branch in projects.read_meta(path)["branches"]:
                master = data["masters"].get(branch["id"]) or {}
                frozen = plans.frozen_of(path, branch["id"], pending=studio.engine._pending_takes(name))
                out["masters"][branch["id"]] = {
                    "clips": [{"name": c.get("name") or "", "continue": bool(c.get("continue")),
                               **({"edit": c["edit"]} if "edit" in c else {}),
                               **({"edit_start": c["edit_start"]} if "edit_start" in c else {})}
                              for c in master.get("clips") or [] if isinstance(c, dict)],
                    "frozen": frozen["clips"] if frozen else 0}
            return out

        # ---------------------------------------------------------- routing
        def _refused(self, method):
            """Another web page must not drive Encore: a page of another site can send a POST to 127.0.0.1 (CSRF),
            and a site whose name points to 127.0.0.1 can read the answers (DNS rebinding). Returns the reason or
            None."""
            host = (self.headers.get("Host") or "").strip().lower()
            name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
            exposed = studio.host not in ("127.0.0.1", "localhost", "::1")
            if not exposed and name not in ("127.0.0.1", "localhost", "[::1]"):
                return "host"
            origin = self.headers.get("Origin")
            if origin and origin != "null" and urllib.parse.urlparse(origin).netloc.lower() != host:
                return "origin"
            if method != "GET" and self.headers.get("X-Encore") != "1":
                return "header"          # a custom header: a page of another site cannot send it without CORS
            return None

        def handle_any(self, method):
            why = self._refused(method)
            if why:
                sys.stderr.write(_t("server.request_refused", why=why, path=self.path) + "\n")
                return self._answer_error({"error": _t("server.request_refused", why=why, path=self.path)}, 403)
            url = urllib.parse.urlparse(self.path)
            parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
            query = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
            try:
                with self._lock_for(method, parts):
                    return self.route(method, parts, query)
            except ConnectionError:
                return None                     # the browser closed the connection: nothing to answer
            except StudioError as exc:
                if method != "GET":             # 0.53.5: a change refused is in the log
                    log.warning(f"refused: {method} {url.path}: {exc}", code=exc.code)
                return self._answer_error({"error": str(exc), **({"code": exc.code} if exc.code else {})}, 400)
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(_t("server.encore_internal_error", v0=f"{exc!r}"))
                log.error(f"server: internal error on {method} {url.path}", exc=exc)
                return self._answer_error({"error": _t("server.internal_error", exc=exc)}, 500)

        # 0.53.5: a change of a project holds that project's lock (projects never wait for each other); other changes
        # (configuration, defaults, a new project) the application's. Long transfers that only add their own new files
        # (an upload, frames cut for retouching) take no lock.
        LONG = (("resources",), ("retouch", "export"))

        def _lock_for(self, method, parts):
            if method == "GET":
                return _NoLock()
            api = parts[1:] if parts[:1] == ["api"] else parts
            if len(api) >= 2 and api[0] == "projects":
                if method == "POST" and tuple(api[2:]) in self.LONG:
                    return _NoLock()
                return projects.project_lock(api[1])
            return _LOCK

        def _stale(self, project, resource):
            """0.53.5: a delayed save older than one already applied (same page): ignored, and logged."""
            page, seq = self.headers.get("X-Encore-Page"), self.headers.get("X-Encore-Seq")
            if projects.stale_save(project, resource, page, seq):
                log.info("save ignored: a later one of the same page is already applied", project=project, what=resource, seq=seq)
                return True
            return False

        def _answer_error(self, data, status):
            try:
                self.send_json(data, status)
            except ConnectionError:
                pass

        def handle(self):
            try:
                super().handle()
            except ConnectionError:
                pass

        def do_GET(self):
            self.handle_any("GET")

        def do_POST(self):
            self.handle_any("POST")

        def do_PUT(self):
            self.handle_any("PUT")

        def do_DELETE(self):
            self.handle_any("DELETE")

        def route(self, method, parts, query):
            if method == "GET" and (not parts or parts == ["index.html"]):
                return self.send_page()
            if parts[:1] == ["files"] and method == "GET" and len(parts) >= 3:
                path = projects.project_dir(studio.root, parts[1])
                return self.send_file(projects.safe_join(path, "/".join(parts[2:])))
            if parts[:1] != ["api"]:
                return self.send_json({"error": _t("server.not_found")}, 404)
            api = parts[1:]
            if api == ["ping"]:
                return self.send_json({"app": "encore", "version": projects.STUDIO_VERSION})
            if api[:1] in (["setup"], ["models"]):
                return self._route_setup_and_models(method, api, query)
            if api[:1] == ["projects"] and len(api) >= 2:
                return self._route_project(method, api[1], api[2:], query)
            return self._route_system(method, api, query)

        def _route_setup_and_models(self, method, api, query):
            if api == ["setup"] and method == "GET":
                return self.send_json(studio.setup_status())
            if api == ["setup", "config"] and method == "PUT":
                body = self.json_body() or {}
                studio.set_config({k: body[k] for k in ("comfy_dir", "comfy_python") if k in body})
                if body.get("check_python"):
                    comfy_root = comfy_setup.comfy_root(studio.config.get("comfy_dir"))
                    exe, _kind, note = comfy_setup.find_python(comfy_root, studio.config.get("comfy_python") or "")
                    ok, text = comfy_setup.check_python(exe) if exe else (False, note or _t("server.comfyui_s_python_unknown"))
                    studio.set_config({"comfy_python_check": {"python": exe, "ok": ok, "text": text}})
                return self.send_json(studio.setup_status())
            if api == ["setup", "install"] and method == "POST":
                body = self.json_body() or {}
                comfy_root = comfy_setup.comfy_root(studio.config.get("comfy_dir"))
                if comfy_root is None:
                    raise StudioError(_t("server.first_give_the_comfyui_folder"))
                exe, _kind, note = comfy_setup.find_python(comfy_root, studio.config.get("comfy_python") or "")
                if not exe:
                    raise StudioError(note or _t("server.comfyui_s_python_unknown"))
                studio.installer.start(comfy_root, exe, comfy_setup.find_git(), body.get("packs") or [])
                return self.send_json(studio.setup_status())
            if api == ["setup", "done"] and method == "POST":
                st = studio.setup_status()
                if not st["required_ok"]:
                    raise StudioError(_t("server.the_required_custom_nodes_are_not"))
                studio.set_config({"setup_done": True})
                return self.send_json(studio.setup_status())
            if api == ["models"] and method == "GET":
                comfy_root = comfy_setup.comfy_root(studio.config.get("comfy_dir"))
                return self.send_json({"comfy_root": str(comfy_root) if comfy_root else None,
                                       "items": studio.downloads.listing(comfy_root, with_sizes=query.get("sizes") == "1")})
            if api == ["models", "download"] and method == "POST":
                body = self.json_body() or {}
                comfy_root = comfy_setup.comfy_root(studio.config.get("comfy_dir"))
                return self.send_json({"jobs": studio.downloads.start(comfy_root, str(body.get("id") or ""))})
            if api == ["models", "cancel"] and method == "POST":
                body = self.json_body() or {}
                return self.send_json({"jobs": studio.downloads.cancel(str(body.get("id") or ""))})
            return self.send_json({"error": _t("server.not_found")}, 404)

        def _route_system(self, method, api, query):
            root = studio.root
            if api == ["queue"] and method == "GET":
                return self.send_json(dict(studio.engine.queue_state(), comfy=studio.watch.public()))
            if api == ["log"] and method == "GET":      # 0.53.1: the error log (Installation screen)
                folder = log.folder()
                return self.send_json({"text": log.read(), "folder": str(folder) if folder else None,
                                       "file": str(folder / log.FILE) if folder else None})
            if api == ["comfy", "status"] and method == "GET":
                return self.send_json(studio.watch.public())
            if api == ["comfy", "check"] and method == "POST":
                studio.watch.check_now()
                time.sleep(0.8)
                return self.send_json(studio.watch.public())
            if api[:1] == ["queue"] and len(api) == 2 and method == "POST":
                return self._route_queue_action(api[1], self.json_body() or {})
            if api == ["notify", "test"] and method == "POST":
                # 0.51: « Send a test »: sent now, even when notifications are off, with the state of the queue
                q = studio.engine.queue_state()
                result = notify.publish(studio.config, _t("notify.test_title"),
                                        "\n".join([_t("notify.test_body"), notify.queue_line(q["waiting"], len(q["sent"]))]),
                                        force=True, wait=True)
                return self.send_json(dict(result or {}, last=dict(notify.LAST)))
            if api == ["config"]:
                return self.send_json(studio.public_config() if method == "GET" else studio.set_config(self.json_body()))
            if api == ["dirs"]:
                if method == "GET":
                    return self.send_json(folders.list_dirs(query.get("path", "")))
                body = self.json_body()
                return self.send_json(folders.make_dir(body.get("path", ""), body.get("name", "")))
            if api == ["defaults"]:
                if method == "GET":
                    return self.send_json(projects.load_defaults(studio.defaults_path))
                if method == "PUT":
                    body = self.json_body()
                    if self._stale("", "defaults"):
                        return self.send_json(dict(projects.load_defaults(studio.defaults_path), stale=True))
                    return self.send_json(projects.save_defaults(studio.defaults_path, body))
            if api == ["comfy", "ping"]:
                try:
                    stats = studio.comfy("/system_stats", timeout=5)
                    return self.send_json({"ok": True, "system": stats.get("system", {}), "devices": stats.get("devices", [])})
                except StudioError as exc:
                    return self.send_json({"ok": False, "error": str(exc)})
            if api == ["comfy", "object_info"]:
                return self.send_json(studio.comfy("/object_info", timeout=60))
            if api == ["projects"]:
                if method == "GET":
                    return self.send_json({"root": str(root), "projects": projects.list_projects(root)})
                body = self.json_body()
                root.mkdir(parents=True, exist_ok=True)
                return self.send_json(projects.create_project(root, body.get("name"), body.get("mode", "free"),
                                                              projects.load_defaults(studio.defaults_path)))
            return self.send_json({"error": _t("server.not_found")}, 404)

        def _route_queue_action(self, action, body):
            if action == "pause":
                return self.send_json(studio.engine.queue_pause("now" if body.get("mode") == "now" else "after"))
            if action == "resume":
                return self.send_json(studio.engine.queue_resume())
            if action == "move":
                return self.send_json(studio.engine.queue_move(body.get("group"), body.get("before")))
            if action == "suspend":
                return self.send_json(studio.engine.queue_suspend(body.get("group"), bool(body.get("suspended", True))))
            if action == "cancel":
                return self.send_json(studio.engine.queue_cancel(list(body.get("ids") or [])))
            if action == "clear-finished":          # 0.57: the finished list emptied
                return self.send_json(studio.engine.finished_clear())
            raise StudioError(_t("server.unknown_queue_action"))

        def _route_project(self, method, name, rest, query):
            root = studio.root
            if not rest and method == "GET":
                return self.send_json(projects.read_project(root, name))
            if rest == ["summary"] and method == "GET":         # what deleting it would remove
                return self.send_json(dict(projects.project_summary(root, name), busy=studio.engine.project_busy(name)))
            if not rest and method == "DELETE":                  # for good (the page asks first)
                if studio.engine.project_busy(name):
                    raise StudioError(_t("server.project_busy"), code="busy")
                out = projects.delete_project(root, name, studio.config.get("comfy_dir"))
                studio.engine.forget_project(name)
                return self.send_json(out)
            if rest[:1] in (["plan"], ["import-plan"], ["use-plan"], ["merge-plan"]):
                return self._route_project_plan(method, name, rest, query)
            if rest[:1] == ["branches"]:
                return self._route_project_branches(method, name, rest, query)
            if rest[:1] == ["resources"]:
                return self._route_project_resources(method, name, rest, query)
            if rest == ["settings"] and method == "PUT":
                body = self.json_body()
                if self._stale(name, "settings"):
                    return self.send_json({"settings": projects.read_meta(projects.project_dir(root, name)).get("settings"), "stale": True})
                return self.send_json(projects.save_settings(root, name, body))
            if rest == ["essence"] and method == "PUT":
                if studio.engine.active(name):
                    raise StudioError(_t("server.generations_of_this_branch_are_waiting"))
                return self.send_json(projects.set_essence(root, name, self.json_body() or {}))
            if rest == ["start-video"] and method == "PUT":
                return self.send_json(projects.set_start_video_file(root, name, (self.json_body() or {}).get("file")))
            if rest == ["infos"] and method == "GET":
                return self._route_project_infos(name, query)
            if rest == ["exports"]:
                if method == "DELETE":     # 0.53.1: an assembled video into the trash
                    return self.send_json(dict(trash.delete_export(root, name, query.get("file", "")),
                                               exports=exports.list_exports(projects.project_dir(root, name))))
                if method == "GET":
                    return self.send_json({"exports": exports.list_exports(projects.project_dir(root, name))})
            if rest == ["retouch", "export"] and method == "POST":
                # 0.53: « Images à retoucher »: the frames of an edited video, in a folder of the project and a zip
                body = self.json_body() or {}
                from . import retouch
                return self.send_json(retouch.export(root, name, body.get("branch") or "", body.get("plan"), body.get("picks"),
                                                     studio.config))
            if rest == ["convert-latents"]:
                # 0.50: the takes' latents written by the plugin (.pt) rewritten in MultiRef's format, once
                path = projects.project_dir(root, name)
                return self.send_json(latents.start_conversion(path) if method == "POST" else latents.conversion(path))
            return self._route_project_takes_and_jobs(method, name, rest, query)

        def _route_project_plan(self, method, name, rest, query):
            root = studio.root
            if rest == ["plan"] and method == "GET":
                # the plan of a twig (leaf = its last take) or the master plan of a branch (no leaf)
                return self.send_json(self.twig_plan(name, query.get("branch"), query.get("leaf") or None))
            if rest == ["plan"] and method == "PUT":
                body = self.json_body() or {}
                branch = body.get("branch") or query.get("branch")
                leaf = body.get("leaf", query.get("leaf")) or None
                plan = body.get("plan") if isinstance(body.get("plan"), dict) else body
                if not branch:          # no target: the plan of the selection (what GET /projects/<name> gives)
                    selected = projects.selected_plan(projects.project_dir(root, name))
                    branch, leaf = selected["branch"], selected["leaf"]
                if not branch:
                    raise StudioError(_t("server.plan_branch_missing"))
                out = projects.save_plan(root, name, plan, branch, leaf)
                return self.send_json(dict(out, **self.twig_plan(name, branch, leaf)))
            if rest == ["plan", "compose"] and method == "POST":
                # the composed H3 prompt of every clip of a plan being edited (nothing saved)
                body = self.json_body() or {}
                plan = body.get("plan") if isinstance(body.get("plan"), dict) else body
                plan = dict(plan, project=projects.project_dir(root, name).name)
                return self.send_json(plan_core.preview(plan))
            if rest == ["import-plan"] and method == "POST":
                data = self.body()
                filename = query.get("filename", "plan.json")
                out = projects.import_plan(root, name, data, filename, query.get("branch") or None,
                                           keep=query.get("keep", "1") != "0")
                out["project"] = projects.read_project(root, name)
                return self.send_json(out)
            if rest == ["use-plan"] and method == "POST":
                body = self.json_body() or {}
                return self.send_json(projects.use_twig_plan(root, name, body.get("branch"), body.get("leaf"),
                                                             body.get("name"), pending=studio.engine._pending_takes(name)))
            if rest == ["merge-plan", "analyze"] and method == "POST":
                return self.send_json(merge.analyze(root, name, query.get("branch") or "", self.body(), query.get("filename", "plan.json")))
            if rest == ["merge-plan", "validate"] and method == "POST":
                body = self.json_body() or {}
                path = projects.project_dir(root, name)
                merged, blockers, warnings, info = merge.validate_merge(
                    path, str(body.get("branch") or ""), body.get("new_plan") or {},
                    body.get("blocks") or [], body.get("old_keep") or {}, body.get("clip_source") or {},
                    keep_media=bool(body.get("keep_media", True)),
                )
                return self.send_json({
                    "merged_plan": merged, "blockers": blockers, "warnings": warnings,
                    "renamed_subjects": info.get("renamed_subjects") or {}, "renamed_files": info.get("renamed_files") or {},
                })
            if rest == ["merge-plan", "apply"] and method == "POST":
                return self.send_json(merge.apply(root, name, self.json_body() or {}))
            if rest == ["merge-plan", "clip"] and method == "POST":
                pick = query.get("pick")
                exp_f = query.get("expected_frames")
                exp_c = query.get("expected_continue")
                return self.send_json(merge.extract_clip(
                    root, name, query.get("branch") or "", self.body(), query.get("filename", "plan.json"),
                    leaf_id=query.get("leaf") or None,
                    clip_index=int(query.get("clip") or 1),
                    target_name=query.get("name") or "",
                    pick_index=int(pick) if pick and pick.isdigit() else None,
                    expected_frames=int(exp_f) if exp_f and exp_f.isdigit() else None,
                    expected_continue=(exp_c == "1") if exp_c in ("0", "1") else None,
                    adapt_timing=query.get("adapt") == "1",
                ))
            return self.send_json({"error": _t("server.not_found")}, 404)

        def _route_project_branches(self, method, name, rest, query):
            root = studio.root
            if rest == ["branches"] and method == "POST":
                # « + nouvelle branche »: empty, from a plan file (?how=file&filename=…, the file as body), or a
                # duplicate of a branch, with or without the clips of a twig ({how: copy|clips, source, leaf, upto | keep})
                if query.get("how") == "file":
                    out = projects.new_branch(root, name, "file", data=self.body(), filename=query.get("filename", "plan.json"),
                                              label=query.get("name"), keep_from=query.get("keep_from") or None)
                else:
                    body = self.json_body() or {}
                    out = projects.new_branch(
                        root, name, body.get("how") or "empty", source=body.get("source"),
                        leaf=body.get("leaf"), upto=body.get("upto"), label=body.get("name"), keep=body.get("keep"),
                        width=body.get("width"), height=body.get("height"), draft_upscale=body.get("draft_upscale"),
                    )
                out["project"] = projects.read_project(root, name)
                return self.send_json(out)
            if len(rest) == 4 and rest[2] == "draft-preview" and method == "GET":
                path = projects.project_dir(root, name)
                bid, idx = rest[1], int(rest[3])
                _lat, mp4 = projects.draft_upscale_files(path, bid, idx)
                if not mp4.is_file():
                    br = projects.find_branch(projects.read_meta(path)["branches"], bid)
                    tid = (((br.get("draft_upscale") or {}).get("takes") or {}).get(str(idx)) or {}).get("take")
                    if tid:
                        mp4 = takes.take_files(path, idx, tid)[2]
                return self.send_file(mp4, cache=True)
            if len(rest) == 3 and rest[2] == "fill" and method == "POST":
                body = self.json_body() or {}
                return self.send_json(studio.engine.fill_twig(name, rest[1], leaf=body.get("leaf") or None,
                                                              dry_run=bool(body.get("dry_run", True)),
                                                              assemble=bool(body.get("assemble", True))))
            if len(rest) == 3 and rest[2] == "insert-clips" and method == "POST":
                body = self.json_body() or {}
                meta = projects.read_meta(projects.project_dir(root, name))
                default = meta["branches"][0]["id"] if meta["branches"] else None
                if studio.engine.active_in_branch(name, rest[1], default):
                    raise StudioError(_t("server.generations_of_this_branch_are_waiting"))
                return self.send_json(projects.insert_branch_clips(root, name, rest[1], int(body.get("at") or 0),
                                                                   body.get("clips") or []))
            if len(rest) == 3 and rest[2] == "remove-clips" and method == "POST":
                body = self.json_body() or {}
                meta = projects.read_meta(projects.project_dir(root, name))
                default = meta["branches"][0]["id"] if meta["branches"] else None
                if studio.engine.active_in_branch(name, rest[1], default):
                    raise StudioError(_t("server.generations_of_this_branch_are_waiting"))
                return self.send_json(projects.remove_branch_clips(root, name, rest[1], int(body.get("at") or 0),
                                                                   int(body.get("count") or 1)))
            if len(rest) == 2 and method == "PUT":
                body = self.json_body() or {}
                if self._stale(name, "branch:" + rest[1] + ":" + ",".join(sorted(body))):
                    meta = projects.read_meta(projects.project_dir(root, name))
                    return self.send_json({"branch": projects.find_branch(meta["branches"], rest[1]), "branches": meta["branches"], "stale": True})
                if any(k in body for k in ("song", "width", "height", "ref_image_size")):
                    meta = projects.read_meta(projects.project_dir(root, name))
                    branch = projects.find_branch(meta["branches"], rest[1])
                    default = meta["branches"][0]["id"]
                    changed = ("song" in body and (body["song"] or "") != (branch.get("song") or "")) \
                        or any(k in body and int(body[k]) != int(branch.get(k) or 0) for k in ("width", "height")) \
                        or ("ref_image_size" in body and body["ref_image_size"] != branch.get("ref_image_size"))
                    if changed and studio.engine.active_in_branch(name, rest[1], default):
                        raise StudioError(_t("server.generations_of_this_branch_are_waiting"))
                return self.send_json(projects.update_branch(root, name, rest[1], body))
            if len(rest) == 2 and method == "DELETE":
                meta = projects.read_meta(projects.project_dir(root, name))
                projects.find_branch(meta["branches"], rest[1])
                if studio.engine.active_in_branch(name, rest[1], meta["branches"][0]["id"]):
                    raise StudioError(_t("server.generations_or_an_assembly_of_this"))
                return self.send_json(projects.delete_branch(root, name, rest[1], query.get("confirm") == "1"))
            return self.send_json({"error": _t("server.not_found")}, 404)

        def _route_project_infos(self, name, query):
            root = studio.root
            rel = query.get("file", "")
            if not rel.startswith("exports/") or not rel.endswith(".infos.md"):
                raise StudioError(_t("server.invalid_info_sheet"))
            pdir = projects.project_dir(root, name)
            file = projects.safe_join(pdir, rel)
            if not file.is_file():
                return self.send_json({"error": _t("server.info_sheet_not_found")}, 404)
            base = f"/files/{name}/"
            json_rel = rel[:-3] + ".json"
            color = None
            try:            # the colour of the video's branch, as in the Prises tab
                info = json.loads(projects.safe_join(pdir, json_rel).read_text(encoding="utf-8"))
                bid = (info.get("branch") or info.get("branche") or {}).get("id")      # "branche": before 0.25
                color = next((b.get("color") for b in projects.read_meta(pdir)["branches"] if b["id"] == bid), None)
            except (OSError, ValueError, StudioError):
                pass
            body = mdpage.page(file.read_text(encoding="utf-8"), file.name[:-9],
                               source_url=base + rel + "?t=1",
                               json_url=base + json_rel + "?t=1" if projects.safe_join(pdir, json_rel).is_file() else None,
                               color=color)
            return self.send_html(body)

        def _route_project_takes_and_jobs(self, method, name, rest, query):
            root = studio.root
            if rest == ["takes"] and method == "GET":
                projects.project_dir(root, name)
                return self.send_json(self.takes_listing(name))
            if len(rest) == 3 and rest[0] == "jobs" and rest[2] == "plan" and method == "GET":
                return self.send_json(studio.engine.job_plan(name, rest[1]))
            if len(rest) == 4 and rest[0] == "takes" and rest[3] == "plan" and method == "GET" and rest[1].isdigit():
                return self.send_json(takeplan.take_plan(root, name, int(rest[1]), rest[2]))
            if rest == ["selection"] and method == "PUT":
                path = projects.project_dir(root, name)
                body = self.json_body() or {}
                if self._stale(name, "selection"):
                    return self.send_json(dict(self.takes_listing(name), stale=True))
                takes.save_selection(path, None, body.get("selection") or {}, fits=plans.fits_map(path),
                                     pending=studio.engine._pending_takes(name))
                return self.send_json(self.takes_listing(name))
            if rest == ["generate"] and method == "POST":
                body = self.json_body() or {}
                job = studio.engine.generate(
                    name, body.get("clip"), after=body.get("after"), plan_from=body.get("plan_from"), entry=body.get("entry"),
                    seed=body.get("seed"), branch=body.get("branch"), loras=body.get("loras"),
                    upscale_settings=body.get("upscale_settings"), edit_instruction=body.get("edit_instruction"),
                    line=bool(body.get("line")))
                # 0.59: a next clip the master plan has not: it becomes its next clip (the generation is queued anyway)
                if body.get("add_to_master") and not body.get("line") and isinstance(body.get("entry"), dict):
                    try:
                        master = projects.add_master_clip(studio.root, name, job.get("branch"), int(body.get("clip")), body["entry"])
                    except StudioError as exc:
                        log.warning("next clip not added to the master plan", project=name, error=str(exc))
                        master, job = None, dict(job, master_error=str(exc))
                    if master:
                        job = dict(job, master_added=True, master_plan=master)
                return self.send_json(job)
            if rest == ["assemble"] and method == "POST":
                body = self.json_body() or {}
                if body.get("job"):
                    return self.send_json(studio.engine.assemble(name, None, None, job_id=body["job"]))
                if not body.get("clip") or not body.get("take"):
                    raise StudioError(_t("server.assembly_give_the_last_take_of"))
                return self.send_json(studio.engine.assemble(name, body["clip"], body["take"]))
            # 0.55: RelayVSR, a take or an assembled video made ×2 / ×4
            if rest == ["vsr"] and method == "GET":
                return self.send_json(studio.engine.vsr_state(name))
            if rest == ["vsr"] and method == "POST":
                body = self.json_body() or {}
                if body.get("export"):
                    return self.send_json(studio.engine.vsr_export(name, body["export"], body.get("scale")))
                return self.send_json(studio.engine.vsr_take(name, str(body.get("take") or ""), body.get("scale")))
            if rest == ["vsr"] and method == "DELETE":
                trash.delete_upscaled(root, name, query.get("take", ""), query.get("scale"))
                return self.send_json(studio.engine.vsr_state(name))
            # 0.63: ↻ refaire en gardant la suite
            if rest == ["retake"] and method == "GET":
                return self.send_json(studio.engine.retake_info(name, query.get("take", "")))
            if rest == ["retake"] and method == "POST":
                body = self.json_body() or {}
                return self.send_json(studio.engine.retake(name, str(body.get("take") or ""), body.get("copy") or "tree",
                                                           body.get("seed")))
            # 0.61: the faces of a take refined (FaceRefine)
            if rest == ["faces"] and method == "GET":
                return self.send_json(studio.engine.faces_state(name))
            if rest == ["faces"] and method == "POST":
                body = self.json_body() or {}
                return self.send_json(studio.engine.faces_take(name, str(body.get("take") or ""), body.get("faces")))
            if rest == ["faces"] and method == "DELETE":
                trash.delete_faces(root, name, query.get("take", ""))
                return self.send_json(studio.engine.faces_state(name))
            if rest == ["jobs"] and method == "GET":
                projects.project_dir(root, name)
                return self.send_json(studio.engine.list_jobs(name))
            if len(rest) == 3 and rest[0] == "jobs" and rest[2] == "preview" and method == "GET":
                preview = studio.engine.preview(name, rest[1])
                if not preview:
                    return self.send_json({"error": _t("server.no_preview")}, 404)
                return self.send_bytes(preview[0], preview[1], "max-age=60")   # each version has its own address (?s=)
            if rest == ["cancel"] and method == "POST":
                return self.send_json(studio.engine.cancel(name, (self.json_body() or {}).get("ids") or []))
            if rest == ["remove-job"] and method == "POST":
                return self.send_json(studio.engine.remove(name, (self.json_body() or {}).get("id")))
            # chantier A, A3: deleting a take (with the takes made after it) and the trash
            if rest == ["takes", "delete"] and method == "POST":
                body = self.json_body() or {}
                busy = set()
                for j in studio.engine.active(name):
                    # 0.54.2: a new scene waiting does not hold the take it was timed after (it needs nothing of it)
                    busy.update(x for x in (j.get("take_id"), (j.get("studio") or {}).get("predecessor") if j.get("parentToken") else None) if x)
                out = trash.delete_take(root, name, str(body.get("take") or ""), bool(body.get("confirm")), busy)
                if out.get("deleted"):
                    out["project"] = projects.read_project(root, name)
                return self.send_json(out)
            if rest == ["trash"] and method == "GET":
                return self.send_json(trash.listing(root, name))
            if rest == ["trash"] and method == "DELETE":
                return self.send_json(trash.erase(root, name))
            if len(rest) == 3 and rest[0] == "trash" and rest[2] == "restore" and method == "POST":
                return self.send_json(trash.restore(root, name, rest[1]))
            if len(rest) == 2 and rest[0] == "trash" and method == "DELETE":
                return self.send_json(trash.erase(root, name, rest[1]))
            return self.send_json({"error": _t("server.not_found")}, 404)

        def _route_project_resources(self, method, name, rest, query):
            root = studio.root
            if rest == ["resources", "preview"]:
                rel = query.get("path", "")
                if method == "GET":
                    return self.send_json(previews.status(root, name, rel))
                if method == "POST":
                    return self.send_json(previews.start(root, name, rel, studio.config))
                if method == "DELETE":
                    return self.send_json(previews.cancel(root, name, rel))
            if rest == ["resources", "duration"] and method == "GET":  # 0.53.3: the length of a project video
                return self.send_json({"seconds": previews.video_duration(root, name, query.get("path", ""), studio.config)})
            if rest == ["resources", "filmstrip"] and method == "GET":  # 0.67: continuous thumbnail strip for edit_video
                opt_f = lambda k: float(query[k]) if query.get(k) not in (None, "") else None  # noqa: E731
                return self.send_json(previews.filmstrip(
                    root, name, query.get("path", ""), studio.config,
                    int(query.get("count") or 80), start=opt_f("start"), end=opt_f("end"),
                ))
            if rest == ["resources", "scenes"] and method == "GET":    # changes of shot in a segment
                return self.send_json(previews.scene_cuts(root, name, query.get("path", ""), int(query.get("start") or 0),
                                                          int(query.get("end") or 0), studio.config))
            if rest == ["resources", "detect-scenes"] and method == "GET":  # 0.67.3: auto-calibrated macro-scene detection
                opt_f = lambda k: float(query[k]) if query.get(k) not in (None, "") else None  # noqa: E731
                opt_i = lambda k: int(query[k]) if query.get(k) not in (None, "") else None  # noqa: E731
                return self.send_json(previews.detect_scenes(
                    root, name, query.get("path", ""), studio.config,
                    min_scene=opt_f("min_scene"), max_scenes=opt_i("max_scenes"),
                    sensitivity=opt_f("sensitivity") if opt_f("sensitivity") is not None else 0.5,
                ))
            if rest == ["resources", "thumb"]:      # the start video's segment, small (Takes tab)
                rel, first, last = query.get("path", ""), int(query.get("start") or 0), int(query.get("end") or 0)
                if method == "GET":
                    return self.send_json(previews.thumb_status(root, name, rel, first, last))
                if method == "POST":
                    return self.send_json(previews.thumb_start(root, name, rel, first, last, studio.config))
            if rest == ["resources", "compare"]:    # 0.55.1: an edit take's original passage, at its size
                args = (query.get("path", ""), int(query.get("start") or 0), int(query.get("end") or 0),
                        int(query.get("w") or 0), int(query.get("h") or 0))
                if method == "GET":
                    return self.send_json(previews.compare_status(root, name, *args))
                if method == "POST":
                    return self.send_json(previews.compare_start(root, name, *args, studio.config))
            if rest == ["resources", "usage"] and method == "GET":
                return self.send_json(resources.usage(root, name, query.get("path", ""), studio.engine.files_waiting(name)))
            if rest == ["resources", "usages"] and method == "GET":     # every file: used, by takes only, unused
                return self.send_json(resources.usages(root, name, studio.engine.files_waiting(name)))
            if rest == ["resources", "delete-unused"] and method == "POST":
                body = self.json_body() or {}
                out = resources.delete_unused(root, name, list(body.get("paths") or []), studio.engine.files_waiting(name),
                                              comfy_dir=studio.config.get("comfy_dir"))
                studio.engine.uploaded = {}         # sent again if they are ever imported back
                return self.send_json(out)
            if rest == ["resources"] and method == "DELETE":
                out = resources.delete(root, name, query.get("path", ""), confirm=query.get("confirm") == "1",
                                       comfy_dir=studio.config.get("comfy_dir"), busy=studio.engine.files_waiting(name))
                if out.get("sha"):        # sent again if it is ever imported back
                    studio.engine.uploaded = {k: v for k, v in studio.engine.uploaded.items() if v != out["sha"]}
                return self.send_json(out)
            if rest == ["resources"]:
                if method == "GET":
                    return self.send_json(projects.list_resources(root, name))
                if method == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    if length > MAX_RESOURCE:
                        raise StudioError(_t("server.file_too_big"))
                    return self.send_json(projects.add_resource_stream(root, name, query.get("kind", ""), query.get("filename", ""),
                                                                       self.rfile, length))
            return self.send_json({"error": _t("server.not_found")}, 404)

    return Handler


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Encore")
    parser.add_argument("--port", type=int, default=8190)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    args = parser.parse_args(argv)
    studio = Studio(Path(args.config))
    studio.host = args.host
    handler = make_handler(studio)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    studio.mobile = mobile.MobilePage(studio, handler)        # 0.57: the queue on a phone, when the setting is on
    studio.mobile.apply()
    url = f"http://{args.host}:{args.port}/"
    print(f"Encore {projects.STUDIO_VERSION} : {url}")
    print(_t("server.projects_folder", root=studio.root))
    print(f"  ComfyUI : {studio.config['comfy_url']}")
    for murl in (studio.mobile.public().get("urls") or []):
        print(_t("mobile.console", url=murl))
    if studio.mobile.error:
        print(studio.mobile.error)
    print(_t("server.ctrl_c_to_stop"))
    try:
        studio.engine           # the queue left at the last run starts again
    except Exception as exc:  # noqa: BLE001
        print(_t("server.generation_queue_not_reloaded", exc=exc))
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print(_t("server.encore_stopped"))


if __name__ == "__main__":
    main()
