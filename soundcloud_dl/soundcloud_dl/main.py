"""Phase 1: API track list. Phase 2: stealth Playwright gate orchestration."""

import argparse
import asyncio
import contextlib
import logging
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import urljoin, urlsplit

if TYPE_CHECKING:
    from soundcloud_dl.soundcloud_actions import ActionResult

from playwright.async_api import BrowserContext, Page
from playwright.async_api import Error as PlaywrightError

from soundcloud_dl import evidence, pending_follows, run_record
from soundcloud_dl.chrome_bringup import ChromeBringupError
from soundcloud_dl.comment_guard import keep_one_comment
from soundcloud_dl.config import (
    ACTION_DELAY_MAX_MS,
    ACTION_DELAY_MIN_MS,
    CHROME_PROFILE_DIR,
    CHROME_PROXY_AUTH,
    DELAY_SECONDS,
    DOWNLOAD_COMMENT,
    DOWNLOAD_DIR,
    DOWNLOAD_EMAIL,
    DOWNLOAD_NAME,
    DOWNLOAD_PHONE,
    HEADED,
    LAYLO_EMAIL,
    PLAYLIST_CACHE_ENABLED,
    RESUME_ENABLED,
    SCROLL_BEFORE_CLICK,
    TRACK_TIMEOUT_SECONDS,
    TUNEWRANGLER_SC_PLAYLIST_URL,
    TYPE_DELAY_MS,
    get_debug_dir,
    laylo_config_problem,
    validate_jev_config,
    validate_phase1_config,
    validate_phase2_config,
)
from soundcloud_dl.gate_handlers import (
    GateNotSupportedError,
    avoid_reason,
    detect_handler_from_page,
    get_handler_for_url,
    skip_reason,
)
from soundcloud_dl.gate_handlers.base import (
    GateStepError,
    StuckGate,
)
from soundcloud_dl.gate_handlers.captcha import CaptchaEncountered
from soundcloud_dl.gate_handlers.jev import JevHandler, gate_name_for, judgment_handler_for
from soundcloud_dl.gate_handlers.login_wall import LoginWallEncountered
from soundcloud_dl.inspect_gate import inspect_gate
from soundcloud_dl.logger import setup_logging
from soundcloud_dl.playlist import TrackItem, extract_track_urls
from soundcloud_dl.playlist_cache import load_cached_tracks, save_cached_tracks
from soundcloud_dl.playwright_browser import (
    attached_browser,
    close_browser,
    is_browser_gone,
    tabs_left_for_a_person,
)
from soundcloud_dl.recorder import record
from soundcloud_dl.resume import (
    TrackState,
    is_given_up_on,
    load_attempts,
    load_reasons,
    load_settled,
    load_states,
    normalize_track_url,
    record_state,
    should_skip,
)
from soundcloud_dl.run_artifacts import RunRecorder
from soundcloud_dl.sc_actions_flow import (
    do_soundcloud_actions,
    release_follows_taken,
    requirement_follower,
)
from soundcloud_dl.soundcloud_page import (
    SoundCloudPageError,
    gate_in_description,
    gates_in_description,
    get_gate_url,
    try_native_sc_download,
)
from soundcloud_dl.track_index import record_track
from soundcloud_dl.track_naming import judge_track_filename

logger = logging.getLogger("soundcloud_dl.main")


class SoundCloudLoginRequiredError(RuntimeError):
    """Raised when the profile is signed out and nothing can ask a human to fix it."""


class BrowserGoneError(RuntimeError):
    """Raised when Chrome disappears mid-run, so the remaining tracks are not burned.

    Every track after the browser dies fails identically and instantly on its first
    page open. Recording those as "failed" says the gate was tried and it was not.
    """


class BadExitError(RuntimeError):
    """Raised when the proxy's exit IP can't reach a gate. Only a new Chrome gets another exit."""


#: New exits tried for one track before it is recorded as failed.
_MAX_EXIT_SWAPS = 2

#: Enough of a reason to act on later without going back to the log. Kept short because it
#: is written per track into processed.json, which is read by eye.
_MAX_REASON_CHARS = 180

#: Hangs in a row before the run stops rather than spending the timeout on every track left.
_MAX_CONSECUTIVE_TIMEOUTS = 2


class TrackOutcome(NamedTuple):
    """What happened to one track, and why.

    The state alone said a track needed attention but never what was wrong with it, so
    picking the work back up meant correlating processed.json against a rotating log that
    had often already aged the answer out.
    """

    state: TrackState
    reason: str = ""


def _why(exc: BaseException) -> str:
    """A one-line reason from an exception, short enough to sit in the resume file."""
    text = " ".join(str(exc).split())
    label = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    return label[:_MAX_REASON_CHARS]


_UNSAFE_FILENAME_RE = re.compile(r"[^\w\-]")

# Strips common free-download noise tags from SC titles before using as filenames.
# Matches e.g. "[FREE DOWNLOAD]", "(FREE DL)", "[FREE]" etc., case-insensitive.
# Characters illegal in filenames on macOS/Windows/Linux.


async def _save_debug_artifacts(page: "Page", label: str) -> None:
    """Save a screenshot and the page HTML to logs/soundcloud_dl/debug/<label>.{png,html}.

    The HTML matters more than the picture when a gate site redesigns: it carries the
    selectors needed to rewrite that gate's YAML. The two saves are separate so a
    failure to grab one still leaves the other.
    """
    safe = _UNSAFE_FILENAME_RE.sub("_", label)[:80]
    base = get_debug_dir() / safe
    try:
        await page.screenshot(path=f"{base}.png", full_page=True)
        logger.info("DEBUG screenshot saved → %s.png", base)
    except Exception:  # noqa: BLE001
        logger.debug("Could not save debug screenshot", exc_info=True)
    try:
        html = await page.content()
        await asyncio.to_thread(Path(f"{base}.html").write_text, html, encoding="utf-8")
        logger.info("DEBUG html saved → %s.html", base)
    except Exception:  # noqa: BLE001
        logger.debug("Could not save debug HTML", exc_info=True)


