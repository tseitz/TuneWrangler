"""What a failed track leaves for the nightly diagnosis, and that nothing private goes with it."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from soundcloud_dl import evidence, main, resume
from soundcloud_dl.playlist import TrackItem

if TYPE_CHECKING:
    from pathlib import Path

TRACK = TrackItem(url="https://soundcloud.com/u/song", title="Song", description="get it: x.co")


@pytest.fixture
def folders(tmp_path: Path, monkeypatch):
    runs, debug = tmp_path / "runs", tmp_path / "debug"
    runs.mkdir()
    debug.mkdir()
    (tmp_path / "evidence").mkdir()
    monkeypatch.setattr(evidence, "get_evidence_dir", lambda: tmp_path / "evidence")
    monkeypatch.setattr(evidence, "get_runs_dir", lambda: runs)
    monkeypatch.setattr(evidence, "get_debug_dir", lambda: debug)
    return tmp_path


def _collect(log: evidence.TrackLog, reason: str = "stuck") -> None:
    evidence.collect(
        TRACK, "manual_review", reason, link="https://gate.example/x", attempts=2, log=log
    )


def _only_folder(folders: Path) -> Path:
    (found,) = (folders / "evidence").iterdir()
    return found


def test_it_takes_this_tracks_run_and_page_but_not_an_earlier_ones(folders: Path) -> None:
    old = folders / "runs" / "gate-old"
    old.mkdir()
    (folders / "debug" / "Old.html").write_text("old page")
    for path in (old, folders / "debug" / "Old.html"):
        os.utime(path, (1, 1))
    with evidence.capture() as log:
        logging.getLogger("soundcloud_dl.gate").debug("chose: Follow")
        new = folders / "runs" / "gate-new"
        new.mkdir()
        (new / "result.json").write_text('{"terminal": "incomplete"}')
        for i in range(9):
            (new / f"turn-{i}.png").write_bytes(b"png")
        (folders / "debug" / "Song.html").write_text("<p>new page</p>")

    _collect(log)

    folder = _only_folder(folders)
    assert "chose: Follow" in (folder / "track.log").read_text()
    assert (folder / "page.html").read_text() == "<p>new page</p>"
    assert [p.name for p in folder.glob("run-*")] == ["run-gate-new"]
    assert len(list((folder / "run-gate-new").glob("*.png"))) == evidence._MAX_SCREENSHOTS
    failure = json.loads((folder / "failure.json").read_text())
    assert failure["url"] == TRACK.url
    assert failure["link"] == "https://gate.example/x"
    assert failure["attempts"] == 2


def test_a_second_failure_replaces_the_first(folders: Path) -> None:
    _collect(evidence.TrackLog(), "first")
    _collect(evidence.TrackLog(), "second")
    assert json.loads((_only_folder(folders) / "failure.json").read_text())["reason"] == "second"


def test_capture_puts_the_log_level_back() -> None:
    package = logging.getLogger("soundcloud_dl")
    before = package.level, list(package.handlers)
    with pytest.raises(ValueError, match="boom"), evidence.capture():
        raise ValueError("boom")  # noqa: EM101, TRY003
    assert (package.level, list(package.handlers)) == before


@pytest.mark.parametrize(
    "secret",
    [
        "bot.address@example.com",
        "proxy-pass-123",
        "(612) 555-0199",
        "OAuth 2-123456-7890-abcdefgh",
        "https://gate.example/cb?code=xxxxxxxxxxxx",
        '"access_token": "xxxxxxxxxxxx"',
        "Bot Persona",
        "bot%40example.com",
        "bot&#64;example.com",
        r'{\"access_token\":\"xxxxxxxxxxxx\"}',
        '"sessionToken":"xxxxxxxxxxxx"',
        "https://cdn.example/f?X-Amz-Signature=xxxxxxxxxxxx",
        '<input type="hidden" name="csrf" value="xxxxxxxxxxxx">',
        "Set-Cookie: sid=xxxxxxxxxxxx; Path=/",
        r"bot\u" "0040example.com",
        '<meta name="csrf-token" content="xxxxxxxxxxxx">',
        '<input title="a > b" name="csrf" value="xxxxxxxxxxxx">',
        '<input value="xxxxxxxxxxxx" data-x="1" id="auth_nonce">',
        '{"csrf":"xxxxxxxxxxxx"}',
        "api_key = xxxxxxxxxxxx",
        "x-eyJxxxxxxxxxxxx.xxxxxx.xxxxxx",
        f"eyJ{'x' * 5000}.{'x' * 5000}.{'x' * 5000}",
    ],
)
def test_private_values_are_redacted_everywhere(folders: Path, monkeypatch, secret: str) -> None:
    monkeypatch.setenv("TUNEWRANGLER_SC_PROXY_PASSWORD", "proxy-pass-123")
    monkeypatch.setenv("TUNEWRANGLER_SC_PHONE", "+16125550199")
    monkeypatch.setenv("TUNEWRANGLER_SC_NAME", "Bot Persona")
    with evidence.capture() as log:
        logging.getLogger("soundcloud_dl.gate").info("typed %s here", secret)
        (folders / "debug" / "Song.html").write_text(f"<p>{secret}</p>")
    _collect(log, f"stuck on {secret}")

    folder = _only_folder(folders)
    core = "xxxxxxxxxxxx" if "xxxxxxxxxxxx" in secret else secret
    for name in ("track.log", "page.html", "failure.json"):
        text = (folder / name).read_text()
        assert core not in text, name
        assert "[redacted]" in text, name


def test_a_hostile_page_cannot_stall_redaction() -> None:
    started = time.monotonic()
    for text in ("a" * 400_000, "a-" * 200_000, "<input " * 60_000, "token" * 80_000, "-eyJ" * 100_000, '<input "' * 50_000):
        evidence.redact(text)
    assert time.monotonic() - started < 5


def test_a_secret_cut_in_half_by_the_size_limit_is_dropped(folders: Path, monkeypatch) -> None:
    monkeypatch.setenv("TUNEWRANGLER_SC_PROXY_PASSWORD", "proxy-pass-123")
    half = evidence._MAX_TEXT_CHARS - 7
    page = "." * half + "proxy-pass-123" + "." * 50
    with evidence.capture() as log:
        (folders / "debug" / "Song.html").write_text(page)
    log.lines.append(page[::-1].replace("321-ssap-yxorp", "proxy-pass-123"))
    _collect(log)

    folder = _only_folder(folders)
    assert "proxy-p" not in (folder / "page.html").read_text()
    assert "ass-123" not in (folder / "track.log").read_text()


def test_half_a_surrogate_pair_does_not_stop_the_batch(folders: Path) -> None:
    log = evidence.TrackLog(lines=[f"page said {chr(0xD83D)}"])
    _collect(log, chr(0xD83D))
    assert (_only_folder(folders) / "failure.json").exists()


def test_an_outcome_named_state_survives_redaction() -> None:
    text = '{"state": "manual_review", "code": "0123456789abcdef"}'
    assert evidence.redact(text) == text


def test_evidence_that_cannot_be_written_does_not_raise(folders: Path, monkeypatch) -> None:
    def full(*_a: object) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(evidence, "_write", full)
    _collect(evidence.TrackLog())
    assert list((folders / "evidence").iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("state", "kept"), [("manual_review", 1), ("done", 0), ("unsupported", 0)])
async def test_only_a_track_needing_attention_leaves_evidence(
    folders: Path, monkeypatch, state: str, kept: int
) -> None:
    async def fake_process(_ctx, _track, **_kw):
        logging.getLogger("soundcloud_dl.gate").debug("only in the evidence")
        return main.TrackOutcome(state, "why")

    monkeypatch.setattr(main, "_process_track", fake_process)
    monkeypatch.setattr(main, "validate_phase2_config", lambda: None)
    monkeypatch.setattr(main, "_ensure_logged_in", AsyncMock())
    monkeypatch.setattr(resume, "get_processed_file", lambda: folders / "processed.json")
    with patch.object(main, "attached_browser") as attach:
        attach.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
        attach.return_value.__aexit__ = AsyncMock(return_value=False)
        await main._run_phase2("https://soundcloud.com/u/sets/p", [TRACK])

    found = list((folders / "evidence").iterdir())
    assert len(found) == kept
    if found:
        assert "only in the evidence" in (found[0] / "track.log").read_text()
        assert json.loads((found[0] / "failure.json").read_text())["attempts"] == 1
