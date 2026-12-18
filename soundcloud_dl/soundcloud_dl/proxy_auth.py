"""Proxy credentials for the bot Chrome, which --proxy-server cannot carry."""

from __future__ import annotations

import json
import os
import secrets
import shutil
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


def write_auth_extension(profile_dir: Path, username: str, password: str) -> Path:
    ext = profile_dir / EXTENSION_DIR_NAME
    ext.mkdir(parents=True, exist_ok=True)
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
    ext = profile_dir / EXTENSION_DIR_NAME
    if ext.exists():
        shutil.rmtree(ext)