def _parse_args() -> argparse.Namespace:
    """Parse CLI args."""
    p = argparse.ArgumentParser(
        description=(
            "SoundCloud free-download automation (Phase 1: API, Phase 2: stealth Playwright)."
        )
    )
    p.add_argument(
        "--record",
        nargs=2,
        metavar=("GATE_NAME", "URL"),
        help=(
            "Bootstrap a new gate config: launch playwright codegen and scaffold GATE_NAME.yaml."
        ),
    )
    p.add_argument(
        "--inspect",
        metavar="URL",
        help=(
            "Open a gate URL, wait for you to complete it by hand, then report which "
            "elements changed. Use this when a gate site redesigns and the handler's "
            "selectors no longer unlock the download."
        ),
    )
    p.add_argument(
        "--jev",
        metavar="URL",
        help=(
            "Pilot: drive a single track/gate URL with JudgmentGateHandler (a TypeSafe "
            "Choice call decides the next element) instead of the YAML step list. "
            "Requires TYPESAFE_API_KEY."
        ),
    )
    p.add_argument(
        "--track",
        metavar="TRACK_URL",
        help=(
            "With --jev or --inspect on a bare gate URL: the SoundCloud track it belongs to. "
            "The download is then named and indexed like a playlist run's, so the rename "
            "manifest links it to the track and --prune-playlist can remove it."
        ),
    )
    p.add_argument(
        "--sc-probe",
        metavar="TRACK_URL",
        help=(
            "Dump SoundCloud's own like/repost/follow/comment controls for a track and its "
            "artist page, so action selectors are read from the live page not guessed."
        ),
    )
    p.add_argument(
        "--sc-do",
        metavar="TRACK_URL",
        help="Follow, like, repost and comment on SoundCloud itself, verifying each action.",
    )
    p.add_argument(
        "--sc-undo",
        metavar="TRACK_URL",
        help="Reverse --sc-do: unfollow, unlike, unrepost (comments are not removed).",
    )
    p.add_argument(
        "--sc-actions",
        action="store_true",
        help=(
            "Do the SoundCloud follow/like/repost/comment for real before opening each "
            "gate, so a gate that verifies against SoundCloud (rather than its own page) "
            "finds them done. Follows this run takes are handed back when it ends. "
            "Applies to the playlist run and to --jev; --jev also needs a track URL, not "
            "a bare gate URL."
        ),
    )
    p.add_argument(
        "--stop-chrome",
        action="store_true",
        help="Shut down the bot Chrome, even one an earlier run or a hand login left open.",
    )
    p.add_argument(
        "--login",
        action="store_true",
        help=(
            "Open headed browser for manual SoundCloud login "
            "and persist session in browser profile."
        ),
    )
    p.add_argument(
        "--sc-auth",
        action="store_true",
        help=(
            "Sign in to SoundCloud once in your browser and save a user token, so the API "
            "can follow/like/repost as you instead of driving the web UI. Run this once."
        ),
    )
    p.add_argument(
        "--authorize-owner",
        action="store_true",
        help=(
            "Sign in once as the account that OWNS the playlist (not the bot), in your "
            "default browser. Saves a separate token, used only by --prune-playlist."
        ),
    )
    p.add_argument(
        "--authorize-gmail",
        action="store_true",
        help=(
            "Sign in once to the Gmail inbox Google Voice forwards texts to (read-only). "
            "Laylo gates text their download link; this is how a run reads it."
        ),
    )
    p.add_argument(
        "--laylo-forget",
        metavar="DROP_URL",
        help=(
            "Forget what a Laylo drop's record holds (submit, texted link, folder), so the "
            "next run RSVPs it again. For a record that took the wrong text."
        ),
    )
    p.add_argument(
        "--prune-playlist",
        action="store_true",
        help=(
            "Remove tracks from TUNEWRANGLER_SC_PLAYLIST_URL whose files are provably in the "
            "Collection (TUNEWRANGLER_DJMUSIC_PATH). Dry run by default — add --apply. Needs "
            "--authorize-owner once."
        ),
    )
    p.add_argument(
        "--allow-bulk",
        action="store_true",
        help="With --prune-playlist --apply, allow removing more than 20 tracks or 25%%.",
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="Enable DEBUG logging (shows per-selector probe results and full tracebacks).",
    )
    p.add_argument(
        "--limit",
        type=int,
        metavar="N",
        help="Process at most N tracks (useful for iterating on a single gate).",
    )
    p.add_argument(
        "--pause",
        action="store_true",
        help="Pause before each gate step (waits for Enter) to inspect the page in DevTools.",
    )
    p.add_argument(
        "--retry-unsupported",
        action="store_true",
        help=(
            "Re-queue tracks previously marked 'unsupported' so they can be retried. "
            "Combine with --limit 1 to step through them one at a time."
        ),
    )
    p.add_argument(
        "--dedupe-comments",
        action="store_true",
        help=(
            "Sweep every track ever processed and delete extra copies of the bot's own "
            "comment, keeping the lowest comment id (the first one posted). Dry run by "
            "default — add --apply to delete. Only matches the current "
            "TUNEWRANGLER_SC_COMMENT; comments posted under an older value are not found."
        ),
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="With --dedupe-comments or --prune-playlist, make the change instead of listing it.",
    )
    args = p.parse_args()
    chosen = [flag for flag in _ONE_SHOT_FLAGS if getattr(args, flag.lstrip("-").replace("-", "_"))]
    if len(chosen) > 1:
        # --apply means something different to each of them, so one run does one thing.
        p.error(f"pick one of {', '.join(chosen)}")
    if args.track and not (args.jev or args.inspect):
        p.error("--track only applies to --jev or --inspect")
    if args.track and "soundcloud.com" not in args.track:
        p.error("--track takes a SoundCloud track URL")
    return args


