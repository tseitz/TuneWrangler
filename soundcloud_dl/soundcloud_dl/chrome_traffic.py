"""What the bot Chrome sends around its proxy, and what it never loads at all."""

from __future__ import annotations

import hashlib
import json
import shutil
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

# Direct: the proxy bills per byte, and these serve files to anyone holding the URL.
# Never add page or API hosts — those challenge a datacenter IP.
PROXY_BYPASS = (
    "*.sndcdn.com",
    "*.soundcloud.cloud",
    "*.s3.amazonaws.com",
    "*.s3.*.amazonaws.com",
    "*.r2.cloudflarestorage.com",
    "*.r2.dev",
    "files.pl8list.com",
    "*.gvt1.com",
    "update.googleapis.com",
)

# Subdomains match too. Left off on purpose: cookielaw.org (SoundCloud's consent banner),
# connect.facebook.net (Facebook sign-in on gates).
BLOCKED_DOMAINS = (
    "33across.com",
    "adnxs.com",
    "adswizz.com",
    "adtrafficquality.google",
    "aditude.cloud",
    "aditude.io",
    "alb.reddit.com",
    "amazon-adsystem.com",
    "analytics.google.com",
    "analytics.tiktok.com",
    "analytics.yahoo.com",
    "appsflyersdk.com",
    "casalemedia.com",
    "clean.gg",
    "creativecdn.com",
    "criteo.com",
    "criteo.net",
    "crwdcntrl.net",
    "doubleclick.net",
    "eu-1-id5-sync.com",
    "fastclick.net",
    "google-analytics.com",
    "googlesyndication.com",
    "googletagmanager.com",
    "googletagservices.com",
    "htlbid.com",
    "id5-sync.com",
    "id5-tech.io",
    "moengage.com",
    "prodregistryv2.org",
    "pubmatic.com",
    "quantcount.com",
    "quantserve.com",
    "redditstatic.com",
    "rtbhouse.com",
    "rubiconproject.com",
    "scorecardresearch.com",
    "script.ac",
    "sentry.io",
    "sharethrough.com",
    "tiktokw.us",
)

BLOCKER_DIR_NAME = ".tunewrangler-blocker"


def is_blocked(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in BLOCKED_DOMAINS)


def _rules() -> list[dict[str, object]]:
    return [
        {
            "id": 1,
            "priority": 1,
            "action": {"type": "block"},
            "condition": {"requestDomains": list(BLOCKED_DOMAINS)},
        }
    ]


def write_blocker_extension(profile_dir: Path) -> Path:
    rules = json.dumps(_rules(), indent=1)
    # Folder named by its rules: the extension ID comes from the path, and Chrome may keep
    # an ID's old indexed ruleset.
    ext = profile_dir / f"{BLOCKER_DIR_NAME}-{hashlib.sha256(rules.encode()).hexdigest()[:8]}"
    for old in profile_dir.glob(f"{BLOCKER_DIR_NAME}*"):
        if old != ext:
            shutil.rmtree(old)
    ext.mkdir(parents=True, exist_ok=True)
    manifest = {
        "manifest_version": 3,
        "name": "TuneWrangler blocker",
        "version": "1",
        "permissions": ["declarativeNetRequest"],
        "declarative_net_request": {
            "rule_resources": [{"id": "blocked", "enabled": True, "path": "rules.json"}]
        },
    }
    (ext / "manifest.json").write_text(json.dumps(manifest))
    (ext / "rules.json").write_text(rules)
    return ext
