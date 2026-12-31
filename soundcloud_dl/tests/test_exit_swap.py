"""A proxy exit that can't reach a gate is swapped for another, before anything is spent."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import Error as PlaywrightError

from soundcloud_dl import main
from soundcloud_dl.playlist import TrackItem

GATE = "https://gate.io/f/1"
TRACK = TrackItem(url="https://soundcloud.com/a/b", title="A - B", purchase_url=GATE)
TUNNEL = PlaywrightError("Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at https://gate.io/")


@pytest.fixture
def batch(monkeypatch):
    """A batch whose Chromes each open pages that go to `gotos`' next answer."""
    log: list[str] = []
    gotos: list[Exception | None] = []

    async def goto(url, **_):
        log.append(f"goto {url}")
        if gotos and (error := gotos.pop(0)):
            raise error

    def browser(**_):
        page = MagicMock(goto=goto, close=AsyncMock(), url=GATE)
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(
            side_effect=lambda *_: (
                log.append("open") or MagicMock(new_page=AsyncMock(return_value=page), pages=[])
            )
        )
        cm.__aexit__ = AsyncMock(side_effect=lambda *_: log.append("detach"))
        return cm

    async def act(*_a, **_k):
        log.append("actions")

    class Gate:
        def __init__(self, **_):
            self.downloaded = True

        async def run(self, _page):
            log.append("gate")
            return {}

    recorded: list[tuple[str, str]] = []
    monkeypatch.setattr(main, "attached_browser", browser)
    monkeypatch.setattr(main, "close_browser", lambda: log.append("close"))
    monkeypatch.setattr(main, "CHROME_PROXY_AUTH", ("user-{session}", "pw"))
    monkeypatch.setattr(main, "_ensure_logged_in", AsyncMock())
    monkeypatch.setattr(main, "validate_phase2_config", lambda: None)
    monkeypatch.setattr(main.pending_follows, "sweep", AsyncMock())
    monkeypatch.setattr(main, "do_soundcloud_actions", act)
    monkeypatch.setattr(main, "release_follows_taken", AsyncMock())
    monkeypatch.setattr(main, "keep_one_comment", AsyncMock())
    monkeypatch.setattr(main, "judge_track_filename", AsyncMock(return_value="A - B"))
    monkeypatch.setattr(main, "_save_debug_artifacts", AsyncMock())
    monkeypatch.setattr(main, "_keep_evidence", lambda *_: None)
    monkeypatch.setattr(main, "get_handler_for_url", lambda _u: Gate)
    monkeypatch.setattr(main, "DOWNLOAD_DIR", None)
    monkeypatch.setattr(
        main, "record_state", lambda _p, _u, s, *, reason, **_: recorded.append((s, reason))
    )
    return log, gotos, recorded


async def _run(*, sc_actions: bool = True) -> None:
    await main._run_phase2("https://soundcloud.com/u/sets/p", [TRACK], sc_actions=sc_actions)


@pytest.mark.asyncio
async def test_a_bad_exit_is_swapped_before_any_soundcloud_action(batch):
    log, gotos, recorded = batch
    gotos.append(TUNNEL)
    await _run()
    robots = "goto https://gate.io/robots.txt"
    restart = ["detach", "close", "open"]
    assert log == ["open", robots, *restart, robots, "actions", f"goto {GATE}", "gate", "detach"]
    assert recorded == [("done", "")]


@pytest.mark.asyncio
async def test_an_exit_that_fails_on_the_gate_itself_is_swapped_too(batch):
    log, gotos, recorded = batch
    gotos.append(TUNNEL)
    await _run(sc_actions=False)
    assert log.count("open") == 2
    assert recorded == [("done", "")]


@pytest.mark.asyncio
async def test_a_gate_no_exit_reaches_fails_after_two_swaps(batch):
    log, gotos, recorded = batch
    gotos.extend([TUNNEL] * 10)
    await _run()
    assert log.count("open") == 3
    assert "actions" not in log
    assert recorded == [("failed", "the proxy's exit IP can't reach gate.io (3 exits tried)")]


@pytest.mark.asyncio
async def test_other_trouble_with_the_check_leaves_it_to_the_gate(batch):
    log, gotos, recorded = batch
    gotos.append(PlaywrightError("Page.goto: Timeout 30000ms exceeded."))
    await _run()
    assert log.count("open") == 1
    assert recorded == [("done", "")]


@pytest.mark.asyncio
async def test_a_new_exit_that_cannot_open_soundcloud_is_swapped_again(batch, monkeypatch):
    log, gotos, recorded = batch
    monkeypatch.setattr(main, "_ensure_logged_in", AsyncMock(side_effect=[None, TUNNEL, None]))
    gotos.append(TUNNEL)
    await _run()
    assert log.count("open") == 3
    assert recorded == [("done", "")]


@pytest.mark.asyncio
async def test_no_exit_that_opens_soundcloud_stops_the_batch_and_records_nothing(
    batch, monkeypatch
):
    log, gotos, recorded = batch
    monkeypatch.setattr(main, "_ensure_logged_in", AsyncMock(side_effect=[None, TUNNEL, TUNNEL]))
    gotos.append(TUNNEL)
    await _run()
    assert log.count("open") == 3
    assert recorded == []


@pytest.mark.asyncio
async def test_a_tunnel_failure_after_the_actions_does_not_repeat_them(batch):
    log, gotos, recorded = batch
    gotos.extend([None, TUNNEL])
    await _run()
    assert log.count("actions") == 1
    assert log.count("open") == 1
    assert recorded[0][0] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("auth", [None, ("fixed-user", "pw")])
async def test_without_a_new_exit_to_get_chrome_is_not_restarted(batch, monkeypatch, auth):
    log, gotos, recorded = batch
    monkeypatch.setattr(main, "CHROME_PROXY_AUTH", auth)
    gotos.append(TUNNEL)
    await _run()
    assert log.count("open") == 1
    assert recorded[0][0] == "failed"