_ONE_SHOT_FLAGS = (
    "--record",
    "--inspect",
    "--sc-auth",
    "--authorize-owner",
    "--authorize-gmail",
    "--laylo-forget",
    "--prune-playlist",
    "--sc-do",
    "--sc-undo",
    "--sc-probe",
    "--dedupe-comments",
    "--jev",
    "--stop-chrome",
    "--login",
)


def _load_tracks(playlist_url: str) -> list[TrackItem]:
    """Load track list from cache or API; save to cache if enabled."""
    tracks: list[TrackItem] | None = None
    if PLAYLIST_CACHE_ENABLED:
        tracks = load_cached_tracks(playlist_url)
        if tracks is not None:
            logger.info("Phase 1: using cached track list (%d tracks)", len(tracks))
    if tracks is None:
        tracks = extract_track_urls(playlist_url)
        if PLAYLIST_CACHE_ENABLED:
            save_cached_tracks(playlist_url, tracks)
    return tracks


def _log_track_list(playlist_url: str, tracks: list[TrackItem]) -> None:
    """Log playlist URL and each track."""
    logger.info("Playlist URL: %s", playlist_url)
    logger.info("Number of tracks found: %d", len(tracks))
    for i, t in enumerate(tracks, 1):
        if t.title:
            logger.info("  %d. %s | %s", i, t.title, t.url)
        else:
            logger.info("  %d. %s", i, t.url)


def _download_link(track: TrackItem) -> str:
    """Where the track's download is, as far as the API says; "" when it names nowhere."""
    return track.purchase_url or next(iter(gates_in_description(track.description)), "")


def _links(tracks: list[TrackItem]) -> dict[str, str]:
    return {t.url: _download_link(t) for t in tracks}


def _get_tracks_to_process(
    tracks: list[TrackItem], playlist_url: str, *, retry_unsupported: bool = False
) -> list[TrackItem]:
    """Apply resume filter: return only tracks whose state is not 'done'."""
    if not RESUME_ENABLED:
        return tracks
    states = load_states(playlist_url)
    attempts = load_attempts(playlist_url, _links(tracks))
    settled = load_settled()

    def elsewhere(t: TrackItem) -> bool:
        state = settled.get(normalize_track_url(t.url))
        return state == "done" or (state == "unsupported" and not retry_unsupported)

    if retry_unsupported:
        to_process = [t for t in tracks if states.get(t.url) != "done" and not elsewhere(t)]
    else:
        to_process = [
            t for t in tracks if not should_skip(t.url, states, attempts) and not elsewhere(t)
        ]
    skipped = len(tracks) - len(to_process)
    if skipped:
        logger.info("Resume: skipping %d already-done tracks.", skipped)
    # Named individually, because a gate this gave up on is the one thing in the run that
    # nothing will raise again and that only a person can decide to take further.
    for t in tracks:
        if is_given_up_on(t.url, states, attempts):
            logger.info(
                "Resume: %s stayed stuck for %d runs — not trying it again. "
                "Use --retry-unsupported to force it.",
                t.url,
                attempts.get(t.url, 0),
            )
    return to_process


async def _api_download(
    track: TrackItem, download_dir: Path, track_title: str | None
) -> Path | None:
    """The track's own download, straight from the API. Never fatal — the gate is next.

    The playlist read already said downloadable=True, so this only has to fetch. Resolve
    again rather than carrying the raw dict: a playlist cache can be hours old and the
    artist may have withdrawn the download since.
    """
    from soundcloud_dl.soundcloud_api import api_client, fetch_download, resolve  # noqa: PLC0415

    try:
        async with api_client() as client:
            full = await resolve(client, track.url)
        return await fetch_download(full, download_dir, track_title)
    except Exception:  # noqa: BLE001
        # Auth, network and a resolve that answers something other than a track all end
        # the same way: say so, then let the gate flow have its turn.
        logger.warning("API download failed for %s — trying the gate", track.url, exc_info=True)
        return None


def gate_template_vars(handler_cls: type) -> dict[str, str]:
    """What a gate's form fields get filled with. Laylo's contacts only go to Laylo."""
    if getattr(handler_cls, "rsvp_gate", False):
        # Only these two: Laylo's page carries a hidden first_name trap for bots. And never
        # TUNEWRANGLER_SC_EMAIL — Laylo gets its own address, the inbox the bot can read.
        contacts = {"phone": DOWNLOAD_PHONE, "email": LAYLO_EMAIL}
        return {k: v for k, v in contacts.items() if v.strip()}
    return {"email": DOWNLOAD_EMAIL, "name": DOWNLOAD_NAME, "comment": DOWNLOAD_COMMENT}


def _known_gate_url(track: TrackItem) -> str | None:
    """The gate a track's API data names, without opening its page; None means scrape it."""
    if (
        track.purchase_url
        and avoid_reason(track.purchase_url) is not None
        and (described := gate_in_description(track.description))
    ):
        return described
    return track.purchase_url or None


def _laylo_ahead(tracks: list[TrackItem]) -> bool:
    """RSVPs from headless Chrome were taken and never delivered, so a Laylo gate gets a window."""
    ahead = any(
        is_rsvp_gate(gate)
        for t in tracks
        for gate in [t.purchase_url or "", *gates_in_description(t.description)]
        if gate
    )
    if ahead and not HEADED:
        logger.info("A Laylo gate is in this batch; running Chrome headed")
    return ahead


def is_rsvp_gate(gate_url: str) -> bool:
    try:
        return bool(getattr(get_handler_for_url(gate_url), "rsvp_gate", False))
    except GateNotSupportedError:
        return False


def laylo_setup_problem() -> str | None:
    """Why a Laylo gate cannot run right now (config or Gmail sign-in), or None."""
    from soundcloud_dl.gmail_auth import gmail_problem  # noqa: PLC0415

    return laylo_config_problem() or gmail_problem()


async def _goto_gate(page: Page, url: str) -> None:
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
    except PlaywrightError as e:
        if _can_swap_exit() and "ERR_TUNNEL_CONNECTION_FAILED" in str(e):
            msg = f"the proxy's exit IP can't reach {urlsplit(url).hostname}"
            raise BadExitError(msg) from e
        raise


