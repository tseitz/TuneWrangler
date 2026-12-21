"""What a failed track leaves behind for the nightly diagnosis (scripts/diagnose.ts).

One folder per track under logs/soundcloud_dl/evidence/. It leaves this machine, so every text
file is redacted. Screenshots can't be: they may show the bot's email address.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit

from soundcloud_dl.config import get_debug_dir, get_evidence_dir, get_runs_dir

if TYPE_CHECKING:
    from collections.abc import Generator

    from soundcloud_dl.playlist import TrackItem

logger = logging.getLogger("soundcloud_dl.evidence")

VERSION = 1
_MAX_TEXT_CHARS = 400_000
#: Longer than any pattern below matches, so a secret the size limit cut in half goes too.
_CUT_EDGE_CHARS = 10_000
_MAX_SCREENSHOTS = 6
_MIN_PRIVATE_CHARS = 4

_PRIVATE_ENV_RE = re.compile(
    r"^(TUNEWRANGLER_SC|SOUNDCLOUD|TYPESAFE|YOUTUBE)_.*"
    r"(TOKEN|SECRET|PASSWORD|KEY|EMAIL|PHONE|PROXY|USER|USERNAME|NAME|CLIENT_ID)$"
)
_PATTERNS = (
    # Every run here is bounded: gate pages choose this text, and an open-ended one takes hours.
    re.compile(
        r"(?<![\w.+-])[\w.+-]{1,64}(?:@|%40|&#64;|&#x40;|\\u"
        r"0040)"
        r"[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}"
    ),
    re.compile(r"\b(?:OAuth|Bearer)\s+[\w.~+/=-]{8,}", re.IGNORECASE),
    re.compile(
        r"(?<![\w-])[\w-]{0,40}(?:token|secret|signature|session|sessionid|password"
        r"|csrf|xsrf|nonce|auth|api[_-]?key)"
        r"\\?[\"']?\s{0,4}[=:]\s{0,4}\\?[\"']?[^&\s\"'<>\\]{6,}",
        re.IGNORECASE,
    ),
    re.compile(r"(?<=[?&#;])(?:code|state|sig|sid)=[^&\s\"'<>]{6,}", re.IGNORECASE),
    re.compile(r"\b(?:set-)?cookie\s{0,4}[=:][^\n]{1,4000}", re.IGNORECASE),
    re.compile(r"(?<![\w-])eyJ[\w-]{10,4000}\.[\w-]{1,4000}\.[\w-]{0,1000}"),
)
_REDACTED = "[redacted]"
# Quoted parts apart, since a ">" inside one doesn't end the tag.
_TAG_RE = re.compile(
    r"<(?:input|meta)\b(?:[^<>\"']{1,500}+|\"[^\"]{0,2000}\"|'[^']{0,2000}'){0,60}+>", re.IGNORECASE
)
_SECRET_INPUT_RE = re.compile(
    r"token|csrf|xsrf|auth|session|nonce|password|secret|api[_-]?key", re.IGNORECASE
)
_VALUE_RE = re.compile(
    r"(\b(?:value|content)\s{0,4}=\s{0,4})(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE
)


@lru_cache(maxsize=1)
def code_version() -> str:
    """Changes whenever the downloader's own code does."""
    root = Path(__file__).parent
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.suffix in {".py", ".yaml", ".yml"}):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def _private_values() -> list[str]:
    values = {
        v.strip()
        for k, v in os.environ.items()
        if _PRIVATE_ENV_RE.match(k) and len(v.strip()) >= _MIN_PRIVATE_CHARS
    }
    return sorted(values, key=str.__len__, reverse=True)


def _phone_pattern() -> re.Pattern[str] | None:
    digits = re.sub(r"\D", "", os.environ.get("TUNEWRANGLER_SC_PHONE", ""))[-10:]
    return re.compile(r"\D{0,3}".join(digits)) if digits else None


def _forms(value: str) -> set[str]:
    """How a value may be spelled in a URL or a page."""
    at_signs = ("&#64;", r"\u" "0040")
    return {
        value,
        quote(value),
        quote(value, safe=""),
        escape(value),
        json.dumps(value)[1:-1],
        *(value.replace("@", at) for at in at_signs),
    }


def _blank_secret_tag(tag: re.Match[str]) -> str:
    if not _SECRET_INPUT_RE.search(tag[0]):
        return tag[0]
    return _VALUE_RE.sub(rf'\1"{_REDACTED}"', tag[0])


