"""Encore - notifications on the phone (0.51), through ntfy (https://ntfy.sh, or a server of one's own).

Encore publishes a short message (JSON publishing: title, text, priority, tags) to the topic set in its settings;
the ntfy app on the phone, subscribed to that topic, shows it. No picture is ever attached. Sending never blocks nor
slows a generation: it runs in a thread, with a short timeout; a failure is written in the log and kept to be shown
in the settings.
"""
import json
import threading
import time
import urllib.error
import urllib.request

from .i18n import t as _t

DEFAULT_SERVER = "https://ntfy.sh"
TIMEOUT = 10

# the last sending: {"at": seconds, "ok": bool, "error": text}, shown in the settings
LAST = {}


def settings(config):
    """(enabled, server, topic, token) from Encore's settings."""
    server = str(config.get("ntfy_server") or DEFAULT_SERVER).strip().rstrip("/") or DEFAULT_SERVER
    return (bool(config.get("ntfy_enabled")) and bool(str(config.get("ntfy_topic") or "").strip()),
            server, str(config.get("ntfy_topic") or "").strip(), str(config.get("ntfy_token") or "").strip())


COMMANDS = {"etat", "état", "status", "state"}       # 0.52: what the command topic understands


def command_topic(topic):
    """The topic Encore listens to for commands (0.52): the notification topic + « -cmd »."""
    return f"{topic}-cmd" if topic else ""


def state_button(config):
    """The ntfy action « 📊 State »: one tap sends « etat » to the command topic (with the token, if any)."""
    _enabled, server, topic, token = settings(config)
    action = {"action": "http", "label": _t("notify.state_button"), "url": f"{server}/{command_topic(topic)}",
              "method": "POST", "body": "etat", "clear": False}
    if token:
        action["headers"] = {"Authorization": f"Bearer {token}"}
    return action


def publish(config, title, message, priority=3, tags=(), force=False, wait=False, actions=()):
    """Sends one notification (in a thread unless wait). force: even when notifications are off (« Send a test »).
    actions: ntfy action buttons. Returns None, or with wait the result {"ok", "error"}."""
    enabled, server, topic, token = settings(config)
    if not topic or not (enabled or force):
        return {"ok": False, "error": _t("notify.no_topic")} if wait else None
    payload = {"topic": topic, "title": title, "message": message, "priority": int(priority), "tags": list(tags)}
    if actions:
        payload["actions"] = list(actions)
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    def send():
        try:
            request = urllib.request.Request(server + "/", data=body, headers=headers, method="POST")
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                response.read()
            LAST.clear()
            LAST.update(at=time.time(), ok=True, error=None)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            reason = getattr(exc, "reason", None) or exc
            if isinstance(exc, urllib.error.HTTPError):
                reason = f"HTTP {exc.code} {exc.reason}"
            LAST.clear()
            LAST.update(at=time.time(), ok=False, error=str(reason))
            print(f"[encore] notification not sent ({server}): {reason}")
        return dict(LAST)

    if wait:
        return send()
    threading.Thread(target=send, daemon=True, name="encore-notify").start()
    return None


def duration(seconds):
    """« 4 min 12 s », « 38 s », « 1 h 05 »."""
    seconds = int(round(max(0, seconds or 0)))
    if seconds >= 3600:
        return f"{seconds // 3600} h {seconds % 3600 // 60:02d}"
    if seconds >= 60:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds} s"


def queue_line(waiting, running):
    """The state of the queue, given in every notification."""
    if not waiting and not running:
        return _t("notify.queue_empty")
    return _t("notify.queue_state", waiting=waiting, running=running)


class Listener:
    """0.52: listens to the command topic (an outgoing connection to the ntfy server: nothing is opened on the PC)
    and calls on_command(text) for each command it understands. Reconnects by itself; follows the settings."""

    def __init__(self, get_config, on_command):
        self.get_config, self.on_command = get_config, on_command
        self.since = None
        self.thread = threading.Thread(target=self._loop, daemon=True, name="encore-notify-listen")
        self.thread.start()

    def _loop(self):
        wait = 5
        while True:
            config = self.get_config()
            enabled, server, topic, token = settings(config)
            if not enabled:
                time.sleep(3)
                continue
            key = (server, topic, token)
            since = self.since or str(int(time.time()))
            url = f"{server}/{command_topic(topic)}/json?since={since}"
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=90) as response:
                    wait = 5
                    for raw in response:
                        event = json.loads(raw.decode("utf-8") or "{}") if raw.strip() else {}
                        if event.get("id"):
                            self.since = event["id"]
                        if event.get("event") == "message":
                            text = str(event.get("message") or "").strip().lower()
                            if text in COMMANDS:
                                try:
                                    self.on_command(text)
                                except Exception as exc:  # noqa: BLE001 - keep listening
                                    print(f"[encore] notification command failed: {exc}")
                        enabled2, *rest = settings(self.get_config())
                        if not enabled2 or tuple(rest) != key:
                            self.since = None
                            break               # the settings changed: connect again with them
            except (urllib.error.URLError, OSError, ValueError) as exc:
                if isinstance(exc, urllib.error.HTTPError) or wait >= 20:
                    print(f"[encore] notification commands: {getattr(exc, 'reason', exc)}")
                time.sleep(wait)
                wait = min(60, wait * 2)
