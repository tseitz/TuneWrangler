"""The track's own file: asked for through the proxied API client, fetched without it."""

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from soundcloud_dl import soundcloud_api as api

DOWNLOAD_URL = "https://api.soundcloud.com/tracks/1/download"
TRACK = {"downloadable": True, "download_url": DOWNLOAD_URL, "title": "One"}
AUDIO = b"ID3" + b"\0" * 1_100_000


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch):
    """Record which client each request goes through; `location` is where the API redirects."""

    def _install(location: str) -> dict[str, list[httpx.Request]]:
        seen: dict[str, list[httpx.Request]] = {"api": [], "direct": []}
        real_client = httpx.AsyncClient

        def answer(request: httpx.Request) -> httpx.Response:
            if str(request.url) == DOWNLOAD_URL:
                return httpx.Response(302, headers={"location": location})
            return httpx.Response(200, content=AUDIO)

        def transport(route: str) -> httpx.MockTransport:
            def handle(request: httpx.Request) -> httpx.Response:
                seen[route].append(request)
                return answer(request)

            return httpx.MockTransport(handle)

        @contextlib.asynccontextmanager
        async def fake_api_client() -> AsyncIterator[httpx.AsyncClient]:
            async with real_client(
                headers={"Authorization": "OAuth secret"},
                follow_redirects=True,
                transport=transport("api"),
            ) as client:
                yield client

        def direct_client(**kwargs: object) -> httpx.AsyncClient:
            assert "proxy" not in kwargs
            return real_client(transport=transport("direct"), **kwargs)

        monkeypatch.setattr(api, "api_client", fake_api_client)
        monkeypatch.setattr(api.httpx, "AsyncClient", direct_client)
        return seen

    return _install


@pytest.mark.asyncio
async def test_the_file_skips_the_proxied_client_and_never_gets_the_token(wire, tmp_path: Path) -> None:
    media = "https://cf-media.sndcdn.com/abc?Policy=p&Signature=s"
    seen = wire(media)
    saved = await api.fetch_download(TRACK, tmp_path, "A - One")
    assert saved is not None
    assert saved.read_bytes() == AUDIO
    assert [str(r.url) for r in seen["api"]] == [DOWNLOAD_URL]
    assert [str(r.url) for r in seen["direct"]] == [media]
    assert "authorization" not in seen["direct"][0].headers


@pytest.mark.parametrize(
    ("sent", "saved_as"),
    [("../../x.wav", "x.wav"), ("/etc/x.wav", "x.wav"), ("..", "One.mp3"), ("09 One.mp3", "09 One.mp3")],
)
def test_a_path_in_the_sent_filename_is_dropped(sent: str, saved_as: str) -> None:
    assert api._filename_from(f'attachment; filename="{sent}"', TRACK) == saved_as


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "location", ["https://elsewhere.example/file", "https://evilsndcdn.com/file", "http://a.sndcdn.com/f"]
)
async def test_any_other_redirect_stays_on_the_proxied_client(wire, tmp_path: Path, location: str) -> None:
    seen = wire(location)
    assert await api.fetch_download(TRACK, tmp_path, "A - One") is not None
    assert seen["direct"] == []
