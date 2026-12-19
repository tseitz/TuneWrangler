"""Every SoundCloud API client goes through the bot Chrome's proxy."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from soundcloud_dl import config, playlist, proxy_auth, soundcloud_api, soundcloud_auth


class _Stop(Exception):
    pass


async def _open_api_client() -> None:
    async with soundcloud_api.api_client():
        pass


_CALLS = {
    "playlist token": lambda: playlist._get_access_token("id", "secret"),
    "playlist resolve": lambda: playlist._resolve_playlist("https://soundcloud.com/x/sets/y", "t"),
    "playlist page": lambda: playlist._fetch_next_page("https://api.soundcloud.com/p", "t"),
    "token exchange": lambda: soundcloud_auth._post_token({}),
    "whoami": lambda: soundcloud_auth._whoami("t"),
    "me id": lambda: soundcloud_auth._me_id("t"),
    "playlist owner": lambda: soundcloud_auth._playlist_owner_id("t"),
    "api client": lambda: asyncio.run(_open_api_client()),
}


@pytest.mark.parametrize("call", _CALLS.values(), ids=_CALLS.keys())
def test_soundcloud_clients_use_the_proxy(call, monkeypatch):
    monkeypatch.setattr(config, "CHROME_PROXY", "p.example:80")
    monkeypatch.setattr(config, "CHROME_PROXY_AUTH", ("u-US-{session}", "pw"))
    monkeypatch.setattr(proxy_auth, "_current_session", "u-US-42")
    monkeypatch.setattr(soundcloud_auth, "TUNEWRANGLER_SC_PLAYLIST_URL", "https://soundcloud.com/x")
    monkeypatch.setattr(soundcloud_api, "load_access_token", lambda *_: "t")
    seen: list[Any] = []

    def fake_client(*_args: Any, **kwargs: Any) -> None:
        seen.append(kwargs.get("proxy"))
        raise _Stop

    monkeypatch.setattr(httpx, "Client", fake_client)
    monkeypatch.setattr(httpx, "AsyncClient", fake_client)
    with pytest.raises(_Stop):
        call()
    assert seen == ["http://u-US-42:pw@p.example:80"]


def test_no_proxy_configured_means_direct(monkeypatch):
    monkeypatch.setattr(config, "CHROME_PROXY", None)
    assert config.soundcloud_proxy_url() is None
