"""Encore - 0.57: the generation queue on a phone, on the local network, read only.

A second small HTTP server, on its own port (DEFAULT_PORT), listening on every interface; started only when the
setting « mobile page » is on. It answers GET only, and only: the page, the state of the queue (running, waiting,
finished), the sampling preview of a running generation and the videos of finished ones (a take, an assembled video,
a take made larger). Encore's own API stays on 127.0.0.1.
"""
import json
import re
import socket
import threading
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path

from . import i18n, log, projects
from .i18n import t as _t

DEFAULT_PORT = 8263
PAGE = Path(__file__).resolve().parent / "data" / "mobile.html"
# the files of a project the page may play
FILES = (re.compile(r"takes/clip_\d{3}/[A-Za-z0-9][A-Za-z0-9_\-]*\.mp4"),
         re.compile(r"exports/[^/\\]+\.mp4"),
         re.compile(r"upscaled/[A-Za-z0-9][A-Za-z0-9_\-]*\.mp4"),
         re.compile(r"faces/[A-Za-z0-9][A-Za-z0-9_\-]*\.mp4"))
STRINGS = ("title", "running", "waiting", "finished", "nothing_running", "nothing_waiting", "nothing_finished", "paused",
           "unreachable", "long", "short", "close", "live", "done_at", "error_at", "cancelled_at", "clip", "assembly",
           "vsr_take", "vsr_assembly", "faces_take", "next", "updated", "zone_context", "zone_edit", "zone_tail", "started_in", "sent",
           # 0.62.6: ⓘ Infos
           "info", "info_loading", "info_take", "info_seed", "info_size", "info_length", "info_made", "info_took", "info_prompt",
           "info_copy", "info_copied", "info_refs", "info_generation", "info_model", "info_loras", "info_steps", "info_upscale",
           "info_vsr", "info_faces", "info_face_row", "info_no_prompt", "info_mode_free", "info_mode_music", "info_none",
           # 0.68: cancel a running or waiting generation from the phone
           "cancel", "cancel_confirm", "cancel_keep", "cancel_yes", "cancel_error")
JOB_KEYS = ("id", "project", "kind", "clip", "clips", "first", "branch_name", "branch_color", "status", "progress", "step",
            "eta", "start_in", "preview", "previewMime", "frames", "vsr", "vsr_of", "faces", "seed", "parentToken", "dispatched", "suspended",
            "comfy_ahead", "lot_label")


