"""droploud signs itself back in through SoundCloud, and approves only its own grant."""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from soundcloud_dl.gate_handlers import droploud_session
from soundcloud_dl.gate_handlers.droploud_session import (
    DROPLOUD_CLIENT_ID,
    ensure_droploud_session,
    is_droploud_grant,
    is_droploud_url,
)
from soundcloud_dl.gate_handlers.jev import DroploudHandler
from soundcloud_dl.gate_handlers.login_wall import LoginWallEncountered

CALLBACK = "https://api.droploud.com/api/soundcloud/callback"
GRANT = (
    "https://secure.soundcloud.com/authorize?client_id="
    f"{DROPLOUD_CLIENT_ID}&redirect_uri={CALLBACK}&state=SECRETSTATE"
)


@pytest.fixture(autouse=True)
def _fresh_run(monkeypatch):
    monkeypatch.setitem(droploud_session._state, "gave_up", "")
    monkeypatch.setitem(droploud_session._state, "failures", 0)
    monkeypatch.setattr(droploud_session, "_SESSION_WAIT_S", 0.05)
    monkeypatch.setattr(droploud_session, "_SESSION_POLL_S", 0.01)


class _PopupInfo:
    def __init__(self, popup):
        self._popup = popup

    @property
    def value(self):
        async def _get():
            return self._popup

        return _get()


class _ExpectPopup:
    def __init__(self, popup):
        self.info = _PopupInfo(popup)

    async def __aenter__(self):
        return self.info

    async def __aexit__(self, *_):
        return False


def _page(url="about:blank", *, allow=None, password=None):
    page = MagicMock()
    page.url = url
    page.is_closed = MagicMock(return_value=False)
    page.close = AsyncMock()
    page.goto = AsyncMock()
    page.click = AsyncMock()
    page.wait_for_url = AsyncMock()
    page.wait_for_selector = AsyncMock()

    async def query(selector):
        return password if "password" in selector else allow

    page.query_selector = AsyncMock(side_effect=query)
    return page


def _context(statuses, popup, events=None):
    """A context whose /users/me answers `statuses` in turn, the last one repeating."""
    events = events if events is not None else []
    remaining = list(statuses)

    async def get(url, **_):
        assert url == droploud_session.SESSION_URL
        events.append("me")
        return MagicMock(status=remaining.pop(0) if len(remaining) > 1 else remaining[0])

    context = MagicMock()
    context.request.get = AsyncMock(side_effect=get)
    login = _page(droploud_session.LOGIN_URL)
    login.expect_popup = MagicMock(return_value=_ExpectPopup(popup))
    login.close = AsyncMock(side_effect=lambda: events.append("close login"))
    popup.close = AsyncMock(side_effect=lambda: events.append("close popup"))
    context.new_page = AsyncMock(return_value=login)
    return context, login


def _allow():
    button = MagicMock()
    button.click = AsyncMock()
    return button


@pytest.mark.asyncio
async def test_a_signed_in_bot_opens_nothing():
    context, _ = _context([200], _page())
    assert await ensure_droploud_session(context, "droploud_jev") is False
    context.new_page.assert_not_called()


@pytest.mark.parametrize("status", [500, 403])
@pytest.mark.asyncio
async def test_only_a_401_starts_a_sign_in(status):
    context, _ = _context([status], _page())
    assert await ensure_droploud_session(context, "droploud_jev") is False
    context.new_page.assert_not_called()


@pytest.mark.asyncio
async def test_a_network_error_runs_the_gate_as_is():
    context, _ = _context([200], _page())
    context.request.get = AsyncMock(side_effect=OSError("offline"))
    assert await ensure_droploud_session(context, "droploud_jev") is False
    context.new_page.assert_not_called()


@pytest.mark.asyncio
async def test_signed_out_approves_droploud_grant_and_closes_after_session_returns():
    allow = _allow()
    events: list[str] = []
    popup = _page(GRANT, allow=allow)
    context, login = _context([401, 401, 200], popup, events)

    assert await ensure_droploud_session(context, "droploud_jev") is True

    login.click.assert_awaited_once()
    assert login.click.await_args.args[0] == "button.dlau-sc"
    allow.click.assert_awaited_once()
    assert events == ["me", "me", "me", "close popup", "close login"]


