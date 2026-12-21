"""Load environment and constants for SoundCloud free-download automation."""

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

from soundcloud_dl.proxy_auth import http_proxy_url

# Project root = TuneWrangler (parent of soundcloud_dl project dir)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
load_dotenv(_PROJECT_ROOT / ".env")
load_dotenv(Path.cwd() / ".env")


def _parse_int_env(name: str, default: int) -> int:
    val = os.getenv(name, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


# ── Phase 1: SoundCloud API ────────────────────────────────────────────────────
TUNEWRANGLER_SC_PLAYLIST_URL = os.getenv("TUNEWRANGLER_SC_PLAYLIST_URL")
#: The DJ Collection folder. A playlist track is pruned only once its file is here.
TUNEWRANGLER_DJMUSIC_PATH = os.getenv("TUNEWRANGLER_DJMUSIC_PATH")
SOUNDCLOUD_CLIENT_ID = os.getenv("SOUNDCLOUD_CLIENT_ID")
SOUNDCLOUD_CLIENT_SECRET = os.getenv("SOUNDCLOUD_CLIENT_SECRET")

SOUNDCLOUD_TOKEN_URL = "https://secure.soundcloud.com/oauth/token"  # noqa: S105
SOUNDCLOUD_API_BASE = "https://api.soundcloud.com"

# Must match a redirect URI registered on the SoundCloud app exactly, character for
# character, or the authorize step rejects the request before a sign-in is even offered.
SOUNDCLOUD_REDIRECT_URI = os.getenv("SOUNDCLOUD_REDIRECT_URI", "http://localhost:8080/callback")

# ── Judgment gate pilot (--jev) ────────────────────────────────────────────────
# Cross-cutting third-party key, not soundcloud_dl-specific — no TUNEWRANGLER_SC_ prefix,
# matching the SOUNDCLOUD_CLIENT_ID/SECRET precedent above.
TYPESAFE_API_KEY = os.getenv("TYPESAFE_API_KEY")

# ── Phase 2: Browser / gate form values ───────────────────────────────────────
# No default, and validated before any gate runs. A gate form belongs to a third party and
# the address typed into it is a real person's; a fallback here put one in the repo and sent
# it to every gate this was ever pointed at.
DOWNLOAD_EMAIL = os.getenv("TUNEWRANGLER_SC_EMAIL", "")
DOWNLOAD_NAME = os.getenv("TUNEWRANGLER_SC_NAME", "Tom")
DOWNLOAD_COMMENT = os.getenv("TUNEWRANGLER_SC_COMMENT", "🔥🔥🔥")
# Laylo only. No default, for the same reason as the email, and handed to Laylo's gate alone.
DOWNLOAD_PHONE = os.getenv("TUNEWRANGLER_SC_PHONE", "")
# Laylo RSVPs by email where a drop offers it, into the inbox --authorize-gmail reads.
# Deliberately not TUNEWRANGLER_SC_EMAIL: that address goes to every other gate.
LAYLO_EMAIL = os.getenv("TUNEWRANGLER_SC_LAYLO_EMAIL", "")

# Desktop-app OAuth client that reads the Google Voice texts forwarded to Gmail.
GMAIL_CLIENT_ID = os.getenv("TUNEWRANGLER_SC_GMAIL_CLIENT_ID")
GMAIL_CLIENT_SECRET = os.getenv("TUNEWRANGLER_SC_GMAIL_CLIENT_SECRET")

# Headed browser (visible window). Set TUNEWRANGLER_SC_HEADED=1 in .env. Off by default:
# a headed run raises its window on every turn to keep Chrome from throttling the tab,
# which takes focus off whatever else is on screen. The flows that need a human to look at
# the window ask for one directly, whatever this says.
HEADED = os.getenv("TUNEWRANGLER_SC_HEADED", "").lower() in ("1", "true", "yes")

# Headed with sound, for a run where someone will solve an audio captcha. Never in .env:
# gate pages autoplay their track, so a run left on it plays music to an empty room.
AUDIBLE = os.getenv("TUNEWRANGLER_SC_AUDIBLE", "").lower() in ("1", "true", "yes")

# ── Phase 2: Chrome bring-up (CDP attach) ─────────────────────────────────────
CHROME_PATH: str = os.getenv(
    "TUNEWRANGLER_SC_CHROME_PATH",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)

CHROME_DEBUG_PORT: int = _parse_int_env("TUNEWRANGLER_SC_CHROME_DEBUG_PORT", 9222)


def _parse_proxy_env(name: str) -> str | None:
    val = os.getenv(name, "").strip()
    if not val:
        return None
    if "@" in val:
        # Chrome ignores credentials in --proxy-server: the run would go out direct or
        # stall on an auth prompt nobody sees.
        msg = f"{name} must be host:port, no user:pass@ — use TUNEWRANGLER_SC_PROXY_USER/_PASSWORD"
        raise ValueError(msg)
    return val


# Bot Chrome's proxy, e.g. a residential one so a datacenter host isn't seen by its own IP.
CHROME_PROXY: str | None = _parse_proxy_env("TUNEWRANGLER_SC_PROXY")


def _parse_proxy_auth() -> tuple[str, str] | None:
    user = os.getenv("TUNEWRANGLER_SC_PROXY_USER", "").strip()
    password = os.getenv("TUNEWRANGLER_SC_PROXY_PASSWORD", "").strip()
    if not (user or password):
        return None
    if not (user and password and CHROME_PROXY):
        msg = (
            "TUNEWRANGLER_SC_PROXY_USER and TUNEWRANGLER_SC_PROXY_PASSWORD go together, "
            "and need TUNEWRANGLER_SC_PROXY"
        )
        raise ValueError(msg)
    return user, password


CHROME_PROXY_AUTH: tuple[str, str] | None = _parse_proxy_auth()


def soundcloud_proxy_url() -> str | None:
    """For SoundCloud API calls, so the account is seen from the same IP as the bot Chrome."""
    return http_proxy_url(CHROME_PROXY, CHROME_PROXY_AUTH)


_chrome_profile_env = os.getenv("TUNEWRANGLER_SC_CHROME_PROFILE_DIR", "").strip()
CHROME_PROFILE_DIR: Path = (
    Path(_chrome_profile_env).expanduser().resolve()
    if _chrome_profile_env
    else (_PROJECT_ROOT / "soundcloud_dl_chrome_profile").resolve()
)

# Optional download directory for browser-triggered downloads.
_download_dir = os.getenv("TUNEWRANGLER_SC_DOWNLOAD_DIR", "").strip()
DOWNLOAD_DIR: Path | None = Path(_download_dir).expanduser().resolve() if _download_dir else None

# Seconds between tracks (rate limiting).
try:
    DELAY_SECONDS = max(0.0, float(os.getenv("TUNEWRANGLER_SC_DELAY_SECONDS", "3")))
except ValueError:
    DELAY_SECONDS = 3.0

# ── Phase 2: Human-like timing ────────────────────────────────────────────────
# Random pause between Playwright actions (ms). Makes the bot look less robotic.
ACTION_DELAY_MIN_MS = _parse_int_env("TUNEWRANGLER_SC_ACTION_DELAY_MIN_MS", 300)
ACTION_DELAY_MAX_MS = _parse_int_env("TUNEWRANGLER_SC_ACTION_DELAY_MAX_MS", 900)

# Per-keystroke delay when filling text fields (ms).
TYPE_DELAY_MS = _parse_int_env("TUNEWRANGLER_SC_TYPE_DELAY_MS", 80)

# Scroll element into view before clicking (1 = enabled).
_scroll = os.getenv("TUNEWRANGLER_SC_SCROLL_BEFORE_CLICK", "1").strip()
SCROLL_BEFORE_CLICK = _scroll not in ("0", "false", "no")

# Seconds to wait after a SoundCloud track page load before interacting (SPA render time).
PAGE_LOAD_WAIT_SECONDS = max(0, _parse_int_env("TUNEWRANGLER_SC_PAGE_LOAD_WAIT", 3))

# How long one track gets before the run gives up on it and moves to the next.
#
# Every wait inside a track is bounded (expect_download 45s, goto 30s), yet a run still
# stopped dead for 50 minutes after saving a file — the event loop sat in select with
# nothing left to fire. Whatever await that was, no per-step timeout caught it, so the
# budget belongs here, around the whole track, where it holds regardless of the cause.
#
# A track usually takes 45-90s. Ten minutes is deliberately far above that: this exists to
# end a hang, not to cut short a slow gate or a 100 MB file on a cold external drive.
TRACK_TIMEOUT_SECONDS = max(60, _parse_int_env("TUNEWRANGLER_SC_TRACK_TIMEOUT_SECONDS", 600))

# ── Logging ────────────────────────────────────────────────────────────────────
# A plain FileHandler appends forever; this log once reached 84 MB, which made it useless
# to read back after a run. Generous while the gates are still being worked out, because
# the log is the only place a failure's reason is written in full — turn it down with
# TUNEWRANGLER_SC_MAX_LOG_MB / _LOG_BACKUPS once they are behaving.
MAX_LOG_BYTES = _parse_int_env("TUNEWRANGLER_SC_MAX_LOG_MB", 50) * 1024 * 1024
LOG_BACKUP_COUNT = _parse_int_env("TUNEWRANGLER_SC_LOG_BACKUPS", 10)

# ── Resume / cache ─────────────────────────────────────────────────────────────
_resume = os.getenv("TUNEWRANGLER_SC_RESUME", "1").strip().lower()
RESUME_ENABLED = _resume not in ("0", "false", "no")

_playlist_cache = os.getenv("TUNEWRANGLER_SC_PLAYLIST_CACHE", "1").strip().lower()
PLAYLIST_CACHE_ENABLED = _playlist_cache not in ("0", "false", "no")
PLAYLIST_CACHE_TTL_MINUTES = _parse_int_env("TUNEWRANGLER_SC_PLAYLIST_CACHE_TTL_MINUTES", 60)


# ── Path helpers ───────────────────────────────────────────────────────────────


def get_log_dir() -> Path:
    """Return soundcloud_dl logs directory (created if needed)."""
    log_dir = _PROJECT_ROOT / "logs" / "soundcloud_dl"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def get_debug_dir() -> Path:
    """Return debug screenshot directory (created if needed)."""
    debug_dir = get_log_dir() / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    return debug_dir


def get_runs_dir() -> Path:
    """Return per-run gate artifact directory (created if needed)."""
    runs_dir = get_log_dir() / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    return runs_dir


def get_evidence_dir() -> Path:
    """Return the directory of what failed tracks left behind (created if needed)."""
    evidence_dir = get_log_dir() / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    return evidence_dir


def get_processed_file() -> Path:
    """Path to JSON file storing processed track URLs per playlist (for resume)."""
    return get_log_dir() / "processed.json"


def get_last_run_file() -> Path:
    """Path to the record of how the last batch run ended."""
    return get_log_dir() / "last_run.json"


def get_pending_follows_file() -> Path:
    """Path to JSON file storing follows a run took but deliberately did not give back."""
    return get_log_dir() / "pending_follows.json"


def get_playlist_cache_file() -> Path:
    """Path to JSON file storing cached playlist track lists (by playlist URL)."""
    return get_log_dir() / "playlist_cache.json"


def get_token_file() -> Path:
    """Path to the user OAuth token store. Under logs/, which is gitignored."""
    return get_log_dir() / "oauth_token.json"


def get_manifest_dirs() -> list[Path]:
    """Where the Deno rename flow writes its manifests, and where approved ones are kept."""
    return [
        _PROJECT_ROOT / "logs" / "tunewrangler" / "manifests",
        _PROJECT_ROOT / "tests" / "corpus",
    ]


def get_playlist_backup_dir() -> Path:
    """Full track lists saved before each playlist prune, so a removal can be undone."""
    return get_log_dir() / "playlist_backups"


def get_owner_token_file() -> Path:
    """Token for the account that owns the playlist, which is not the bot account.

    Only the playlist prune uses it. Everything that follows, likes or comments stays on
    get_token_file(), so the owner's account never acts on a gate.
    """
    return get_log_dir() / "owner_token.json"


def get_gmail_token_file() -> Path:
    """Path to the Gmail read-only token store. Under logs/, which is gitignored."""
    return get_log_dir() / "gmail_token.json"


def get_laylo_drops_file() -> Path:
    """Path to JSON file storing each Laylo drop's submit/link/folder progress."""
    return get_log_dir() / "laylo_drops.json"


def get_laylo_tmp_dir() -> Path:
    """Scratch space for Laylo downloads, on local disk rather than the download dir."""
    return get_log_dir() / "laylo_tmp"


# ── Validation ─────────────────────────────────────────────────────────────────


def validate_phase1_config() -> None:
    """Raise if config required for Phase 1 (SoundCloud API) is missing."""
    if not TUNEWRANGLER_SC_PLAYLIST_URL or not TUNEWRANGLER_SC_PLAYLIST_URL.strip():
        msg = "TUNEWRANGLER_SC_PLAYLIST_URL is required. Set it in .env or the environment."
        raise RuntimeError(msg)
    if "soundcloud.com" not in TUNEWRANGLER_SC_PLAYLIST_URL:
        msg = "TUNEWRANGLER_SC_PLAYLIST_URL must be a SoundCloud URL."
        raise ValueError(msg)
    if not SOUNDCLOUD_CLIENT_ID or not SOUNDCLOUD_CLIENT_SECRET:
        msg = (
            "SOUNDCLOUD_CLIENT_ID and SOUNDCLOUD_CLIENT_SECRET are required for the API. "
            "Register an app at https://soundcloud.com/you/apps and set them in .env."
        )
        raise RuntimeError(msg)


def validate_gate_form_config() -> None:
    """Raise unless the values a gate form gets filled with are configured.

    Called by every path that drives a gate, because a missing address is only discovered
    when a form is already half-filled on someone else's site.
    """
    if not DOWNLOAD_EMAIL.strip():
        msg = (
            "TUNEWRANGLER_SC_EMAIL is required — gates ask for an email address, and there "
            "is deliberately no default. Set it in .env or the environment."
        )
        raise RuntimeError(msg)


def validate_phase2_config() -> None:
    """Raise if config required for Phase 2 (stealth Playwright) is invalid."""
    # No LLM required. Playwright + browser profile are enough.
    validate_gate_form_config()
    # Warn, never raise. An unreachable download dir means an unplugged drive far more
    # often than a typo, both save paths already fall back to the log directory, and
    # refusing to start is how a whole run is lost to a detachable disk.
    warn_if_download_dir_unreachable()


def validate_jev_config() -> None:
    """Raise if config required to drive a gate by judgment is missing.

    Both --jev and the main pipeline reach this: droploud and InfluencePlanner have no step
    list to fall back on. Checked before the gate is touched, because the client is built
    lazily and would otherwise fail partway through a run that had already spent follows.
    """
    validate_gate_form_config()
    if not TYPESAFE_API_KEY or not TYPESAFE_API_KEY.strip():
        msg = (
            "TYPESAFE_API_KEY is required to drive a judgment-based gate. "
            "Set it in .env or the environment."
        )
        raise RuntimeError(msg)
    warn_if_download_dir_unreachable()


def laylo_config_problem() -> str | None:
    """Return why a Laylo gate cannot run, or None when it can.

    Returns rather than raises so the caller can record the track as unsupported, which a
    run does not retry, instead of failed, which every run does.
    """
    missing = [
        name
        for name, value in (
            ("TUNEWRANGLER_SC_GMAIL_CLIENT_ID", GMAIL_CLIENT_ID),
            ("TUNEWRANGLER_SC_GMAIL_CLIENT_SECRET", GMAIL_CLIENT_SECRET),
        )
        if not (value or "").strip()
    ]
    if not (DOWNLOAD_PHONE.strip() or LAYLO_EMAIL.strip()):
        missing.append("TUNEWRANGLER_SC_LAYLO_EMAIL or TUNEWRANGLER_SC_PHONE")
    if missing:
        return f"laylo needs {', '.join(missing)}"
    return None


def warn_if_download_dir_unreachable() -> None:
    """Say up front that the download will land somewhere else. Never fatal.

    An unplugged external drive is the usual cause, and it is only discovered at save time
    — after a gate run has spent a real follow, like, repost and comment, and handed out an
    OAuth grant, none of which a re-run gets back. Warning beats raising because the
    fallback save works and losing the file to a hard error is the worse outcome.
    """
    if DOWNLOAD_DIR is None or DOWNLOAD_DIR.parent.exists():
        return
    logging.getLogger("soundcloud_dl.config").warning(
        "TUNEWRANGLER_SC_DOWNLOAD_DIR is unreachable (%s) — downloads will be saved to %s "
        "instead. Plug the drive in now if you want them filed properly.",
        DOWNLOAD_DIR.parent,
        get_log_dir() / "downloads",
    )
