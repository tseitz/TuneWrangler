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