@pytest.mark.asyncio
async def test_a_grant_given_before_needs_no_allow():
    """SoundCloud skips the consent screen for a client it already trusts, and the popup
    can close itself on the way back."""
    popup = _page(CALLBACK)
    popup.is_closed = MagicMock(return_value=True)
    context, _ = _context([401, 200], popup)
    assert await ensure_droploud_session(context, "droploud_jev") is True


@pytest.mark.parametrize(
    "redirect",
    [
        "https://api.droploud.com.evil.example/api/soundcloud/callback",
        "https://api.droploud.com@evil.example/api/soundcloud/callback",
        "https://evil.example/cb?next=api.droploud.com",
        "http://api.droploud.com/api/soundcloud/callback",
        "https://droploud.com/api/soundcloud/callback",
    ],
)
def test_a_look_alike_callback_is_not_droploud(redirect):
    url = f"https://secure.soundcloud.com/authorize?client_id={DROPLOUD_CLIENT_ID}&redirect_uri={redirect}"
    assert is_droploud_grant(url) is False


@pytest.mark.parametrize(
    "url",
    [
        f"https://secure.soundcloud.com/authorize?client_id={DROPLOUD_CLIENT_ID}",
        f"https://secure.soundcloud.com/authorize?client_id={DROPLOUD_CLIENT_ID}"
        f"&redirect_uri={CALLBACK}&redirect_uri=https://evil.example/cb",
        f"https://secure.soundcloud.com/authorize?client_id=someone-else&redirect_uri={CALLBACK}",
        f"https://evil.example/authorize?client_id={DROPLOUD_CLIENT_ID}&redirect_uri={CALLBACK}",
    ],
)
def test_anything_but_droploud_own_grant_is_refused(url):
    assert is_droploud_grant(url) is False


def test_droploud_own_grant_is_recognised():
    assert is_droploud_grant(GRANT) is True


@pytest.mark.asyncio
async def test_another_clients_grant_is_not_approved():
    allow = _allow()
    other = GRANT.replace(DROPLOUD_CLIENT_ID, "someone-else")
    context, _ = _context([401], _page(other, allow=allow))
    with pytest.raises(LoginWallEncountered, match="droploud is signed out"):
        await ensure_droploud_session(context, "droploud_jev")
    allow.click.assert_not_called()


@pytest.mark.asyncio
async def test_a_sign_in_form_is_never_typed_into():
    allow = _allow()
    popup = _page(GRANT, allow=allow, password=MagicMock())
    context, _ = _context([401], popup)
    with pytest.raises(LoginWallEncountered, match="so is SoundCloud"):
        await ensure_droploud_session(context, "droploud_jev")
    allow.click.assert_not_called()


@pytest.mark.asyncio
async def test_a_soundcloud_sign_in_page_says_soundcloud_is_signed_out():
    context, _ = _context([401], _page("https://secure.soundcloud.com/signin?state=x"))
    with pytest.raises(LoginWallEncountered, match="so is SoundCloud"):
        await ensure_droploud_session(context, "droploud_jev")


@pytest.mark.asyncio
async def test_still_signed_out_after_allow_is_a_login_wall_and_pages_close():
    popup = _page(GRANT, allow=_allow())
    context, login = _context([401], popup)
    with pytest.raises(LoginWallEncountered) as err:
        await ensure_droploud_session(context, "droploud_jev")
    assert err.value.url == droploud_session.LOGIN_URL
    popup.close.assert_awaited_once()
    login.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failure_mid_flow_logs_no_query(caplog):
    popup = _page(GRANT, allow=_allow())
    popup.wait_for_url = AsyncMock(side_effect=TimeoutError(GRANT))
    context, _ = _context([401], popup)
    with caplog.at_level(logging.INFO), pytest.raises(LoginWallEncountered):
        await ensure_droploud_session(context, "droploud_jev")
    assert "secure.soundcloud.com/authorize" in caplog.text
    assert "SECRETSTATE" not in caplog.text