def _can_swap_exit() -> bool:
    return CHROME_PROXY_AUTH is not None and "{session}" in CHROME_PROXY_AUTH[0]


async def _check_exit(context: BrowserContext, gate_url: str) -> None:
    """Raise BadExitError if the gate's host is out of reach; any other trouble is the gate's."""
    page = await context.new_page()
    try:
        await _goto_gate(page, urljoin(gate_url, "/robots.txt"))
    except PlaywrightError as e:
        if is_browser_gone(e):
            raise
        logger.debug("Exit check on %s: %s", gate_url, _why(e))
    finally:
        with contextlib.suppress(PlaywrightError):
            await page.close()


async def _process_track(  # noqa: C901, PLR0911, PLR0912, PLR0915
    context: object, track: TrackItem, *, pause: bool = False, sc_actions: bool = False
) -> TrackOutcome:
    """Attempt the gate flow for one track; return outcome string."""
    track_label = track.title or track.url
    track_title = await judge_track_filename(track.title, track.artist)
    if track_title:
        record_track(
            track_title,
            url=track.url,
            title=track.title,
            uploader=track.artist,
            metadata_artist=track.metadata_artist,
            label_name=track.label_name,
        )

    page = None
    recorder: RunRecorder | None = None
    actions: dict[str, ActionResult] = {}
    # Released in the finally, so a run that ends without a file still gives back what it
    # spent. A gate that charges follows and then never unlocks is how the account walks
    # into SoundCloud's 2000-following cap. The two states below are the exceptions: both
    # leave the tab open for a person to finish, and the gate is still checking.
    keep_follows = False
    # True once a comment could have been posted (sc_actions or the gate itself), so the
    # finally knows whether there is anything for the clean-up to look at. A track that
    # returned early via an API/native download never opened a page at all.
    gate_attempted = False
    # Set as the run goes, so the finally can record how it ended whichever way it left.
    final_url: str | None = None
    results: dict[str, Any] = {}
    downloaded = False
    terminal = "no_gate_reached"
    try:
        # The API's own answer, and the only path that needs no page at all. A track page
        # renders nothing when SoundCloud's SPA throws, and the download is then invisible
        # to any amount of scraping while this keeps working — which is how a track with
        # downloadable=True came to be recorded as having no gate and no download.
        if track.downloadable and DOWNLOAD_DIR:
            saved = await _api_download(track, Path(DOWNLOAD_DIR), track_title)
            if saved is not None:
                logger.info("DOWNLOAD_SUCCESS | %s | API download → %s", track_label, saved)
                return TrackOutcome("done")

        # SoundCloud tracks with a native download button (no gate) are handled here.
        # Try this before the gate flow so we don't waste time hunting for a gate link.
        if (
            not track.purchase_url
            and DOWNLOAD_DIR
            and await try_native_sc_download(
                context,  # type: ignore[arg-type]
                track.url,
                DOWNLOAD_DIR,
                track_title,
            )
        ):
            logger.info("DOWNLOAD_SUCCESS | %s | native SC download", track_label)
            return TrackOutcome("done")

        gate_url = _known_gate_url(track)
        if gate_url is not None and gate_url != track.purchase_url:
            logger.info(
                "Buy link %s is skipped or a last resort; using description gate %s",
                track.purchase_url,
                gate_url,
            )
        elif gate_url is not None:
            logger.info("Using purchase_url from API: %s", gate_url)
        else:
            gate_url = await get_gate_url(context, track.url)  # type: ignore[arg-type]
        if (skipped := skip_reason(gate_url)) is not None:
            logger.warning("UNSUPPORTED | %s | %s: %s", track_label, skipped, gate_url)
            return TrackOutcome("unsupported", f"{skipped}: {gate_url}")
        # Before any SoundCloud action, which is permanent. A Laylo run that cannot read its
        # text would RSVP the number for nothing; `unsupported` keeps it out of the retries
        # until the setup is fixed.
        rsvp_gate = is_rsvp_gate(gate_url)
        if rsvp_gate and (problem := laylo_setup_problem()) is not None:
            logger.warning("UNSUPPORTED | %s | %s", track_label, problem)
            return TrackOutcome("unsupported", problem[:_MAX_REASON_CHARS])

        # Before the SoundCloud actions, which a retry on another exit would repeat.
        if sc_actions and not rsvp_gate and _can_swap_exit():
            await _check_exit(context, gate_url)  # type: ignore[arg-type]

        gate_attempted = True
        # After the blacklist check, because a gate we will not open must not cost
        # anything: the follow is given back but the comment is permanent and only the
        # user can delete it. Before the gate opens, though — a gate that checks
        # SoundCloud (droploud reads the repost back) then finds the work already done
        # and only has to verify, which keeps the gate loop a pure click-driver.
        # Laylo never reads SoundCloud back, so a follow, like or comment buys nothing there.
        if sc_actions and not rsvp_gate:
            await do_soundcloud_actions(
                context,  # type: ignore[arg-type]
                track.url,
                comment_text=DOWNLOAD_COMMENT,
                into=actions,
            )
        page = await context.new_page()  # type: ignore[union-attr]
        if sc_actions and not rsvp_gate:
            # The actions are spent, so no BadExitError from here: a swap would repeat them.
            await page.goto(gate_url, wait_until="domcontentloaded", timeout=30_000)
        else:
            await _goto_gate(page, gate_url)
        final_url = page.url
        if final_url != gate_url:
            logger.info("Gate URL redirected: %s → %s", gate_url, final_url)
        try:
            handler_cls = get_handler_for_url(final_url)
        except GateNotSupportedError:
            # URL not recognised — inspect page content for known gate structure
            # (handles custom-domain / white-label gates, e.g. Hypeddit on own domain).
            detected = await detect_handler_from_page(page)
            if detected is not None:
                handler_cls = detected
                logger.info(
                    "Content-detected handler %s for unrecognised URL: %s",
                    handler_cls.__name__,
                    final_url,
                )
            else:
                handler_cls = judgment_handler_for(final_url)
                logger.info("No handler registered for %s — driving it with judgment", final_url)
        # The page is open but nothing has been clicked yet. A judgment gate builds its
        # TypeSafe client on the first turn, so without this a missing key surfaces after
        # the run has already handed over follows it cannot take back.
        if issubclass(handler_cls, JevHandler):
            validate_jev_config()
        # A shortener can land on Laylo, which the check above never saw.
        if getattr(handler_cls, "rsvp_gate", False) and (problem := laylo_setup_problem()):
            logger.warning("UNSUPPORTED | %s | %s", track_label, problem)
            return TrackOutcome("unsupported", problem[:_MAX_REASON_CHARS])
        # Only judgment handlers take one; a YAML handler has no per-turn decision to record.
        extra: dict[str, Any] = {}
        if issubclass(handler_cls, JevHandler):
            recorder = RunRecorder(gate_name_for(final_url))
            extra["recorder"] = recorder
            if sc_actions:
                # Follows the gate names mid-run land in `actions` too, so the release
                # below covers them and not just the four opening actions.
                extra["on_requirements"] = requirement_follower(actions)
        handler = handler_cls(
            template_vars=gate_template_vars(handler_cls),
            action_delay_min_ms=ACTION_DELAY_MIN_MS,
            action_delay_max_ms=ACTION_DELAY_MAX_MS,
            type_delay_ms=TYPE_DELAY_MS,
            scroll_before_click=SCROLL_BEFORE_CLICK,
            pause=pause,
            download_dir=DOWNLOAD_DIR,
            track_title=track_title,
            **extra,
        )
        results = await handler.run(page)
        downloaded = handler.downloaded
        # Meta-gate redirect: if the handler navigated us to a different gate
        # (e.g. fanlink.tv → toneden.io), run the real gate handler on the same page.
        # Not once a file is saved: a gate stuck after that would record the track stuck,
        # and every rerun repeats its follows and downloads it again.
        post_url = page.url
        if post_url and post_url != final_url and not downloaded:
            try:
                real_handler_cls = get_handler_for_url(post_url)
                if real_handler_cls is not handler_cls:
                    logger.info("Meta-gate → %s, running %s", post_url, real_handler_cls.__name__)
                    real_handler = real_handler_cls(
                        template_vars=gate_template_vars(real_handler_cls),
                        action_delay_min_ms=ACTION_DELAY_MIN_MS,
                        action_delay_max_ms=ACTION_DELAY_MAX_MS,
                        type_delay_ms=TYPE_DELAY_MS,
                        scroll_before_click=SCROLL_BEFORE_CLICK,
                        pause=pause,
                        download_dir=DOWNLOAD_DIR,
                        track_title=track_title,
                    )
                    results = await real_handler.run(page)
                    downloaded = downloaded or real_handler.downloaded

            except GateNotSupportedError:
                pass
        # The handler reports whether a file reached disk. Not the step ids: every gate
        # config has a non-terminal step named for the download it is waiting on —
        # hypeddit's wait_for_download_ready, toneden's wait_for_download_unlock — so a run
        # that only ever waited was recorded done, and done is never retried.
        if not downloaded:
            # Before the page closes, and here rather than only on the exception paths:
            # a gate that runs to the end and produces nothing is the shape a new gate
            # variant takes, and it is the one outcome that used to be recorded with
            # nothing to look at afterwards.
            await _save_debug_artifacts(page, track_label)
        if recorder is not None:
            recorder.finish(
                url=track.url,
                gate_url=final_url,
                downloaded=downloaded,
                turns=len(results),
                terminal="downloaded" if downloaded else "incomplete",
                steps={k: str(v) for k, v in results.items()},
            )
        await page.close()
        page = None
        if downloaded:
            logger.info("DOWNLOAD_SUCCESS | %s | steps=%s", track_label, results)
            return TrackOutcome("done")
        else:  # noqa: RET505
            logger.warning(
                "GATE_INCOMPLETE | %s | no download step reached | steps=%s",
                track_label,
                results,
            )
            reason = getattr(handler, "review_reason", None) or (
                "gate ran out of steps with no download"
            )
            return TrackOutcome("manual_review", reason[:_MAX_REASON_CHARS])
    except CaptchaEncountered as e:
        terminal = "captcha"
        keep_follows = True
        logger.warning(
            "CAPTCHA | %s | %s — tab left open, manual followup needed",
            track_label,
            e.kind,
        )
        return TrackOutcome("captcha_pending", str(e.kind))
    except LoginWallEncountered as e:
        terminal = "login_required"
        keep_follows = True
        logger.warning(
            "LOGIN_REQUIRED | %s | %s — tab left open, finish it there and re-run",
            track_label,
            e.reason,
        )
        return TrackOutcome("login_required", e.reason)
    except StuckGate as e:
        terminal = "StuckGate"
        if page:
            await _save_debug_artifacts(page, track_label)
        logger.warning(
            "STUCK | %s | last_step=%s — gate variant; consider --record",
            track_label,
            e.last_step_id,
        )
        return TrackOutcome("manual_review", f"stuck at {e.last_step_id}")
    except GateNotSupportedError as e:
        terminal = "unsupported"
        logger.warning("UNSUPPORTED | %s | %s", track_label, e)
        return TrackOutcome("unsupported", str(e)[:_MAX_REASON_CHARS])
    except SoundCloudPageError as e:
        terminal = "no_gate"
        # SC page issues (no gate button found, "FREE DL" text not a real gate link,
        # no new tab opened) are human-review candidates, not automatic retries.
        if page:
            await _save_debug_artifacts(page, track_label)
        logger.warning("NO_GATE | %s | %s", track_label, e)
        return TrackOutcome("manual_review", f"no gate: {e}")
    except GateStepError as e:
        terminal = "GateStepError"
        if page:
            await _save_debug_artifacts(page, track_label)
        logger.exception("FAILED | %s", track_label)
        return TrackOutcome("failed", _why(e))
    except BadExitError:
        terminal = "bad_exit"
        raise
    except PlaywrightError as e:
        terminal = type(e).__name__
        if is_browser_gone(e):
            msg = f"Chrome closed while working on {track_label}"
            raise BrowserGoneError(msg) from e
        if page:
            await _save_debug_artifacts(page, track_label)
        # The header line is what a grep for FAILED shows; the traceback is not.
        logger.exception("FAILED | %s | %s", track_label, _why(e))  # noqa: TRY401
        return TrackOutcome("failed", _why(e))
    except Exception as e:
        terminal = type(e).__name__
        if page:
            await _save_debug_artifacts(page, track_label)
        logger.exception("FAILED | %s | unexpected error", track_label)
        return TrackOutcome("failed", _why(e))
    finally:
        # Whatever happened, the run dir gets a result. finish() keeps the first call, so
        # the detailed record written on the way through wins and this only fills the gap
        # left by an exception — which is precisely the run worth looking at afterwards.
        if recorder is not None:
            recorder.finish(
                url=track.url,
                gate_url=final_url,
                downloaded=downloaded,
                turns=len(results),
                terminal=terminal,
                steps={k: str(v) for k, v in results.items()},
            )
        if page:
            # A page belonging to a browser that has gone raises on close, which would
            # replace whatever is already on its way out with a less useful error.
            with contextlib.suppress(Exception):
                await page.close()
        # Never before the run has ended: giving a follow back mid-run takes it away from
        # the gate that is still checking for it.
        if keep_follows:
            pending_follows.hold(actions)
        else:
            await release_follows_taken(actions)
        # After the follows, never before: asyncio.wait_for's CancelledError bypasses
        # `except Exception` above, and a clean-up placed first would skip the release on
        # a cancelled track. Skipped for captcha/login_required (keep_follows) — the tab is
        # left for a person and the gate's own comment lands only once they finish; the
        # --dedupe-comments sweep catches those tracks later.
        if not keep_follows and gate_attempted:
            try:
                await keep_one_comment(context, track.url, apply=True)
            except Exception:
                # keep_one_comment already guards its own body; this is a second net so a
                # bug in it can never spend the track's own recorded outcome.
                logger.exception("Comment clean-up failed for %s", track_label)


