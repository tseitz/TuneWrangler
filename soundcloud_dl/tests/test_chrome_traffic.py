"""Tests for chrome_traffic: what skips the proxy and what is never loaded."""

from __future__ import annotations

import json

import pytest

from soundcloud_dl import chrome_traffic


@pytest.mark.parametrize(
    "host",
    [
        "www.googletagmanager.com",
        "securepubads.g.doubleclick.net",
        "doubleclick.net",
        "Edge.Aditude.io",
    ],
)
def test_ad_hosts_are_blocked(host):
    assert chrome_traffic.is_blocked(host)


@pytest.mark.parametrize(
    "host",
    [
        "soundcloud.com",
        "api-v2.soundcloud.com",
        "www.google.com",
        "connect.facebook.net",
        "cdn.cookielaw.org",
        "notdoubleclick.net",
        "",
    ],
)
def test_pages_gates_and_lookalikes_are_not_blocked(host):
    assert not chrome_traffic.is_blocked(host)


@pytest.mark.parametrize("pattern", chrome_traffic.PROXY_BYPASS)
def test_no_page_host_skips_the_proxy(pattern):
    host = pattern.removeprefix("*.")
    assert not host.endswith(("soundcloud.com", "hypeddit.com", "droploud.com"))
    assert host != "pl8list.com"
    assert not chrome_traffic.is_blocked(host)


def test_blocker_extension_blocks_every_listed_domain(tmp_path):
    ext = chrome_traffic.write_blocker_extension(tmp_path)
    manifest = json.loads((ext / "manifest.json").read_text())
    assert "declarativeNetRequest" in manifest["permissions"]
    (resource,) = manifest["declarative_net_request"]["rule_resources"]
    (rule,) = json.loads((ext / resource["path"]).read_text())
    assert rule["action"] == {"type": "block"}
    assert rule["condition"]["requestDomains"] == list(chrome_traffic.BLOCKED_DOMAINS)


def test_a_changed_list_gets_a_new_folder_and_the_old_one_goes(tmp_path, monkeypatch):
    old = chrome_traffic.write_blocker_extension(tmp_path)
    assert chrome_traffic.write_blocker_extension(tmp_path) == old
    monkeypatch.setattr(chrome_traffic, "BLOCKED_DOMAINS", ("example.com",))
    new = chrome_traffic.write_blocker_extension(tmp_path)
    assert new != old
    assert list(tmp_path.glob(".tunewrangler-blocker*")) == [new]
