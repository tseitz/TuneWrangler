"""Interact with a SoundCloud track page to trigger the free download gate."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from playwright.async_api import Error as PlaywrightError

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Frame, Page

from soundcloud_dl.config import get_debug_dir
from soundcloud_dl.gate_handlers import avoid_reason
from soundcloud_dl.playwright_browser import new_page, random_delay

logger = logging.getLogger("soundcloud_dl.soundcloud_page")

# Known gate domains used to validate gate.sc proxy links.
_GATE_DOMAINS = frozenset(
    {
        "hypeddit.com",
        "toneden.io",
        "fanlink.tv",
        "fanlink.to",
        "pumpyoursound.com",
        "droploud.com",
        # InfluencePlanner. ipln.io is the short link printed in track descriptions; it
        # redirects to gate.influenceplanner.com, so both spellings have to be recognised.
        "ipln.io",
        "influenceplanner.com",
        "pl8list.com",
        "gaterush.me",
        "sublair.com",
        "valorizd.app",
        "backstaged.io",
        "followeb.de",
        "laylo.com",
        "mediafire.com",
        # Skipped domain — still extracted so main.py records why a track is skipped
        # instead of falling through to 'manual_review'. _poll_gate_sc_url prefers any
        # other gate over these, and over laylo.
        "bandcamp.com",
    }
)

# SoundCloud's v2 track page draws its body in a same-origin iframe; the top document is
# only the header and the mini player.
_V2_FRAME = "iframe.webiIframeV2Layout"
_LEGACY_CONTENT = ".soundActions, .userInfoBar"
# A track page, not an artist page, and labels that do not flip once a track is reposted.
_V2_READY_JS = (
    "() => document.querySelector('h1') !== null && document.querySelector("
    '\'button[aria-label="Share"], button[aria-label="Copy link"]\') !== null'
)


async def track_content_frame(page: Page) -> Frame | None:
    """The frame holding the rendered track, or None while nothing has rendered."""
    try:
        if await page.query_selector(_LEGACY_CONTENT) is not None:
            return page.main_frame
        handle = await page.query_selector(_V2_FRAME)
        frame = await handle.content_frame() if handle is not None else None
        if frame is None or ("/n/" not in frame.url and "v2_layout" not in frame.url):
            return None
        return frame if await frame.evaluate(_V2_READY_JS) else None
    except PlaywrightError:
        # A navigation or reload mid-check.
        logger.debug("track content check failed", exc_info=True)
        return None


def _host_is_gate(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith(f".{d}") for d in _GATE_DOMAINS)


# Descriptions often drop the scheme ("laylo.com/artist/x"); a bare host needs a path or query.
_URL_IN_TEXT = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}[/?][^\s<>\"')\]]*", re.IGNORECASE)


def gates_in_description(description: str | None) -> list[str]:
    """Every gate link in a track description, in order, skipped and last-resort ones included."""
    gates = []
    for found in _URL_IN_TEXT.findall(description or ""):
        url = found.rstrip(".,;!")
        url = _unwrap_gate_sc(url if "://" in url else f"https://{url}")
        if _host_is_gate(url):
            gates.append(url)
    return gates


def gate_in_description(description: str | None) -> str | None:
    """The first gate link in a track description that is neither skipped nor a last resort."""
    return next(
        (url for url in gates_in_description(description) if avoid_reason(url) is None), None
    )


def _unwrap_gate_sc(href: str) -> str:
    """The URL a gate.sc tracking link points at, or `href` unchanged."""
    with contextlib.suppress(ValueError):
        parsed = urlparse(href)
        if (parsed.hostname or "").lower() == "gate.sc":
            return parse_qs(parsed.query).get("url", [href])[0]
    return href


# Selectors checked in order. Gate-domain links are tried first since they're
# unambiguous. Text-based selectors are broader and can match description links
# that point back to other SoundCloud tracks.
_SELECTORS = [
    # Direct links to known gate domains (in description or buy-link)
    "a[href*='hypeddit.com']",
    "a[href*='toneden.io']",
    "a[href*='fanlink.tv']",
    "a[href*='fanlink.to']",
    "a[href*='droploud.com']",
    "a[href*='ipln.io']",
    "a[href*='influenceplanner.com']",
    "a[href*='distrokid.com']",
    "a[href*='smarturl.it']",
    # gate.sc is SoundCloud's buy-link URL proxy (wraps the real gate URL in a
    # tracking redirect). Multiple gate.sc links can appear on a page (e.g. one
    # for the download button, others for social follow links). We query all of
    # them and pick the first one whose inner URL targets a known gate domain.
    "a[href*='gate.sc']",
    # SoundCloud's own buy/download link element (native free download)
    "a.sc-buylink",
    ".sc-buylink-wrapper a",
    # Text-based fallbacks scoped to exclude same-origin SC links — the text
    # "FREE DL" / "Free Download" appears in related-track titles and comments,
    # which are SC-internal links (absolute https://soundcloud.com/... OR relative /path)
    # and would navigate the current tab, not open a gate.
    # :not([href^='/']) excludes relative paths; :not([href*='soundcloud.com']) excludes
    # absolute SC links. Both filters are needed.
    "a:has-text('Free Download'):not([href*='soundcloud.com']):not([href^='/'])",
    "a:has-text('FREE DL'):not([href*='soundcloud.com']):not([href^='/'])",
    "a:has-text('Free DL'):not([href*='soundcloud.com']):not([href^='/'])",
    # MUI / React-rendered download buttons (button or anchor styled as button).
    # These appear "above the description" and render after the initial DOM paint —
    # the gate.sc poller above already handles the most common case; these catch
    # direct-href MUI buttons that don't proxy through gate.sc.
    "button:has-text('Free Download')",
    "button:has-text('FREE DL')",
    "[role='button']:has-text('Free Download')",
]


def _decode_gate_sc(href: str) -> str | None:
    """Return the inner URL if this gate.sc href wraps a known gate domain, else None."""
    # urlparse + parse_qs are forgiving but malformed input can still raise.
    with contextlib.suppress(Exception):
        inner = parse_qs(urlparse(href).query).get("url", [""])[0]
        # The host, not a substring: an Instagram link carrying ?ref=hypeddit.com is not a gate.
        if inner and _host_is_gate(inner):
            return inner
    return None


def _pick_gate(hrefs: list[str], last_seen: set[str]) -> tuple[str | None, str | None]:
    """(first preferred gate, first skipped or last-resort gate) among these gate.sc links."""
    skipped: str | None = None
    for href in hrefs:
        inner = _decode_gate_sc(href)
        if inner and avoid_reason(inner) is None:
            return inner, skipped
        if inner:
            skipped = skipped or inner
        elif href not in last_seen:
            logger.debug("gate.sc link (non-gate): %s", href[:120])
            last_seen.add(href)
    return None, skipped


async def _first_match(scopes: list[Frame], selector: str) -> Any | None:  # noqa: ANN401
    for scope in scopes:
        el = await scope.query_selector(selector)
        if el is not None:
            return el
    return None


async def _poll_gate_sc_url(page: Page, timeout_ms: int = 25_000) -> str | None:
    """
    Poll for a gate.sc link that wraps a known gate domain.

    SoundCloud renders some download buttons (e.g. MUI React components) after
    the initial DOM is ready — sometimes via a deferred API call that takes 10-15s.
    Polls every 500 ms up to timeout_ms. Scrolls the page at ~8s and ~16s to trigger
    intersection-observer-based lazy rendering across the full render window.
    """
    # JS that collects gate.sc hrefs from the main DOM and any same-origin iframes.
    js_collect = (
        "() => {"
        " const links=[...document.querySelectorAll(\"a[href*='gate.sc']\")].map(a=>a.href);"
        " for(const f of document.querySelectorAll('iframe')){"
        "  try{const e=[...f.contentDocument.querySelectorAll(\"a[href*='gate.sc']\")]"
        "  .map(a=>a.href);links.push(...e);}catch(_){}"
        " } return links;}"
    )
    start = asyncio.get_event_loop().time()
    deadline = start + timeout_ms / 1000
    last_seen: set[str] = set()
    scroll_count = 0
    # SoundCloud wraps every description link in gate.sc, so an artist's own Bandcamp link
    # can come before the real gate. Held back until the window ends with nothing better.
    skipped: str | None = None
    # Scroll thresholds: 8s and 16s after poll start.
    scroll_thresholds = [8.0, 16.0]
    while asyncio.get_event_loop().time() < deadline:
        hrefs: list[str] = []
        # Primary: Playwright selector (fast path)
        candidates = await page.query_selector_all("a[href*='gate.sc']")
        for c in candidates:
            h = await c.get_attribute("href") or ""
            if h:
                hrefs.append(h)
        # Secondary: JS scan including iframes
        try:
            js_hrefs: list[str] = await page.evaluate(js_collect)
            hrefs.extend(js_hrefs)
        except Exception:  # noqa: BLE001, S110
            pass
        gate, skip = _pick_gate(hrefs, last_seen)
        if gate is not None:
            return gate
        skipped = skipped or skip
        elapsed = asyncio.get_event_loop().time() - start
        if scroll_count < len(scroll_thresholds) and elapsed >= scroll_thresholds[scroll_count]:
            try:  # noqa: SIM105
                await page.evaluate("window.scrollBy(0, 400)")
            except Exception:  # noqa: BLE001, S110
                pass
            scroll_count += 1
        await asyncio.sleep(0.5)
    return skipped


class SoundCloudPageError(RuntimeError):
    """Raised when we can't find or trigger the free download on a SoundCloud page."""