class _BatchBrowser:
    """The batch's Chrome, replaceable mid-run by one on a new proxy exit."""

    context: BrowserContext

    def __init__(self, stack: contextlib.AsyncExitStack, *, forced: bool) -> None:
        self._stack = stack
        self._forced = forced

    async def open(self) -> None:
        self.context = await self._stack.enter_async_context(
            attached_browser(headed=True if self._forced else None)
        )
        # --pause forces a window regardless of config, and the login guard has to ask
        # about the browser it actually got, not the one the config asked for.
        await _ensure_logged_in(self.context, headed=bool(self._forced or HEADED))

    async def reopen_on_a_new_exit(self) -> None:
        if held := tabs_left_for_a_person(self.context):
            logger.warning("Closing %d tab(s) left open for you: %s", len(held), held)
        await self._stack.aclose()
        # Leaving the context keeps a Chrome with held tabs up, and reusing it keeps its exit.
        close_browser()
        await self.open()


async def _process_with_exit_swaps(
    browser: _BatchBrowser, track: TrackItem, *, pause: bool, sc_actions: bool
) -> TrackOutcome:
    swaps = 0
    while True:
        try:
            return await asyncio.wait_for(
                _process_track(browser.context, track, pause=pause, sc_actions=sc_actions),
                timeout=TRACK_TIMEOUT_SECONDS,
            )
        except BadExitError as e:
            if swaps == _MAX_EXIT_SWAPS:
                logger.error("FAILED | %s | %s", track.title or track.url, e)  # noqa: TRY400
                return TrackOutcome("failed", f"{e} ({swaps + 1} exits tried)")
            logger.warning("%s; restarting Chrome on a new one", e)
        swaps = await _swap_exit(browser, swaps)