def lan_addresses():
    """The addresses of this PC on the local network (to type on the phone)."""
    found = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("10.255.255.255", 1))       # no packet is sent: picks the interface of the default route
            found.append(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass
    try:
        for addr in socket.gethostbyname_ex(socket.gethostname())[2]:
            if addr not in found:
                found.append(addr)
    except OSError:
        pass
    return [a for a in found if not a.startswith("127.") and a != "0.0.0.0"]


def clean_port(value):
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise projects.StudioError(_t("mobile.bad_port"))
    if not 1024 <= port <= 65535:
        raise projects.StudioError(_t("mobile.bad_port"))
    return port


def queue_view(engine):
    """What the page shows of the queue (all projects)."""
    q = engine.queue_state()
    pick = lambda j: {k: j.get(k) for k in JOB_KEYS}  # noqa: E731
    return {"paused": q.get("paused"), "running": [pick(j) for j in q.get("sent") or []],
            "waiting": [dict(pick(j), group=g.get("label")) for g in q.get("groups") or [] for j in g.get("jobs") or []],
            "finished": q.get("finished") or []}


def make_handler(studio, base):
    class Mobile(base):
        def _refused(self, method):
            if method == "GET":
                return None
            if method != "POST":
                return "method"
            host = (self.headers.get("Host") or "").strip().lower()
            origin = self.headers.get("Origin")
            if origin and origin != "null" and urllib.parse.urlparse(origin).netloc.lower() != host:
                return "origin"
            if self.headers.get("X-Encore") != "1":
                return "header"
            return None

        def route(self, method, parts, query):
            if method == "POST":
                if parts == ["api", "queue", "cancel"]:
                    body = self.json_body() or {}
                    raw_ids = body.get("ids") if isinstance(body.get("ids"), list) else ([body["id"]] if body.get("id") else [])
                    ids = [str(x) for x in raw_ids if isinstance(x, str) and x]
                    if ids:
                        studio.engine.queue_cancel(ids)
                    return self.send_json(queue_view(studio.engine))
                return self.send_json({"error": _t("mobile.read_only")}, 405)
            if method != "GET":
                return self.send_json({"error": _t("mobile.read_only")}, 405)
            if not parts or parts == ["index.html"]:
                strings = {k: _t("mobile." + k) for k in STRINGS}
                html = PAGE.read_text(encoding="utf-8").replace(
                    "<!--__STRINGS__-->", "<script>window.T = " + json.dumps(strings, ensure_ascii=False).replace("</", "<\\/")
                    + ";</script>", 1).replace('<html lang="fr">', f'<html lang="{i18n.language()}">', 1)
                return self.send_html(html)
            if parts == ["api", "queue"]:
                return self.send_json(queue_view(studio.engine))
            if len(parts) == 3 and parts[:2] == ["api", "info"]:
                # 0.62.6: ⓘ Infos, what a generation sends (or sent) to H3
                from . import previews, takeplan
                try:
                    return self.send_json(takeplan.generation_info(studio.engine, studio.root, parts[2],
                                                                   previews.find_ffmpeg(studio.config)))
                except projects.StudioError as exc:
                    return self.send_json({"error": str(exc)}, 404)
            if len(parts) == 3 and parts[0] == "preview":
                preview = studio.engine.preview(parts[1], parts[2])
                if not preview:
                    return self.send_json({"error": _t("server.no_preview")}, 404)
                return self.send_bytes(preview[0], preview[1])
            if parts[:1] == ["files"] and len(parts) >= 3:
                rel = "/".join(parts[2:])
                if not any(r.fullmatch(rel) for r in FILES):
                    return self.send_json({"error": _t("server.not_found")}, 404)
                path = projects.project_dir(studio.root, parts[1])
                return self.send_file(projects.safe_join(path, rel))
            return self.send_json({"error": _t("server.not_found")}, 404)

    return Mobile


class MobilePage:
    """Starts and stops the phone page as the settings say."""

    def __init__(self, studio, base_handler):
        self.studio, self.base = studio, base_handler
        self.server = None
        self.port = None
        self.error = None
        self.lock = threading.Lock()

    def apply(self):
        cfg = self.studio.config
        want = bool(cfg.get("mobile_page"))
        port = int(cfg.get("mobile_port") or DEFAULT_PORT)
        with self.lock:
            if self.server and (not want or port != self.port):
                self._stop()
            if want and not self.server:
                try:
                    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(self.studio, self.base))
                except OSError as exc:
                    self.error = _t("mobile.cannot_listen", port=port, exc=exc)
                    log.warning("mobile page: cannot listen", port=port, exc=exc)
                    return
                server.daemon_threads = True
                self.server, self.port, self.error = server, port, None
                threading.Thread(target=server.serve_forever, name="encore-mobile", daemon=True).start()
                log.info("mobile page started", port=port)
            if not want:
                self.error = None

    def _stop(self):
        server, self.server = self.server, None
        try:
            server.shutdown()
            server.server_close()
        except OSError:
            pass
        log.info("mobile page stopped", port=self.port)

    def public(self):
        port = self.port or int(self.studio.config.get("mobile_port") or DEFAULT_PORT)
        running = self.server is not None
        return {"running": running, "port": port, "error": self.error,
                "urls": [f"http://{a}:{port}/" for a in lan_addresses()] if running else []}