async def get_gate_url(context: BrowserContext, track_url: str) -> str:  # noqa: C901, PLR0912, PLR0915
    """
    Navigate to a SoundCloud track, click the free download button, and return
    the URL of the gate page that opens in the new tab.

    Raises SoundCloudPageError if no free download button is found.
    """
    # Local import: soundcloud_actions pulls in the API client, and this module is imported
    # by main.py before any of that is needed.
    from soundcloud_dl.soundcloud_actions import _wait_for_actions, block_ads  # noqa: PLC0415

    page = await new_page(context)
    try:
        logger.info("Navigating to track: %s", track_url)
        await block_ads(page)
        await page.goto(track_url, wait_until="domcontentloaded", timeout=30_000)

        # A fixed sleep read whatever was there and moved on, and a track page renders
        # nothing in a background tab — Chrome throttles the timers its SPA draws on. So a
        # track whose buy link says "Free Download" was searched for in an empty document
        # and reported as having no download at all. This brings the tab to the front and
        # waits for the engagement bar to exist before anything is looked for.
        await _wait_for_actions(page)
        await random_delay(page)

        # Find the free download element
        el = None
        matched_selector = None
        content = await track_content_frame(page)
        scopes = [page.main_frame]
        if content is not None and content is not page.main_frame:
            scopes.insert(0, content)
        for selector in _SELECTORS:
            if "gate.sc" in selector:
                # Multiple gate.sc links can appear (download button + social follow links).
                # Poll up to 25s for one whose inner URL targets a known gate domain,
                # skipping social/Instagram proxy links. MUI download buttons (above the
                # description) can lazy-load via a deferred SC API call 12-15s after nav.
                inner = await _poll_gate_sc_url(page)
                if inner:
                    logger.info("Gate URL decoded from gate.sc proxy: %s", inner)
                    return inner
                continue
            el = await _first_match(scopes, selector)
            if el:
                matched_selector = selector
                logger.info("Found free download element with selector: %s", selector)
                break

        if el is None:
            try:
                slug = track_url.rstrip("/").split("/")[-1][:60]
                safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in slug)
                path = get_debug_dir() / f"no_gate_{safe}.png"
                await page.screenshot(path=str(path), full_page=True)
                logger.info("DEBUG screenshot saved → %s", path)
            except Exception:  # noqa: BLE001, S110
                pass
            # "Nothing found" and "nothing rendered" are not the same answer, and the
            # caller retires the track on the first. If the engagement bar is missing the
            # page never drew its content, so no conclusion about the track is available.
            if await track_content_frame(page) is None:
                msg = (
                    f"SoundCloud served no track content for {track_url} — the page body "
                    f"never rendered, so whether it has a download is unknown"
                )
                raise SoundCloudPageError(msg)
            msg = f"No free download button found on: {track_url}"
            raise SoundCloudPageError(msg)

        # Detect login modal — means we're not authenticated in this profile
        auth_modal = await page.query_selector(".auth-modal")
        if auth_modal:
            msg = (
                "SoundCloud is showing a login prompt. "
                "Run once with TUNEWRANGLER_SC_HEADED=1 to log in and save your session, "
                "then re-run without it."
            )
            raise SoundCloudPageError(msg)

        # If the anchor has a direct href to an external gate, use it without clicking.
        # dispatch_event("click") is a synthetic (non-trusted) event so browsers block
        # window.open() popups triggered by it. Reading href avoids the race entirely.
        # Unwrapped so main.py's skip list sees the real host, not gate.sc.
        href = _unwrap_gate_sc(await el.get_attribute("href") or "")
        is_external = href.startswith("http") and "soundcloud.com" not in href
        if is_external:
            logger.info("Gate URL from href: %s", href)
            return href

        # Text-based selectors (has-text) are broad and can match related-track links
        # or description text that points back to SoundCloud (including relative hrefs).
        # If we matched via text and the href isn't an external gate URL, bail immediately
        # rather than burning 30 seconds waiting for a new tab that will never open.
        is_text_selector = matched_selector is not None and "has-text" in matched_selector
        if is_text_selector:
            msg = (
                f"Text-matched element has no external gate href on: {track_url} "
                f"(href={href!r}) — likely description text or related-track link"
            )
            raise SoundCloudPageError(msg)

        # href is empty or same-origin — fall back to click and wait for new tab.
        # Use el.click() (trusted event) so target=_blank links actually open a tab.
        try:
            async with context.expect_page(timeout=30_000) as new_page_info:
                await el.click()
            gate_page = await new_page_info.value
        except Exception as e:
            msg = (
                f"Clicked free download on {track_url} but no new tab opened "
                "(likely no gate link, just description text)"
            )
            raise SoundCloudPageError(msg) from e

        await gate_page.wait_for_load_state("domcontentloaded", timeout=15_000)
        gate_url = gate_page.url
        logger.info("Gate page opened: %s", gate_url)
        return gate_url

    finally:
        await page.close()