async def _swap_exit(browser: _BatchBrowser, used: int) -> int:
    """Get a Chrome that can open SoundCloud; return the swaps used, failed ones included."""
    while True:
        used += 1
        try:
            await browser.reopen_on_a_new_exit()
        except (PlaywrightError, ChromeBringupError) as e:
            if used >= _MAX_EXIT_SWAPS:
                msg = "no new proxy exit could open SoundCloud"
                raise BrowserGoneError(msg) from e
            logger.warning("The new exit failed too: %s", _why(e))
        else:
            return used


async def _run_phase2(
    playlist_url: str,
    to_process: list[TrackItem],
    *,
    pause: bool = False,
    sc_actions: bool = False,
    outcome_record: run_record.RunRecord | None = None,
) -> None:
    """Run gate handler against each track via CDP-attached Chrome; track outcomes."""
    rec = outcome_record or run_record.RunRecord()
    rec.untried = len(to_process)
    validate_phase2_config()
    needs_attention: list[tuple[TrackItem, TrackOutcome]] = []

    async with contextlib.AsyncExitStack() as stack:
        browser = _BatchBrowser(stack, forced=pause or _laylo_ahead(to_process))
        await browser.open()
        # Before any track, so follows an earlier run held for a tab that has since been
        # dealt with do not sit on the account indefinitely.
        if sc_actions:
            await pending_follows.sweep()

        timed_out_in_a_row = 0
        for idx, track in enumerate(to_process, 1):
            logger.info("Phase 2 track %d/%d: %s", idx, len(to_process), track.url)
            with evidence.capture() as track_log:
                try:
                    outcome = await _process_with_exit_swaps(
                        browser, track, pause=pause, sc_actions=sc_actions
                    )
                except TimeoutError:
                    # Playwright's TimeoutError subclasses its own Error, not this one, so a
                    # bounded step timing out inside the track still lands on its own handler.
                    timed_out_in_a_row += 1
                    logger.warning(
                        "Gave up on %s after %ds — it stopped making progress.",
                        track.title or track.url,
                        TRACK_TIMEOUT_SECONDS,
                    )
                    outcome = TrackOutcome(
                        "manual_review", f"hung; no progress for {TRACK_TIMEOUT_SECONDS}s"
                    )
                except BrowserGoneError:
                    # Deliberately no record_state: this track and the ones after it were never
                    # tried, and writing "failed" would spend their retry budget on a browser
                    # crash rather than on anything the gates did.
                    logger.exception(
                        "Stopping: the browser went away with %d of %d tracks left. "
                        "They keep their current state and will be picked up next run.",
                        len(to_process) - idx + 1,
                        len(to_process),
                    )
                    break
                else:
                    timed_out_in_a_row = 0
            _tally(rec, track, outcome, remaining=len(to_process) - idx)
            if outcome.state != "done":
                needs_attention.append((track, outcome))
            if RESUME_ENABLED:
                record_state(
                    playlist_url,
                    track.url,
                    outcome.state,
                    reason=outcome.reason,
                    link=_download_link(track),
                )
            _keep_evidence(playlist_url, track, outcome, track_log)
            if timed_out_in_a_row >= _MAX_CONSECUTIVE_TIMEOUTS:
                # One hang is a bad gate; several running together is the browser itself,
                # and every track after it would burn the full timeout to reach the same
                # place. Their state is left alone, so the next run still has them.
                logger.error(
                    "Stopping: %d tracks in a row hung. Chrome is wedged — the remaining "
                    "%d keep their current state. Re-run once it has been restarted.",
                    timed_out_in_a_row,
                    len(to_process) - idx,
                )
                break
            if idx < len(to_process) and DELAY_SECONDS > 0:
                await asyncio.sleep(DELAY_SECONDS)

    _print_summary(rec.counts)
    _print_worklist(needs_attention)


