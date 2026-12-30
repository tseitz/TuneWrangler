"""Unit tests for captcha detection helper."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from soundcloud_dl.gate_handlers.captcha import CaptchaKind, detect_captcha

# These tests launch a real headless Chromium against local HTML fixtures.
# Auto-skipped under sandboxed environments where browser launch is blocked.
pytestmark = pytest.mark.requires_browser

FIXTURE_DIR = Path(__file__).parent / "fixtures"


@pytest.mark.asyncio
async def test_detects_hcaptcha() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto((FIXTURE_DIR / "captcha_hcaptcha.html").as_uri())
        assert await detect_captcha(page) == CaptchaKind.HCAPTCHA
        await browser.close()


@pytest.mark.asyncio
async def test_detects_recaptcha() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto((FIXTURE_DIR / "captcha_recaptcha.html").as_uri())
        assert await detect_captcha(page) == CaptchaKind.RECAPTCHA
        await browser.close()


@pytest.mark.asyncio
async def test_detects_turnstile() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto((FIXTURE_DIR / "captcha_turnstile.html").as_uri())
        assert await detect_captcha(page) == CaptchaKind.TURNSTILE
        await browser.close()


@pytest.mark.asyncio
async def test_no_captcha_returns_none() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto((FIXTURE_DIR / "no_captcha.html").as_uri())
        assert await detect_captcha(page) is None
        await browser.close()


@pytest.mark.asyncio
async def test_detects_datadome() -> None:
    """SoundCloud's bot wall — an overlay a click would otherwise retry against for 30s."""
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto((FIXTURE_DIR / "captcha_datadome.html").as_uri())
        assert await detect_captcha(page) == CaptchaKind.DATADOME
        await browser.close()


@pytest.mark.asyncio
async def test_detects_the_current_cloudflare_interstitial() -> None:
    """The wording changed from "verify you are human", so a headless pl8list click that hit
    this page crashed the run instead of stopping it as a captcha."""
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto((FIXTURE_DIR / "captcha_cloudflare_interstitial.html").as_uri())
        assert await detect_captcha(page) == CaptchaKind.CLOUDFLARE_INTERSTITIAL
        await browser.close()


@pytest.mark.asyncio
async def test_hidden_invisible_recaptcha_badge_is_not_a_challenge() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.goto((FIXTURE_DIR / "captcha_recaptcha_invisible_badge.html").as_uri())
        assert await detect_captcha(page) is None
        await browser.close()


_BADGE = (
    '<div class="grecaptcha-badge" style="width: 256px; height: 60px; position: fixed; bottom: 14px">'
    '<iframe width="256" height="60" src="about:blank?recaptcha/api2/anchor&amp;size=invisible">'
    "</iframe></div>"
)
_PUZZLE = (
    '<div style="visibility: %s">'
    '<iframe width="400" height="580" src="about:blank?recaptcha/api2/bframe"></iframe></div>'
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (_BADGE + _PUZZLE % "hidden", None),
        (_BADGE + _PUZZLE % "visible", CaptchaKind.RECAPTCHA),
    ],
    ids=["badge on show", "badge plus its puzzle"],
)
async def test_a_visible_recaptcha_badge_blocks_only_once_it_challenges(
    html: str, expected: CaptchaKind | None
) -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.set_content(html)
        assert await detect_captcha(page) == expected
        await browser.close()
