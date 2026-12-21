"""Resume support: persist per-track processing state per playlist."""

from __future__ import annotations

import json
import logging
import re
from typing import Literal, cast

from soundcloud_dl.config import get_processed_file
from soundcloud_dl.evidence import code_version

logger = logging.getLogger("soundcloud_dl.resume")

#: Track state. "done" and "unsupported" are skipped on re-runs; all others are retried.
TrackState = Literal[
    "done", "unsupported", "captcha_pending", "login_required", "manual_review", "failed"
]

#: States that should NOT be retried on re-run.
_SKIP_STATES: frozenset[str] = frozenset({"done", "unsupported"})

#: States worth another go, but not forever. A gate that stopped for a transient reason —
#: a slow page, a slide that did not render that time — succeeds on a later run. One that
#: wants a person cannot, and retrying it costs a minute of every batch from then on.
#: captcha_pending and login_required stay out: a person clears those by hand, and nothing
#: here would notice that they had.
_BUDGETED_STATES: frozenset[str] = frozenset({"manual_review", "failed"})
#: Our own connection being down. It says nothing about the gate, so it costs no try.
_OFFLINE_RE = re.compile(r"ERR_(?:PROXY|TUNNEL|INTERNET_DISCONNECTED|NETWORK_CHANGED|SOCKS)")
#: The first try, plus one in case it was a blip. After that the nightly diagnosis has it.
_MAX_ATTEMPTS = 2