@pytest.mark.asyncio
async def test_after_two_failures_later_gates_skip_the_attempt():
    context, _ = _context([401], _page(GRANT, allow=_allow()))
    for _ in range(2):
        with pytest.raises(LoginWallEncountered):
            await ensure_droploud_session(context, "droploud_jev")
    assert context.new_page.await_count == 2
    context.request.get.reset_mock()
    context.new_page.reset_mock()
    with pytest.raises(LoginWallEncountered):
        await ensure_droploud_session(context, "droploud_jev")
    context.request.get.assert_not_called()
    context.new_page.assert_not_called()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://droploud.com/gate/abc", True),
        ("https://www.droploud.com/track/abc", True),
        ("https://droploud.com.evil.example/gate", False),
        ("https://hypeddit.com/x?ref=droploud.com", False),
    ],
)
def test_is_droploud_url(url, expected):
    assert is_droploud_url(url) is expected


def _handler():
    return DroploudHandler(
        template_vars={}, action_delay_min_ms=0, action_delay_max_ms=0, type_delay_ms=0
    )


@pytest.mark.asyncio
async def test_droploud_handler_reloads_the_gate_after_signing_in():
    page = _page("https://droploud.com/track/abc")
    page.reload = AsyncMock()
    calls: list[str] = []
    page.reload.side_effect = lambda **_: calls.append("reload")
    with (
        patch.object(droploud_session, "ensure_droploud_session", AsyncMock(return_value=True)),
        patch(
            "soundcloud_dl.gate_handlers.judgment.JudgmentGateHandler.run",
            AsyncMock(side_effect=lambda *_: calls.append("gate") or {}),
        ),
    ):
        await _handler().run(page)
    assert calls == ["reload", "gate"]


@pytest.mark.asyncio
async def test_droploud_handler_does_not_run_a_gate_it_cannot_sign_in_to():
    page = _page("https://droploud.com/track/abc")
    gate = AsyncMock(return_value={})
    wall = LoginWallEncountered("u", "droploud is signed out", "droploud_jev")
    with (
        patch.object(droploud_session, "ensure_droploud_session", AsyncMock(side_effect=wall)),
        patch("soundcloud_dl.gate_handlers.judgment.JudgmentGateHandler.run", gate),
        pytest.raises(LoginWallEncountered),
    ):
        await _handler().run(page)
    gate.assert_not_called()


@pytest.mark.asyncio
async def test_soundcloud_signed_out_gives_up_at_once():
    context, _ = _context([401], _page("https://secure.soundcloud.com/signin"))
    with pytest.raises(LoginWallEncountered):
        await ensure_droploud_session(context, "droploud_jev")
    context.new_page.reset_mock()
    with pytest.raises(LoginWallEncountered, match="so is SoundCloud"):
        await ensure_droploud_session(context, "droploud_jev")
    context.new_page.assert_not_called()


@pytest.mark.asyncio
async def test_a_cookie_banner_accept_is_not_allow():
    """SoundCloud's own banner can sit ahead of Allow; its Accept grants nothing."""
    allow, banner = _allow(), _allow()
    popup = _page(GRANT)

    async def query(selector):
        if "password" in selector:
            return None
        return banner if "Accept" in selector else allow

    popup.query_selector = AsyncMock(side_effect=query)
    context, _ = _context([401, 200], popup)
    assert await ensure_droploud_session(context, "droploud_jev") is True
    allow.click.assert_awaited_once()
    banner.click.assert_not_called()


@pytest.mark.asyncio
async def test_a_non_droploud_page_never_starts_a_sign_in():
    """Routing is a substring match on the buy link, so an uploader's own URL can carry
    'droploud.com' in its query."""
    page = _page("https://evil.example/?ref=droploud.com")
    ensure = AsyncMock(return_value=True)
    with patch.object(droploud_session, "ensure_droploud_session", ensure):
        await droploud_session.signed_in_before_gate(page, "droploud_jev")
    ensure.assert_not_called()
