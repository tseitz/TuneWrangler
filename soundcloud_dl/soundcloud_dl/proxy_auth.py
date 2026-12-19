"""Proxy credentials for the bot Chrome, which --proxy-server cannot carry."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import urllib.parse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

EXTENSION_DIR_NAME = ".tunewrangler-proxy-auth"

_MANIFEST = {
    "manifest_version": 3,
    "name": "TuneWrangler proxy auth",
    "version": "1",
    "permissions": ["webRequest", "webRequestAuthProvider"],
    "host_permissions": ["<all_urls>"],
    "background": {"service_worker": "background.js"},
}

# A second challenge for the same request means the proxy refused the credentials, and
# answering it again would loop.
_BACKGROUND_JS = """
const credentials = __CREDENTIALS__;
const answered = new Set();
chrome.webRequest.onAuthRequired.addListener(
  (details, callback) => {
    if (!details.isProxy) {
      callback({});
      return;
    }
    if (answered.has(details.requestId)) {
      console.error("Proxy refused the credentials for", details.url);
      callback({cancel: true});
      return;
    }
    answered.add(details.requestId);
    callback({authCredentials: credentials});
  },
  {urls: ["<all_urls>"]},
  ["asyncBlocking"],
);
"""


def session_username(template: str) -> str:
    """Fill `{session}` with a number new to each launch, so one launch keeps one exit IP."""
    return template.replace("{session}", str(secrets.randbelow(10**9)))


_current_session: str | None = None


def new_session(template: str) -> str:
    """A fresh session username, which later API calls in this process share."""
    global _current_session  # noqa: PLW0603
    _current_session = session_username(template)
    return _current_session


def http_proxy_url(proxy: str | None, auth: tuple[str, str] | None) -> str | None:
    """The proxy URL for an HTTP client, on the same exit IP as the last Chrome launch."""
    if not proxy:
        return None
    scheme, _, hostport = proxy.rpartition("://")
    scheme = scheme or "http"
    if not auth:
        return f"{scheme}://{hostport}"
    user = _current_session or new_session(auth[0])
    creds = f"{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(auth[1], safe='')}"
    return f"{scheme}://{creds}@{hostport}"


def write_auth_extension(profile_dir: Path, username: str, password: str) -> Path:
    remove_auth_extension(profile_dir)
    # A new folder each launch: an unpacked extension's ID comes from its path, and Chrome keeps
    # running the service worker it cached for an ID (old credentials, old exit IP) even after
    # the file and the manifest version change.
    ext = profile_dir / f"{EXTENSION_DIR_NAME}-{secrets.token_hex(4)}"
    ext.mkdir(parents=True)
    ext.chmod(0o700)
    (ext / "manifest.json").write_text(json.dumps(_MANIFEST))
    js = _BACKGROUND_JS.replace(
        "__CREDENTIALS__", json.dumps({"username": username, "password": password})
    )
    fd = os.open(ext / "background.js", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(js)
    return ext


def remove_auth_extension(profile_dir: Path) -> None:
    """Take the credentials off disk once a launch no longer needs them."""
    for ext in profile_dir.glob(f"{EXTENSION_DIR_NAME}*"):
        shutil.rmtree(ext)
