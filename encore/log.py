"""Encore - the error log (0.53.1): logs/encore.log next to config.json, to find what went wrong afterwards.

Five files of 1 MB at most (encore.log, then encore.log.1 … .4, the oldest one dropped). What goes in it: the
generations and assemblies that fail (project, branch, clip, take, and the whole error ComfyUI sent: node, message,
trace), the takes that cannot be collected, the internal errors of the server with their trace, the life of the
connection to ComfyUI (opened, lost, the queue taken over at start), the generations removed or cancelled.
Nothing in it is needed to run: a log that cannot be written is skipped. Never sent to the browser but by the
Installation screen (GET /api/log), never in a delivered zip (*.log).
"""
from __future__ import annotations

import logging
import logging.handlers
import traceback
from pathlib import Path

NAME = "encore"
FILE = "encore.log"
MAX_BYTES = 1024 * 1024
BACKUPS = 4
_logger = logging.getLogger(NAME)
_folder: Path | None = None


def setup(config_path) -> Path | None:
    """Opens logs/encore.log beside the config file (once per folder). Returns the folder, or None."""
    global _folder
    folder = Path(config_path).resolve().parent / "logs"
    if _folder == folder:
        return folder
    for handler in list(_logger.handlers):
        _logger.removeHandler(handler)
        handler.close()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(folder / FILE, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    except OSError:
        _folder = None
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
    _logger.addHandler(handler)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False
    _folder = folder
    return folder


def folder() -> Path | None:
    return _folder


def _line(message, fields):
    extra = " ".join(f"{k}={v}" for k, v in fields.items() if v not in (None, "", [], {}))
    return f"{message}{' | ' + extra if extra else ''}"


def info(message, **fields):
    try:
        _logger.info(_line(message, fields))
    except Exception:  # noqa: BLE001 - the log never stops Encore
        pass


def warning(message, **fields):
    try:
        _logger.warning(_line(message, fields))
    except Exception:  # noqa: BLE001
        pass


def error(message, detail=None, exc=None, **fields):
    """An error; detail: more lines (ComfyUI's trace…); exc: an exception whose trace is written."""
    try:
        text = _line(message, fields)
        if detail:
            text += "\n" + "\n".join("    " + line for line in str(detail).rstrip().splitlines())
        if exc is not None:
            trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
            text += "\n" + "\n".join("    " + line for line in trace.splitlines())
        _logger.error(text)
    except Exception:  # noqa: BLE001
        pass


def read(limit=MAX_BYTES * 2) -> str:
    """The end of the log (the current file, after the one before when it is short)."""
    if _folder is None:
        return ""
    for handler in _logger.handlers:
        try:
            handler.flush()
        except Exception:  # noqa: BLE001
            pass
    parts = []
    for name in (f"{FILE}.1", FILE):
        try:
            parts.append((_folder / name).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    text = "".join(parts)
    return text[-limit:]
