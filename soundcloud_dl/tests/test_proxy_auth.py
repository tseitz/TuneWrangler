"""Tests for proxy_auth: the extension that gives the bot Chrome its proxy credentials."""

from __future__ import annotations

import json
import stat

from soundcloud_dl import proxy_auth


def test_session_placeholder_is_filled_fresh_each_time():
    a = proxy_auth.session_username("user-US-{session}")
    b = proxy_auth.session_username("user-US-{session}")
    assert a.startswith("user-US-")
    assert a[len("user-US-") :].isdigit()
    assert a != b


def test_api_proxy_url_is_none_without_a_proxy():
    assert proxy_auth.http_proxy_url(None, ("u", "p")) is None


def test_api_proxy_url_without_credentials_gets_a_scheme():
    assert proxy_auth.http_proxy_url("p.example:80", None) == "http://p.example:80"
    assert proxy_auth.http_proxy_url("socks5://p.example:1080", None) == "socks5://p.example:1080"


def test_api_proxy_url_reuses_the_last_launch_session_and_escapes_credentials(monkeypatch):
    monkeypatch.setattr(proxy_auth, "_current_session", None)
    launched = proxy_auth.new_session("user-US-{session}")
    url = proxy_auth.http_proxy_url("p.example:80", ("user-US-{session}", "p@ss:w/rd"))
    assert url == f"http://{launched}:p%40ss%3Aw%2Frd@p.example:80"


def test_api_calls_before_any_launch_share_one_session(monkeypatch):
    monkeypatch.setattr(proxy_auth, "_current_session", None)
    auth = ("user-US-{session}", "pw")
    first = proxy_auth.http_proxy_url("p.example:80", auth)
    assert first == proxy_auth.http_proxy_url("p.example:80", auth)
    assert "{session}" not in first


def test_a_template_without_placeholder_is_used_as_is():
    assert proxy_auth.session_username("user-US-1") == "user-US-1"


def test_extension_carries_credentials_escaped_and_private(tmp_path):
    ext = proxy_auth.write_auth_extension(tmp_path, "user-US-7", 'pa"ss\\word')

    manifest = json.loads((ext / "manifest.json").read_text())
    assert "webRequestAuthProvider" in manifest["permissions"]

    js = (ext / "background.js").read_text()
    literal = js.split("const credentials = ", 1)[1].split(";\n", 1)[0]
    assert json.loads(literal) == {"username": "user-US-7", "password": 'pa"ss\\word'}
    assert stat.S_IMODE((ext / "background.js").stat().st_mode) == 0o600


def test_each_launch_gets_a_new_extension_folder_and_the_old_one_goes(tmp_path):
    old = proxy_auth.write_auth_extension(tmp_path, "u", "old")
    new = proxy_auth.write_auth_extension(tmp_path, "u", "new")
    assert new != old
    assert not old.exists()
    assert list(tmp_path.glob(".tunewrangler-proxy-auth*")) == [new]
    assert stat.S_IMODE(new.stat().st_mode) == 0o700
