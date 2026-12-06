"""Sign the bot back in to droploud through SoundCloud when its session has expired.

The one exception to login_wall's rule that a login is never attempted: no password is
involved. droploud's only sign-in here is "Continue with SoundCloud", the bot is already
signed in to SoundCloud, and the grant was approved once by hand. A signed-out droploud
does not say so on the gate; its follow step just never completes, and the run ends as
stuck.
"""

from __future__ import annotations

import asyncio
import logging
import time
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from soundcloud_dl.gate_handlers.login_wall import LoginWallEncountered
from soundcloud_dl.gate_handlers.oauth_consent import is_consent_url, looks_like_consent
from soundcloud_dl.gate_handlers.oauth_popup import host_is, host_of

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page

logger = logging.getLogger("soundcloud_dl.gate_handlers.droploud_session")

SESSION_URL = "https://api.droploud.com/api/users/me"
LOGIN_URL = "https://droploud.com/auth/login"

# droploud's own SoundCloud app. A consent screen for any other client, or one that returns
# anywhere but droploud's callback, is not this sign-in and is never approved.
DROPLOUD_CLIENT_ID = "JDo1wTXw41y4VCQcDRpA1cffQv55K9ea"
_CALLBACK_HOST = "api.droploud.com"

_SIGN_IN_BUTTON = "button.dlau-sc"
# Not oauth_consent's _ALLOW: its Accept/Agree also match a cookie banner ahead of Allow.
_ALLOW = "button:has-text('Allow'), button:has-text('Authorize')"
_ATTEMPTS = 2
_HTTP_UNAUTHORIZED = 401
_HTTP_OK = 200
_PAGE_TIMEOUT_MS = 30_000
_POPUP_TIMEOUT_MS = 15_000
_SESSION_WAIT_S = 30.0
_SESSION_POLL_S = 1.0

_SIGNED_OUT = "droploud is signed out — sign in at " + LOGIN_URL
_SC_SIGNED_OUT = (
    "droploud is signed out, and so is SoundCloud — run `deno task py --login`, "
    "then sign in at " + LOGIN_URL
)


@dataclass
class _RunState:
    gave_up: str = ""
    failures: int = 0


_state = _RunState()


def is_droploud_url(url: str) -> bool:
    return host_is(host_of(url), "droploud.com")


def _where(url: str) -> str:
    """Host and path only. The query of an OAuth URL carries its state and, on the way
    back, the one-time code."""
    parts = urllib.parse.urlparse(url)
    return f"{parts.hostname or ''}{parts.path}"


def is_droploud_grant(url: str) -> bool:
    if not is_consent_url(url):
        return False
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    redirects = query.get("redirect_uri", [])
    if query.get("client_id") != [DROPLOUD_CLIENT_ID] or len(redirects) != 1:
        return False
    target = urllib.parse.urlparse(redirects[0])
    return target.scheme == "https" and host_of(redirects[0]) == _CALLBACK_HOST


async def _session_status(context: BrowserContext) -> int | None:
    try:
        response = await context.request.get(SESSION_URL, timeout=_PAGE_TIMEOUT_MS)
    except Exception as e:  # noqa: BLE001
        logger.warning("droploud session check failed (%s); running the gate as is", e)
        return None
    return response.status


async def _wait_for_session(context: BrowserContext) -> bool:
    deadline = time.monotonic() + _SESSION_WAIT_S
    while time.monotonic() < deadline:
        if await _session_status(context) == _HTTP_OK:
            return True
        await asyncio.sleep(_SESSION_POLL_S)
    return False


async def _approve(popup: Page, gate_name: str) -> str | None:  # noqa: PLR0911
    """Press Allow on droploud's own grant. Returns the failure reason, or None."""
    try:
        await popup.wait_for_url(lambda u: not u.startswith("about:"), timeout=_POPUP_TIMEOUT_MS)
    except Exception:
        if popup.is_closed():
            return None
        raise
    url = popup.url
    if not is_consent_url(url):
        if host_is(host_of(url), "soundcloud.com"):
            logger.warning("[%s] droploud sign-in reached %s", gate_name, _where(url))
            return _SC_SIGNED_OUT
        logger.warning("[%s] droploud sign-in popup went to %s", gate_name, _where(url))
        return None
    if not is_droploud_grant(url):
        logger.warning("[%s] not droploud's own grant; not approving %s", gate_name, _where(url))
        return _SIGNED_OUT
    if not await looks_like_consent(popup):
        logger.warning("[%s] droploud sign-in reached a sign-in form at %s", gate_name, _where(url))
        return _SC_SIGNED_OUT
    allow = await popup.query_selector(_ALLOW)
    if allow is None or not is_droploud_grant(popup.url):
        return _SIGNED_OUT
    logger.info("[%s] droploud sign-in: approving its SoundCloud grant", gate_name)
    await allow.click()
    return None


async def _sign_in(context: BrowserContext, gate_name: str) -> str | None:
    login = await context.new_page()
    popup: Page | None = None
    reason: str | None = None
    try:
        await login.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=_PAGE_TIMEOUT_MS)
        async with login.expect_popup(timeout=_POPUP_TIMEOUT_MS) as popup_info:
            await login.click(_SIGN_IN_BUTTON, timeout=_POPUP_TIMEOUT_MS)
        popup = await popup_info.value
        reason = await _approve(popup, gate_name)
    except Exception as e:  # noqa: BLE001
        where = _where(popup.url if popup and not popup.is_closed() else login.url)
        logger.warning("[%s] droploud sign-in failed on %s: %s", gate_name, where, type(e).__name__)
    try:
        # Closed only after the session is confirmed: closing the popup early can cancel the
        # callback that sets droploud's cookie.
        if reason is None and await _wait_for_session(context):
            return None
        return reason or _SIGNED_OUT
    finally:
        for page in (popup, login):
            if page is not None and not page.is_closed():
                try:
                    await page.close()
                except Exception:  # noqa: BLE001
                    logger.debug("could not close a droploud sign-in page", exc_info=True)


async def ensure_droploud_session(context: BrowserContext, gate_name: str) -> bool:
    """True when this call signed droploud back in, so a page loaded before it is stale.

    Raises LoginWallEncountered when droploud is signed out and stays that way. Only a 401
    starts a sign-in; any other answer runs the gate as it is.
    """
    if _state.gave_up:
        raise LoginWallEncountered(LOGIN_URL, _state.gave_up, gate_name)
    if await _session_status(context) != _HTTP_UNAUTHORIZED:
        return False
    logger.info("[%s] droploud is signed out; signing in through SoundCloud", gate_name)
    reason = await _sign_in(context, gate_name)
    if reason is not None:
        # A blip gets one more try on a later gate; a reason that will not change does not.
        _state.failures += 1
        if reason != _SIGNED_OUT or _state.failures >= _ATTEMPTS:
            _state.gave_up = reason
        raise LoginWallEncountered(LOGIN_URL, reason, gate_name)
    logger.info("[%s] droploud signed back in", gate_name)
    return True


async def signed_in_before_gate(page: Page, gate_name: str) -> None:
    if is_droploud_url(page.url) and await ensure_droploud_session(page.context, gate_name):
        await page.reload(wait_until="domcontentloaded", timeout=_PAGE_TIMEOUT_MS)