_ATTENTION_STATES = frozenset({"captcha_pending", "manual_review", "failed", "login_required"})


def _item(track: TrackItem, state: str, reason: str) -> run_record.Item:
    return {"title": track.title or "", "url": track.url, "state": state, "reason": reason}


def _tally(
    rec: run_record.RunRecord, track: TrackItem, outcome: TrackOutcome, *, remaining: int
) -> None:
    rec.counts[outcome.state] += 1
    rec.untried = remaining
    if outcome.state in _ATTENTION_STATES:
        rec.needs_attention.append(_item(track, outcome.state, outcome.reason))


def _keep_evidence(
    playlist_url: str, track: TrackItem, outcome: TrackOutcome, log: evidence.TrackLog
) -> None:
    if outcome.state in _ATTENTION_STATES:
        evidence.collect(
            track,
            outcome.state,
            outcome.reason,
            link=_download_link(track),
            attempts=load_attempts(playlist_url).get(track.url, 0),
            log=log,
        )


def _gave_up_on(tracks: list[TrackItem], playlist_url: str) -> list[run_record.Item]:
    states = load_states(playlist_url)
    attempts = load_attempts(playlist_url, _links(tracks))
    reasons = load_reasons(playlist_url)
    return [
        _item(t, states[t.url], reasons.get(t.url, ""))
        for t in tracks
        if is_given_up_on(t.url, states, attempts)
    ]


def _print_worklist(items: list[tuple[TrackItem, TrackOutcome]]) -> None:
    """List what did not finish, and why, so the next run has somewhere to start."""
    if not items:
        return
    logger.info("Needs attention (%d):", len(items))
    for track, outcome in items:
        logger.info("  %-14s %s", outcome.state, track.title or track.url)
        if outcome.reason:
            logger.info("  %-14s   ↳ %s", "", outcome.reason)
        logger.info("  %-14s   %s", "", track.url.split("?")[0])
    logger.info("─" * 50)


def _print_summary(counts: dict[str, int]) -> None:
    """Print structured end-of-run summary."""
    logger.info("─" * 50)
    logger.info("✓  %d downloaded", counts["done"])
    logger.info("⊘  %d unsupported gate (skipped permanently)", counts["unsupported"])
    logger.info("⚠   %d captcha_pending (tabs open: see Chrome)", counts["captcha_pending"])
    logger.info("🔒  %d login_required (sign in yourself, then re-run)", counts["login_required"])
    logger.info("?   %d manual_review (gate variant — consider --record)", counts["manual_review"])
    logger.info("✗   %d failed", counts["failed"])
    logger.info("─" * 50)


async def _ensure_logged_in(context, *, headed: bool) -> None:  # noqa: ANN001
    """Navigate to SoundCloud and pause for manual login if signed out."""
    page = await context.new_page()
    try:
        await page.goto("https://soundcloud.com", wait_until="domcontentloaded", timeout=30_000)
        # The "Sign in" button is only present when logged out.
        sign_in = await page.query_selector("button:has-text('Sign in'), a:has-text('Sign in')")
        if sign_in is not None:
            # Waiting on stdin needs someone at the terminal AND a window to log in to.
            # An unattended headless batch has neither, and blocks here until killed —
            # which looks exactly like a run that is working, for as long as it is left.
            if not (sys.stdin.isatty() and headed):
                msg = (
                    "Not logged into SoundCloud and no way to ask: run with "
                    "TUNEWRANGLER_SC_HEADED=1 from a terminal and sign in, then re-run."
                )
                raise SoundCloudLoginRequiredError(msg)
            logger.warning(
                "Not logged into SoundCloud. Please log in in the open Chrome window, "
                "then press Enter here to continue."
            )
            await asyncio.to_thread(input, "")
        else:
            logger.info("SoundCloud session detected — continuing.")
    finally:
        await page.close()


