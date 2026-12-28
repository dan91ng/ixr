"""Logging to stderr (journald). Every finished line is masked, tracebacks included (spec 8.5)."""
import logging
import re
import sys

_MASKS = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"vmess://\S+", re.I), "vmess://<hidden>"),
    (re.compile(r"\b(?:bot)?[0-9]{5,20}:[A-Za-z0-9_-]{20,}"), "<bot>"),
    (re.compile(r"\b[0-9a-f]{64}\b", re.I), "<token>"),
    (re.compile(r"""((?:token|password|passwd|secret|csrf)["']?\s*[=:]\s*["']?)[^\s"'&,;)}]+""", re.I), r"\1<hidden>"),
]


def mask(text: str) -> str:
    for pattern, repl in _MASKS:
        text = pattern.sub(repl, text)
    return text


class MaskingFormatter(logging.Formatter):
    def format(self, record):
        return mask(super().format(record))


def setup(level: str) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(MaskingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "alembic"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("alembic").setLevel(logging.WARNING)