async def try_native_sc_download(
    context: BrowserContext,
    track_url: str,
    download_dir: Path | str,
    track_title: str | None = None,
) -> bool:
    """
    Attempt SoundCloud's native "Download file" button.

    Says why it declines. Every branch here used to return False in silence, which made
    "the page had not rendered yet" indistinguishable from "this track has no download" —
    and the caller turns the second into NO_GATE, a track written off with the file one
    click away.
    """
    # Local to keep the module-level import graph one-directional; soundcloud_actions
    # already imports from the page helpers' neighbours.
    from soundcloud_dl.soundcloud_actions import _wait_for_actions, block_ads  # noqa: PLC0415

    page = await new_page(context)
    try:
        await block_ads(page)
        await page.goto(track_url, wait_until="domcontentloaded", timeout=30_000)
        # A track page renders nothing in a background tab — Chrome throttles the timers
        # its SPA draws on — and a fixed sleep read an empty document either way. This
        # brings the tab to the front and waits for the engagement bar to actually exist.
        await _wait_for_actions(page)
        await random_delay(page)

        # The button is inline in the action bar when the artist allows the download, and
        # behind the "..." menu on other layouts. Looking inline first means the common
        # case never depends on the menu being present at all.
        dl_btn = await page.query_selector("button.sc-button-download")
        if dl_btn is None:
            more_btn = await page.query_selector("button.sc-button-more")
            if more_btn is None:
                # No "..." either: on a page that rendered, that means no action bar at
                # all, which is the page not being a track page (or not having loaded).
                logger.info(
                    "No native download on %s — neither a download button nor a '...' "
                    "menu is present (not looked for inside SoundCloud's v2 layout frame)",
                    track_url,
                )
                return False
            await more_btn.click()
            try:
                dl_btn = await page.wait_for_selector(
                    "button.sc-button-download", state="visible", timeout=3_000
                )
            except Exception:  # noqa: BLE001
                # Covers Playwright TimeoutError; a narrow catch would need its exception
                # type imported here.
                logger.info(
                    "No native download on %s — the '...' menu has no download entry",
                    track_url,
                )
                return False
        if dl_btn is None:
            logger.info("No native download on %s", track_url)
            return False

        dest = Path(download_dir)
        # ASYNC240 suggests trio.Path here, but the codebase uses asyncio + Playwright.
        dest.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240

        async with page.expect_download(timeout=60_000) as dl_info:
            await dl_btn.click()
        dl = await dl_info.value

        suggested = dl.suggested_filename
        if track_title:
            ext = Path(suggested).suffix
            save_name = f"{track_title}{ext}" if ext else track_title
        else:
            save_name = suggested

        save_path = dest / save_name
        await dl.save_as(str(save_path))
        logger.info("Native SC download saved: %s", save_path)

    except Exception:  # noqa: BLE001
        # Was debug-level, so a download that failed mid-save looked exactly like a track
        # that never offered one. The caller reports NO_GATE off the back of this.
        logger.warning(
            "Native SC download failed for %s — treating the track as ungated",
            track_url,
            exc_info=True,
        )
        return False
    else:
        return True
    finally:
        await page.close()