async def main_async(
    limit: int | None = None,
    *,
    pause: bool = False,
    retry_unsupported: bool = False,
    sc_actions: bool = False,
) -> None:
    """Run one batch and leave last_run.json behind however it ends."""
    run_record.clear()
    rec = run_record.RunRecord()
    try:
        await _run_batch(
            rec,
            limit=limit,
            pause=pause,
            retry_unsupported=retry_unsupported,
            sc_actions=sc_actions,
        )
        rec.finished = True
    except BaseException as exc:
        rec.error = _why(exc)
        raise
    finally:
        rec.stopped_early = rec.untried > 0
        run_record.write(rec)


async def _run_batch(
    rec: run_record.RunRecord,
    *,
    limit: int | None,
    pause: bool,
    retry_unsupported: bool,
    sc_actions: bool,
) -> None:
    """Load config, run Phase 1 (API track list), then Phase 2 (stealth Playwright per track)."""
    validate_phase1_config()
    if not TUNEWRANGLER_SC_PLAYLIST_URL:
        msg = "TUNEWRANGLER_SC_PLAYLIST_URL is required"
        raise RuntimeError(msg)
    playlist_url = TUNEWRANGLER_SC_PLAYLIST_URL.strip()
    logger.info("Phase 1: extracting track URLs from playlist: %s", playlist_url)

    tracks = _load_tracks(playlist_url)
    _log_track_list(playlist_url, tracks)

    if not tracks:
        logger.info("No tracks to process; skipping Phase 2.")
        return

    if RESUME_ENABLED and not retry_unsupported:
        rec.gave_up = _gave_up_on(tracks, playlist_url)

    to_process = _get_tracks_to_process(tracks, playlist_url, retry_unsupported=retry_unsupported)
    if not to_process:
        logger.info("No tracks left to process (all already done or none found).")
        return

    if limit is not None:
        to_process = to_process[:limit]
        logger.info("--limit %d: processing %d track(s)", limit, len(to_process))

    await _run_phase2(
        playlist_url, to_process, pause=pause, sc_actions=sc_actions, outcome_record=rec
    )


async def _run_login_bootstrap() -> None:
    """Open SoundCloud in attached Chrome and wait for manual login."""
    logger.info("Login session will persist in: %s", CHROME_PROFILE_DIR)
    # A window is the whole point here: the user signs in by hand, maybe past an audio captcha.
    async with attached_browser(audible=True) as context:
        page = await context.new_page()
        await page.goto("https://soundcloud.com", wait_until="domcontentloaded", timeout=30_000)
        logger.info("Browser opened to SoundCloud for manual login.")
        logger.info("After login completes, press Enter here to close.")
        await asyncio.to_thread(input, "")
        await page.close()


def _run_one_shot(args: argparse.Namespace) -> bool:  # noqa: C901, PLR0912
    """Run whichever standalone tool the flags asked for. True if one ran."""
    if args.record:
        gate_name, url = args.record
        record(gate_name, url)
    elif args.inspect:
        asyncio.run(inspect_gate(args.inspect, args.track))
    elif args.sc_auth:
        from soundcloud_dl.soundcloud_auth import authorize  # noqa: PLC0415

        asyncio.run(authorize())
    elif args.authorize_owner:
        from soundcloud_dl.soundcloud_auth import authorize  # noqa: PLC0415

        asyncio.run(authorize(owner=True))
    elif args.laylo_forget:
        from soundcloud_dl import laylo_drops  # noqa: PLC0415

        key = laylo_drops.drop_key(args.laylo_forget)
        forgotten = laylo_drops.forget(key)
        logger.info("%s %s", "Forgot" if forgotten else "No record for", key)
    elif args.authorize_gmail:
        from soundcloud_dl.gmail_auth import authorize_gmail  # noqa: PLC0415

        asyncio.run(authorize_gmail())
    elif args.prune_playlist:
        from soundcloud_dl.playlist_prune import (  # noqa: PLC0415
            PruneError,
            UpdateUncertainError,
            prune_playlist,
        )

        try:
            asyncio.run(prune_playlist(apply=args.apply, allow_bulk=args.allow_bulk))
        except PruneError as exc:
            logger.error("Playlist not changed: %s", exc)  # noqa: TRY400
            sys.exit(1)
        except UpdateUncertainError as exc:
            logger.error("CHECK THE PLAYLIST: %s", exc)  # noqa: TRY400
            sys.exit(1)
    elif args.sc_do or args.sc_undo:
        from soundcloud_dl.soundcloud_actions import run_actions  # noqa: PLC0415

        asyncio.run(
            run_actions(args.sc_do or args.sc_undo, DOWNLOAD_COMMENT, undo=bool(args.sc_undo))
        )
    elif args.sc_probe:
        from soundcloud_dl.soundcloud_actions import probe_urls  # noqa: PLC0415

        asyncio.run(probe_urls(args.sc_probe))
    elif args.dedupe_comments:
        from soundcloud_dl.dedupe_comments import dedupe_all  # noqa: PLC0415

        asyncio.run(dedupe_all(apply=args.apply))
    elif args.jev:
        from soundcloud_dl.jev_pilot import run_jev_pilot  # noqa: PLC0415

        asyncio.run(
            run_jev_pilot(
                args.jev, track_url=args.track, pause=args.pause, sc_actions=args.sc_actions
            )
        )
    elif args.stop_chrome:
        from soundcloud_dl.chrome_bringup import stop_bot_chrome  # noqa: PLC0415
        from soundcloud_dl.config import CHROME_DEBUG_PORT  # noqa: PLC0415

        stop_bot_chrome(CHROME_PROFILE_DIR, CHROME_DEBUG_PORT)
    elif args.login:
        asyncio.run(_run_login_bootstrap())
    else:
        return False
    return True


def main() -> None:
    """Run Phase 1 then Phase 2; entrypoint for CLI."""
    args = _parse_args()
    log_level = logging.DEBUG if args.debug else logging.INFO
    setup_logging(level=log_level)
    if _run_one_shot(args):
        return
    asyncio.run(
        main_async(
            limit=args.limit,
            pause=args.pause,
            retry_unsupported=args.retry_unsupported,
            sc_actions=args.sc_actions,
        )
    )


if __name__ == "__main__":
    main()