def _entry_state(value: object) -> str | None:
    """The state from a stored entry, which is a bare string before attempts were kept."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        # Cast: ty narrows isinstance(x, dict) to dict[Unknown, Unknown], which rejects a
        # string-literal key. Same workaround as playlist_cache._item_to_track.
        state = cast("dict[str, object]", value).get("state")
        return state if isinstance(state, str) else None
    return None


def _entry_attempts(value: object) -> int:
    if isinstance(value, dict):
        attempts = cast("dict[str, object]", value).get("attempts")
        if isinstance(attempts, int):
            return attempts
    # A pre-migration entry has no count. Treating it as zero spends the budget from here
    # rather than retiring a track on the strength of runs nobody recorded.
    return 0


def _entry_reason(value: object) -> str:
    if isinstance(value, dict):
        reason = cast("dict[str, object]", value).get("reason")
        if isinstance(reason, str):
            return reason
    return ""


def _entry_link(value: object) -> str | None:
    """The download link the track had when recorded. None on entries from before it was kept."""
    if isinstance(value, dict):
        link = cast("dict[str, object]", value).get("link")
        if isinstance(link, str):
            return link
    return None


def _entry_code(value: object) -> str | None:
    """The downloader version that last tried it. None on entries from before it was kept."""
    if isinstance(value, dict):
        code = cast("dict[str, object]", value).get("code")
        if isinstance(code, str):
            return code
    return None


def load_reasons(playlist_url: str) -> dict[str, str]:
    """Why each track ended where it did, for the ones that said."""
    return _coerce_to_reason_map(_read_raw().get(_normalize_playlist_url(playlist_url)))


def _normalize_playlist_url(url: str) -> str:
    return url.rstrip("/")


def _read_raw() -> dict:
    path = get_processed_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("Could not read resume file %s: %s", path, e)
        return {}
    return data if isinstance(data, dict) else {}


def _coerce_to_state_map(entry: object) -> dict[str, str]:
    """Normalize a stored playlist entry to a state map, tolerating legacy list format."""
    if isinstance(entry, list):
        return {k: "done" for k in entry if isinstance(k, str)}
    if isinstance(entry, dict):
        states = ((k, _entry_state(v)) for k, v in entry.items() if isinstance(k, str))
        return {k: v for k, v in states if v is not None}
    return {}


def _coerce_to_attempt_map(entry: object) -> dict[str, int]:
    if not isinstance(entry, dict):
        return {}
    return {k: _entry_attempts(v) for k, v in entry.items() if isinstance(k, str)}


def _coerce_to_reason_map(entry: object) -> dict[str, str]:
    if not isinstance(entry, dict):
        return {}
    return {k: _entry_reason(v) for k, v in entry.items() if isinstance(k, str)}


def _coerce_to_link_map(entry: object) -> dict[str, str]:
    if not isinstance(entry, dict):
        return {}
    links = ((k, _entry_link(v)) for k, v in entry.items() if isinstance(k, str))
    return {k: v for k, v in links if v is not None}


def _coerce_to_code_map(entry: object) -> dict[str, str]:
    if not isinstance(entry, dict):
        return {}
    codes = ((k, _entry_code(v)) for k, v in entry.items() if isinstance(k, str))
    return {k: v for k, v in codes if v is not None}


def _entry(
    state: str, attempts: int, reason: str, link: str | None, code: str | None
) -> dict[str, object]:
    """One stored track record. The reason is omitted when there is nothing to say, so a
    file of successful tracks stays as readable as it was before reasons existed."""
    record: dict[str, object] = {"state": state, "attempts": attempts}
    if reason:
        record["reason"] = reason
    if link is not None:
        record["link"] = link
    if code is not None:
        record["code"] = code
    return record


def load_states(playlist_url: str) -> dict[str, str]:
    """
    Load track-state map for this playlist. Empty dict if none.

    Backward-compat: if the stored value is a list (old format), every entry
    is treated as "done".
    """
    data = _read_raw()
    key = _normalize_playlist_url(playlist_url)
    return _coerce_to_state_map(data.get(key))


def load_attempts(playlist_url: str, links: dict[str, str] | None = None) -> dict[str, int]:
    """How many times each track has landed in a state that is retried on a budget.

    `links` is each track's download link now. One that differs from the link its attempts were
    spent on starts again from zero: the artist has moved the download somewhere else. So does
    a track last tried by different downloader code, which may be the fix it was waiting for.
    """
    entry = _read_raw().get(_normalize_playlist_url(playlist_url))
    attempts = _coerce_to_attempt_map(entry)
    tried = _coerce_to_link_map(entry)
    moved = {u for u, link in (links or {}).items() if u in tried and tried[u] != link}
    current = code_version()
    codes = _coerce_to_code_map(entry)
    outdated = {u for u in attempts if codes.get(u) != current}
    return {u: 0 if u in moved | outdated else n for u, n in attempts.items()}


def all_track_urls() -> list[str]:
    """Every track URL ever recorded, across every playlist, query string stripped.

    --dedupe-comments' sweep target: a duplicate comment can be left by a gate rerun from
    any past run, not just the current playlist, so the sweep has to reach every track
    this bot has ever touched.
    """
    seen: dict[str, None] = {}
    for entry in _read_raw().values():
        for url in _coerce_to_state_map(entry):
            seen.setdefault(url.split("?", maxsplit=1)[0], None)
    return list(seen)


def normalize_track_url(url: str) -> str:
    return url.split("?", maxsplit=1)[0].rstrip("/")


def load_settled() -> dict[str, str]:
    """Normalized track URL -> "done" or "unsupported", across every playlist.

    A verdict belongs to the track, not the playlist it was seen in: moving the run to a
    different playlist must not re-run gates already settled elsewhere. "done" wins over
    "unsupported" when playlists disagree.
    """
    settled: dict[str, str] = {}
    for entry in _read_raw().values():
        for url, state in _coerce_to_state_map(entry).items():
            if state not in _SKIP_STATES:
                continue
            key = normalize_track_url(url)
            if settled.get(key) != "done":
                settled[key] = state
    return settled


def record_state(
    playlist_url: str,
    track_url: str,
    state: TrackState,
    reason: str = "",
    link: str | None = None,
) -> None:
    """Set the state for one track in this playlist; overwrites prior state.

    A budgeted state also bumps that track's attempt count, and any other state clears it:
    a track that got somewhere new has not spent an attempt on being stuck.

    The reason is kept alongside so a track that needs attention says what is wrong with
    it here, rather than only in a rotating log that ages the answer out.
    """
    path = get_processed_file()
    key = _normalize_playlist_url(playlist_url)
    try:
        data = _read_raw()
        entry = data.get(key)
        states = _coerce_to_state_map(entry)
        attempts = _coerce_to_attempt_map(entry)
        reasons = _coerce_to_reason_map(entry)
        links = _coerce_to_link_map(entry)
        codes = _coerce_to_code_map(entry)
        current = code_version()
        if codes.get(track_url) != current:
            attempts[track_url] = 0
        codes[track_url] = current
        if link is not None:
            if links.get(track_url, link) != link:
                attempts[track_url] = 0
            links[track_url] = link
        states[track_url] = state
        if state not in _BUDGETED_STATES:
            attempts[track_url] = 0
        elif not _OFFLINE_RE.search(reason):
            attempts[track_url] = attempts.get(track_url, 0) + 1
        reasons[track_url] = reason
        data[key] = {
            url: _entry(
                s, attempts.get(url, 0), reasons.get(url, ""), links.get(url), codes.get(url)
            )
            for url, s in states.items()
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except (OSError, TypeError) as e:
        logger.warning("Could not save resume file %s: %s", path, e)


def should_skip(
    track_url: str, states: dict[str, str], attempts: dict[str, int] | None = None
) -> bool:
    """True if a track should be skipped on this run based on its state."""
    return states.get(track_url) in _SKIP_STATES or is_given_up_on(track_url, states, attempts)


def is_given_up_on(
    track_url: str, states: dict[str, str], attempts: dict[str, int] | None = None
) -> bool:
    """True for a track skipped because it stayed stuck, rather than because it is done.

    Separate from should_skip so the run can name these: a gate nothing will raise again,
    and that only a person can decide to take further.
    """
    if attempts is None or states.get(track_url) not in _BUDGETED_STATES:
        return False
    return attempts.get(track_url, 0) >= _MAX_ATTEMPTS