def redact(text: str) -> str:
    for value in _private_values():
        for form in _forms(value):
            text = re.sub(re.escape(form), _REDACTED, text, flags=re.IGNORECASE)
    text = _TAG_RE.sub(_blank_secret_tag, text)
    phone = _phone_pattern()
    for pattern in (*_PATTERNS, *((phone,) if phone else ())):
        text = pattern.sub(_REDACTED, text)
    return text


@dataclass
class TrackLog:
    started: float = field(default_factory=time.time)
    lines: list[str] = field(default_factory=list)

    def text(self) -> str:
        return "\n".join(self.lines)


class _Collector(logging.Handler):
    def __init__(self, into: TrackLog) -> None:
        super().__init__(logging.DEBUG)
        self._into = into
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        self._into.lines.append(self.format(record))


@contextmanager
def capture() -> Generator[TrackLog]:
    """Everything the downloader logs inside the block, DEBUG included: the page snapshots and
    the judgment model's choices are logged only there."""
    log = TrackLog()
    package = logging.getLogger("soundcloud_dl")
    handler = _Collector(log)
    level = package.level
    package.addHandler(handler)
    package.setLevel(logging.DEBUG)
    try:
        yield log
    finally:
        package.setLevel(level)
        package.removeHandler(handler)


def _folder_name(url: str) -> str:
    parts = urlsplit(url)
    slug = re.sub(r"[^\w-]+", "-", parts.path.strip("/"))[:80] or "track"
    key = f"{parts.netloc}{parts.path}".rstrip("/")
    return f"{slug}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"


def _write_text(dest: Path, text: str) -> None:
    # Page text can hold half a surrogate pair, which strict UTF-8 refuses.
    dest.write_text(text, encoding="utf-8", errors="replace")


def _copy_text(src: Path, dest: Path) -> None:
    text = src.read_text(encoding="utf-8", errors="replace")
    cut = len(text) > _MAX_TEXT_CHARS
    clean = redact(text[:_MAX_TEXT_CHARS])
    _write_text(dest, clean[:-_CUT_EDGE_CHARS] if cut else clean)


def _copy_run(run: Path, dest: Path) -> None:
    dest.mkdir()
    result = run / "result.json"
    if result.exists():
        _copy_text(result, dest / result.name)
    shots = sorted(run.glob("*.png"), key=lambda p: p.stat().st_mtime)
    for shot in shots[-_MAX_SCREENSHOTS:]:
        shutil.copyfile(shot, dest / shot.name)


def _write(track: TrackItem, failure: dict[str, object], log: TrackLog, dest: Path) -> None:
    dest.mkdir(parents=True)
    # The end of the log is where the track failed.
    text = log.text()
    clean = redact(text[-_MAX_TEXT_CHARS:])
    _write_text(
        dest / "track.log", clean[_CUT_EDGE_CHARS:] if len(text) > _MAX_TEXT_CHARS else clean
    )
    for path in get_debug_dir().iterdir():
        if path.stat().st_mtime < log.started:
            continue
        if path.suffix == ".html":
            _copy_text(path, dest / "page.html")
        elif path.suffix == ".png":
            shutil.copyfile(path, dest / "page.png")
    for run in get_runs_dir().iterdir():
        if run.is_dir() and run.stat().st_mtime >= log.started:
            _copy_run(run, dest / f"run-{run.name}")
    if track.description:
        _write_text(dest / "description.txt", redact(track.description))
    _write_text(dest / "failure.json", json.dumps(failure, indent=2, ensure_ascii=False))


def collect(  # noqa: PLR0913
    track: TrackItem, state: str, reason: str, *, link: str, attempts: int, log: TrackLog
) -> None:
    """Replace this track's evidence folder. Logs and returns on failure: losing the evidence
    must not cost the batch its remaining tracks."""
    failure: dict[str, object] = {
        "version": VERSION,
        "url": track.url,
        "title": redact(track.title or ""),
        "state": state,
        "reason": redact(reason),
        "link": link,
        "attempts": attempts,
        "code": code_version(),
        "failed_at": datetime.now(UTC).isoformat(),
    }
    dest = get_evidence_dir() / _folder_name(track.url)
    staging = dest.with_name(f".{dest.name}.tmp")
    try:
        shutil.rmtree(staging, ignore_errors=True)
        _write(track, failure, log, staging)
        shutil.rmtree(dest, ignore_errors=True)
        staging.replace(dest)
    except (OSError, ValueError):
        logger.exception("Could not save the evidence for %s", track.url)
        shutil.rmtree(staging, ignore_errors=True)
