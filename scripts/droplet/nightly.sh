#!/bin/bash
# Droplet half of the nightly job (cron, every 30 minutes): download, then hand everything to the
# laptop through Google Drive. The laptop's nightly pulls it with TUNEWRANGLER_SC_REMOTE set.
#
#   touch logs/nightly/pause    stop it
#   rm logs/nightly/droplet-$(date +%F)    run today again
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
LOGS="$REPO/logs/nightly"
SC_LOGS="$REPO/logs/soundcloud_dl"
REMOTE="${TUNEWRANGLER_SC_REMOTE:-gdrive:TuneWrangler}"
INBOX="$HOME/inbox/soundcloud"
MAX_ATTEMPTS=3
export PATH="$HOME/.deno/bin:$HOME/.local/bin:/usr/local/bin:$PATH" DISPLAY="${DISPLAY:-:99}"

mkdir -p "$LOGS" "$INBOX"
[ -e "$LOGS/pause" ] && exit 0
exec 9>"$LOGS/droplet.lock"
flock -n 9 || exit 0

today=$(date +%F)
day="$LOGS/droplet-$today"
log="$LOGS/$today.log"
find "$LOGS" -maxdepth 1 \( -name '20*' -o -name 'published-*' \) -mtime +30 -delete

upload() {
  # Each step returns its own failure: set -e is off inside a function called with ||.
  rclone move "$INBOX" "$REMOTE/inbox/soundcloud" --exclude "laylo/**" --exclude ".*" >>"$log" 2>&1 || return 1
  # Laylo folders stay here: a later track from the same drop is fetched into its folder.
  # So only files not sent before go up, or the laptop would get the whole folder every night.
  [ -d "$INBOX/laylo" ] || return 0
  touch "$LOGS/laylo-sent.txt" || return 1
  # A file name from a drop's zip could hold a newline and break this line-per-file list.
  (cd "$INBOX" && find laylo -type f ! -name '.*' ! -name '*[[:cntrl:]]*' | sort) >"$LOGS/laylo-now.txt" || return 1
  comm -13 "$LOGS/laylo-sent.txt" "$LOGS/laylo-now.txt" >"$LOGS/laylo-new.txt" || return 1
  [ -s "$LOGS/laylo-new.txt" ] || return 0
  rclone copy "$INBOX" "$REMOTE/inbox/soundcloud" --files-from "$LOGS/laylo-new.txt" >>"$log" 2>&1 || return 1
  sort -m -o "$LOGS/laylo-sent.txt" "$LOGS/laylo-sent.txt" "$LOGS/laylo-new.txt"
}

# The laptop takes a published record from today as final, so it goes up last, once settled.
publish() {
  # A batch deletes the record when it starts, so a run that died has none, and the laptop would
  # wait 12 hours for it.
  [ -e "$SC_LOGS/last_run.json" ] || printf '%s' "{\"version\":1,\"run_started_at\":\"$(date -Is)\",\"finished\":false,\"stopped_early\":false,\"error\":\"the droplet run died before finishing\",\"untried\":0,\"counts\":{\"done\":0,\"unsupported\":0,\"captcha_pending\":0,\"login_required\":0,\"manual_review\":0,\"failed\":0},\"needs_attention\":[],\"gave_up\":[]}" >"$SC_LOGS/last_run.json"
  rclone copyto "$SC_LOGS/track_index.json" "$REMOTE/state/track_index.json" >>"$log" 2>&1 &&
    rclone copyto "$SC_LOGS/last_run.json" "$REMOTE/state/last_run.json" >>"$log" 2>&1
}

# Before the run record: the laptop looks for it once it sees one from today. Losing it only
# costs a diagnosis, so it must not hold back the night's downloads.
upload_evidence() {
  local dir
  for dir in "$SC_LOGS"/evidence/*/; do
    [ -d "$dir" ] || continue
    # sync, not move: files left from this track's earlier failure would mislead the diagnosis.
    if rclone sync "$dir" "$REMOTE/evidence/$(basename "$dir")" >>"$log" 2>&1; then
      rm -rf "$dir"
    else
      echo "uploading $dir failed" >>"$log"
    fi
  done
}

# Runs on every poll of a settled day until Drive has taken it all. The download never reruns for
# this: that costs proxy bytes, an upload doesn't.
deliver() {
  [ -z "$(ls -A "$INBOX")" ] || upload || return 1
  [ -e "$LOGS/published-$today" ] && return 0
  upload_evidence
  publish || return 1
  touch "$LOGS/published-$today"
}

status=$(cat "$day" 2>/dev/null || echo 0)
[[ $status =~ ^([0-9]+|done|gave_up)$ ]] || status=0
# A last attempt that died before settling (a reboot, a crash) must not start another.
if [[ $status =~ ^[0-9]+$ ]] && [ "$status" -ge "$MAX_ATTEMPTS" ]; then
  status=gave_up
  echo gave_up >"$day"
fi
case "$status" in
  done | gave_up)
    deliver
    exit 0
    ;;
esac

cd "$REPO"
git pull --ff-only -q >>"$log" 2>&1 || echo "git pull failed; running the code already here" >>"$log"

attempts=$((status + 1))
echo "$attempts" >"$day"
rm -f "$LOGS/published-$today"
started=$(date +%s)
echo "== droplet download, attempt $attempts ($(date -Is))" >>"$log"
set +e
TUNEWRANGLER_SC_PLAYLIST_CACHE=0 timeout 3h deno task py --sc-actions >>"$log" 2>&1
code=$?
set -e
echo "[exit $code]" >>"$log"
# A Chrome left open (a reused one, a hand login) renders its page in software forever.
deno task py --stop-chrome >>"$log" 2>&1 || echo "stopping Chrome failed" >>"$log"
upload || echo "upload failed; the next poll tries again" >>"$log"

# The downloader exits 0 even when it stopped early, so its run record decides.
record_started=$(date -d "$(jq -r .run_started_at "$SC_LOGS/last_run.json")" +%s 2>>"$log" || echo 0)
clean=$(jq -r '.finished and (.stopped_early | not) and (.error == null)' "$SC_LOGS/last_run.json" 2>>"$log" || echo false)
[ "$record_started" -ge $((started - 1)) ] || clean=false
if [ "$code" = 0 ] && [ "$clean" = true ]; then
  echo done >"$day"
elif [ "$attempts" -ge "$MAX_ATTEMPTS" ]; then
  echo gave_up >"$day"
else
  exit 0
fi
deliver
