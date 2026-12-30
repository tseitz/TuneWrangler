#!/bin/bash
# Provisions the download droplet (Ubuntu 24.04, run as the sudo user that will own the job).
# Safe to re-run; it also updates Chrome for Testing to the current stable.
#
#   git clone https://github.com/tseitz/TuneWrangler ~/TuneWrangler && ~/TuneWrangler/scripts/droplet/setup.sh
#
# Then by hand: copy the soundcloud_dl part of .env (TUNEWRANGLER_SC_HEADED=1,
# TUNEWRANGLER_SC_DOWNLOAD_DIR=$HOME/inbox/soundcloud, TUNEWRANGLER_SC_CHROME_PATH=the chrome below,
# TUNEWRANGLER_SC_CHROME_PROFILE_DIR outside the repo, so a re-clone keeps the bot's logins)
# and the bot's oauth_token.json (never owner_token.json), make a "gdrive" rclone remote with
# scope = drive.file and the laptop remote's own client_id (a drive.file token reaches only what
# rclone made, which is all the job needs; publish the client's Google app to "In production", or its
# token dies after 7 days), and sign the bot in over VNC (deno task py --login).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
DENO_VERSION=$(sed -n 's/^deno = "\(.*\)"$/\1/p' "$REPO/.mise.toml")
[ -n "$DENO_VERSION" ] || { echo "no deno version in $REPO/.mise.toml" >&2; exit 1; }
# Root-owned: the AppArmor rule below lifts a sandbox limit for whatever binary sits at this path.
CHROME_ROOT=/opt/chrome-for-testing

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

sudo timedatectl set-timezone America/St_Thomas
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  xvfb x11vnc unzip git curl jq ffmpeg fonts-liberation fonts-noto-color-emoji \
  libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 libcairo2 libcups2t64 \
  libdbus-1-3 libdrm2 libgbm1 libglib2.0-0t64 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 \
  libxcomposite1 libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2 libvulkan1 xdg-utils >/dev/null

if [ "$("$HOME/.deno/bin/deno" --version 2>/dev/null | head -1 | cut -d' ' -f2)" != "$DENO_VERSION" ]; then
  mkdir -p "$HOME/.deno/bin"
  curl -fsSL -o "$tmp/deno.zip" "https://github.com/denoland/deno/releases/download/v$DENO_VERSION/deno-x86_64-unknown-linux-gnu.zip"
  unzip -oq "$tmp/deno.zip" -d "$HOME/.deno/bin"
fi
command -v uv >/dev/null || [ -x "$HOME/.local/bin/uv" ] || curl -LsSf https://astral.sh/uv/install.sh | sh
command -v rclone >/dev/null || curl -fsSL https://rclone.org/install.sh | sudo bash

ver=$(curl -fsS https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions.json | jq -r .channels.Stable.version)
if [ ! -d "$CHROME_ROOT/$ver" ]; then
  curl -fsSL -o "$tmp/cft.zip" "https://storage.googleapis.com/chrome-for-testing-public/$ver/linux64/chrome-linux64.zip"
  sudo mkdir -p "$CHROME_ROOT/$ver" && sudo unzip -oq "$tmp/cft.zip" -d "$CHROME_ROOT/$ver"
fi
sudo ln -sfn "$CHROME_ROOT/$ver" "$CHROME_ROOT/current"
echo "chrome: $CHROME_ROOT/current/chrome-linux64/chrome ($ver)"

# Ubuntu 24.04 blocks unprivileged user namespaces; without this Chrome dies with "No usable sandbox".
sudo tee /etc/apparmor.d/tunewrangler-chrome >/dev/null <<EOF
abi <abi/4.0>,
include <tunables/global>

profile tunewrangler-chrome $CHROME_ROOT/*/chrome-linux64/chrome flags=(unconfined) {
  userns,
  include if exists <local/tunewrangler-chrome>
}
EOF
sudo apparmor_parser -r /etc/apparmor.d/tunewrangler-chrome

# Gates run headed (Laylo needs it); VNC listens on localhost only — reach it with
# ssh -L 5901:localhost:5900, then vnc://localhost:5901.
sudo tee /etc/systemd/system/xvfb.service >/dev/null <<EOF
[Unit]
Description=Xvfb :99
[Service]
User=$USER
ExecStart=/usr/bin/Xvfb :99 -screen 0 1440x900x24 -nolisten tcp
Restart=always
[Install]
WantedBy=multi-user.target
EOF
sudo tee /etc/systemd/system/x11vnc.service >/dev/null <<EOF
[Unit]
Description=VNC on :99, localhost only
After=xvfb.service
Requires=xvfb.service
[Service]
User=$USER
ExecStart=/usr/bin/x11vnc -display :99 -localhost -rfbport 5900 -rfbauth $HOME/.vnc/passwd -forever -shared -noxdamage
Restart=always
[Install]
WantedBy=multi-user.target
EOF
if [ ! -f "$HOME/.vnc/passwd" ]; then
  mkdir -p "$HOME/.vnc"
  pass=$(head -c 256 /dev/urandom | LC_ALL=C tr -dc a-z0-9 | head -c 8)
  x11vnc -storepasswd "$pass" "$HOME/.vnc/passwd" >/dev/null 2>&1
  chmod 600 "$HOME/.vnc/passwd"
  echo "VNC password: $pass"
fi
sudo systemctl daemon-reload
sudo systemctl enable --now xvfb x11vnc

line="*/30 * * * * $REPO/scripts/droplet/nightly.sh >>$REPO/logs/nightly/cron.log 2>&1"
{ crontab -l 2>/dev/null | grep -vF "scripts/droplet/nightly.sh" || true; echo "$line"; } | crontab -
mkdir -p "$REPO/logs/nightly"
chmod 700 "$REPO/logs"
chmod 600 "$REPO/.env" "$REPO"/logs/soundcloud_dl/*token*.json 2>/dev/null || true
echo "cron: $line"
