# CLAUDE.md

Guidance for Claude Code working in this repository.

## Project Overview

TuneWrangler is a music file management tool with three components:

1. **Main tool** (Deno/TypeScript, `src/`): CLI that renames downloaded music files into a normalized `artist - album - title` format, manages playlists, converts formats, and analyzes a DJ collection.
2. **soundcloud_dl** (Python/uv, `soundcloud_dl/`): Automates SoundCloud free-download gates using Playwright + CDP attach. Pulls track URLs from the SoundCloud API, then drives a real Chrome instance through per-host gate handlers.
3. **rekordbox** (Python/uv, `rekordbox/`): Generates Rekordbox smart playlists from JSON in `rekordbox/playlist-data/` and writes them into `master.db`, with backup/restore. See `rekordbox/README.md` for the playlist methodology.

## Commands

### Deno (main tool)

```bash
deno task rM                       # rename music: dry-run, writes manifest
deno task rM --apply <manifest>    # apply approved entries from a manifest
deno task rM --auto                # dry run + claude second opinion + apply (unattended runs)
deno task rM --suggest             # dry run + claude second opinion, no apply
deno task rM --move                # legacy: parse + move all in one shot
deno task rM --prune [--keep N]    # list backup runs beyond the newest N (5); --yes deletes
deno task nightly [--force]        # one poll of the nightly job (see "Nightly job")
deno task diagnose [--no-pr]       # why downloads failed; opens PRs for our bugs (see "Nightly job")
deno task retag [--dir D] [--overwrite[-cosmetic]] [--yes]  # tags from `artist - album - title` names; dry run by default
deno task retag --only NAME        # only this file (repeatable); a name not in the folder is an error
deno task promote <manifest>       # copy manifest into tests/corpus/ as regression coverage
deno task promote --refresh        # lock in improvement targets the parser now gets right
deno task test                     # run all tests (unit + corpus regression)
deno task validate                 # validate config paths exist
deno task cF                       # convert FLACs
deno task ytRb                     # add M3U to YouTube playlist
deno task playlistImport           # import playlists
deno task cli                      # full CLI entry point
```

### soundcloud_dl (Python)

All Python tooling is wrapped as `deno task py:*` so everything runs from the
repo root and there's a single discoverable entry point. Always use these —
don't `cd soundcloud_dl/` and don't invoke `uv` directly:

```bash
deno task py                  # run the downloader (soundcloud-dl)
deno task py:test             # pytest
deno task py:check            # ty type-check
deno task py:lint             # ruff lint
deno task py:fmt              # ruff format (writes)
deno task py:fmt:check        # ruff format --check
```

The wrappers expand to `uv run --project soundcloud_dl <cmd>` — see `deno.json`.

### rekordbox (Python)

Same wrapper rule as above. Args go straight after the task name: `deno task rb playlist list`,
never `deno task rb -- ...` (the literal `--` reaches argparse and breaks it). Close Rekordbox
before anything that writes.

```bash
deno task rb --dry-run playlist create --all   # preview; no backup, no DB write
deno task rb playlist create --all             # backs up master.db, then writes
deno task rb playlist create --file daytime.json
deno task rb playlist list                     # also: validate --all | --file F
deno task rb backup create                     # also: list, restore, validate, delete, cleanup
deno task rb:audit            # offline check of playlist-data structure (no DB)
deno task rb:test             # pytest
deno task rb:check            # ty type-check
deno task rb:lint             # ruff lint
deno task rb:fmt              # ruff format (writes)
deno task rb:fmt:check        # ruff format --check
```

Global flags go before the subcommand: `--dry-run`, `-v`, `-q`, `--log-file`.

Tag exploration is read-only against Rekordbox and writes only to `logs/rekordbox/tagging/`
(`TUNEWRANGLER_RB_TAGGING_DIR`). Run in order; `embed` is resumable and takes hours:

```bash
deno task rb:tag embed [--limit N] [--retry-failed]   # Essentia embeddings + Discogs styles
deno task rb:tag evaluate                             # cross-validated per-tag scores
deno task rb:tag report                               # tracks.csv + crosstab.md
```

`rb:tag` exits 75 when Rekordbox is running (nothing written). `rb:tag apply --db-keep N` backs up
`master.db` alone and keeps the newest N copies instead of the pinned full-library zip;
`rb:tag suggest --skip-applied` leaves out tracks an earlier apply tagged, so one stripped by
hand isn't re-tagged.

Name sync keeps Collection file names (`TUNEWRANGLER_DJMUSIC_PATH`) and Rekordbox artist/album/title
in step. Neither side wins by default: a fix made in Rekordbox is as valid as the file name.

```bash
deno task rb sync-names                       # report drift; read-only, fine while Rekordbox runs
deno task rb sync-names --take-file STEM...   # set Rekordbox from these file names (--take-file-all)
deno task rb sync-names --take-db STEM...     # rename these files from Rekordbox
deno task rb sync-names --hold STEM           # leave a track out (--unhold puts it back)
```

Writes need `--yes`, refuse more than 20 tracks without `--allow-bulk`, snapshot `master.db`
(newest 5 kept) and journal every change under `logs/rekordbox/sync_names/`. A rename also
rewrites the track's analysis files, and every write retags the touched files from their names.
Colons are dropped and whitespace collapsed; two Unicode forms of the same text don't count as
drift. Exits 75 when Rekordbox is running or the Collection folder is missing.

## Rename workflow (the important one)

The `rename-music` flow is **dry-run first, apply second** — never `--move` or `--auto` unless the user explicitly asks for it. The goal is no manual review: the parser names files, Claude settles what the parser gets wrong, and `review` is left only for files neither can name. A misnamed file that slips into the Collection is acceptable; it gets fixed later from Rekordbox.

Applied files go **straight into the DJ Collection** (`TUNEWRANGLER_DJMUSIC_PATH`); there is no
`Renamed/` step. The human check is the manifest's `review` entries, which stay in the Downloaded
folder. A move never overwrites a file already in the Collection. `--apply`, `--auto` and `--move`
hold `logs/tunewrangler/rm.lock`, one run at a time. A missing folder (drive unplugged) or a held
lock exits **75** with nothing changed — a scheduler should retry later, not alert. `--auto` (dry
run, then apply the manifest it wrote) exists for the nightly job.

`rM` reads every source in one manifest. Each entry carries `source` (absent = `downloaded`) and
`src` relative to that source's folder; the manifest's `source_dirs` records the folders.

| Source | Folder | Naming |
| --- | --- | --- |
| `downloaded` | `TUNEWRANGLER_DOWNLOADED_PATH` root (files only) | parsed from the filename |
| `soundcloud` | `soundcloud/` under the root | parsed from the filename |
| `bandcamp` | `bandcamp/` under the root | artist-first, `NN` track number stripped |
| `beatport` | `beatport/` under the root | from tags |
| `itunes` | `TUNEWRANGLER_ITUNES_PATH`, recursive (`src` may nest) | from tags |

Other root subfolders are ignored and printed; `.zip/.m3u/.plist` are skipped; `rM` never unzips
or creates folders. A missing `soundcloud/`, `bandcamp/` or `beatport/` folder is a warning; a
missing root or `TUNEWRANGLER_ITUNES_PATH` exits 75. If `TUNEWRANGLER_SC_DOWNLOAD_DIR` is
set it must equal `<DOWNLOADED_PATH>soundcloud/`, or `rM` fails. Backups go under
`<run>/<source>/<src>` (the root stays flat) and never overwrite. Applying deletes the source
file for every source. A duplicate skip still in the Collection at apply time is backed up and
deleted from its source folder too ("duplicates cleared"), so it stops coming back every run.

`--auto` applies every source once Claude's second opinion has run. If `claude` is missing, logged
out, or every call fails, it warns, keeps the parser's names, and applies only `downloaded` and
`soundcloud` entries (`bandcamp`, `beatport` and `itunes` wait as `review`). `itunes` and
`beatport` entries are excluded from the corpus (their names come from tags). A new-format
manifest can't be read by older code, so promoting one is a one-way door.

### Claude second opinion (`--suggest`, always on in `--auto`)

`src/core/suggest.ts` sends every `apply`/`review` entry, in batches of 25, to `claude -p`
(Sonnet), with the rules and examples in `src/core/suggest-examples.txt` and any tags or
SoundCloud credits. Per entry:

- agrees (ignoring case, extension, accents, `&`/`x`) → parser's name kept; a `review` becomes `apply`
- confident rename → Claude's name, cleaned like the parser's, becomes `proposed` and is applied;
  the parser's stays in `parser_output`, so the corpus logs it as a parser bug to fix
- unsure but different → Claude's name is used, the decision is unchanged (a `review` stays one)
- the call failed → parser's name and decision unchanged
- a rename that adds a word not in the file's name, tags or credits, or isn't 2–3 parts, is
  refused and the parser's name kept — Claude may only reorder and clean up (this also stops a
  file name steering the batch)
- a Jev downgrade, or a SoundCloud credit still missing from the name, stays `review`
- in `--auto`, a purchase Claude never answered for (failed call, budget spent) waits as `review`

Each entry records a `suggestion` (outcome, name, why, cost). The call runs in an empty temp
folder with `--safe-mode`, `--setting-sources ""`, no tools and no MCP: a plain `claude -p` loads
the whole global config and multiplies the cost; the child also gets a cleared environment so an
`ANTHROPIC_API_KEY` can't switch billing. Calls time out after 3 minutes. Before changing the
prompt or examples, re-measure on corpus names the user approved as-is (any rename there is a
false positive). Env: `TUNEWRANGLER_CLAUDE_BIN` (found on
PATH or `~/.local/bin` otherwise), `TUNEWRANGLER_SUGGEST_MODEL` (`sonnet`),
`TUNEWRANGLER_SUGGEST_BATCH` (`25`), `TUNEWRANGLER_SUGGEST_MAX_USD` (`0.25` per call; the run
stops asking at 4x that).

```
1. deno task rM                       → writes logs/tunewrangler/manifests/rename-manifest-<ts>.json
                                        Each entry has confidence (high/medium/low) + decision (apply/review/skip)
2. User opens manifest, edits "decision" or "proposed" fields for low-confidence entries
3. deno task rM --apply <manifest>    → moves only entries with decision: "apply" into the Collection
                                        originals are copied to <backup>/<timestamp>_rename-music/ first
4. deno task promote <manifest>       → locks the batch into tests/corpus/ as regression tests
```

Confidence model lives in `src/core/confidence.ts`. Low-confidence triggers: 3-part filenames with bare remix keywords (FLIP/EDIT/DUB/etc. as the last segment), empty artist/title after parsing, mangled extensions (`.mp3` appearing twice), or artist duplicated across artist+album fields.

The corpus harness (`src/core/corpus_test.ts`) loads every promoted manifest and runs `parseDownloadedSong` against each entry. `proposed === parser_output` becomes a regression test; `proposed !== parser_output` (user override) is logged as a parser improvement target.

### Optional: `--judge` (Jev semantic review)

`deno task rM --judge` adds a second, advisory pass over the manifest: for every `apply` entry
and every duplicate-`skip` entry, Jev (TypeSafe's System One model) grades the parse against the
source filename and can downgrade the decision to `review` — it never upgrades one. Requires
`TYPESAFE_API_KEY` in `.env` (checked before any file IO); tune `TUNEWRANGLER_JUDGE_THRESHOLD`
(default `0.5`) and `TUNEWRANGLER_JUDGE_CONCURRENCY` (default `8`) there too. Judgment lives in
`src/core/judge.ts`, entirely separate from `confidence.ts` — it never touches `confidence` or
the parser.

**Corpus interaction:** `promote` and the corpus harness both filter to `decision === "apply"`,
so any entry Jev downgrades is excluded from the regression corpus — the feature systematically
removes the hardest cases, which are the ones most worth pinning. If you review a Jev downgrade
and decide it was actually fine, flip its `decision` back to `apply` before running `promote` so
it isn't lost to the corpus.

### SoundCloud credits

A file soundcloud_dl downloaded gets a `soundcloud` field on its manifest entry (from
`logs/soundcloud_dl/track_index.json`; `rM` prints how many entries matched). If SoundCloud credits
an artist, other than the uploader, that the proposed name leaves out, the entry drops from `apply` to
`review` with a `soundcloud credits <name>` reason (`src/core/soundcloudFacts.ts`). Like a Jev
downgrade, a flagged entry only reaches the corpus if you flip it back to `apply`.

When changing `parser.ts`, run `deno task test` and inspect the corpus output for entries where `proposed !== parser_output` — those are open improvement targets. If your change closes one (parser now matches the user's override), the corpus summary says how many now match; run `deno task promote --refresh` to convert them from "improvement target" to "regression test" so they stay locked in. Re-promoting a manifest does not do this — its `parser_output` is frozen at dry-run time.

## Nightly job

`scripts/nightly.ts`, run by the LaunchAgent `scripts/com.tseitz.tunewrangler.nightly.plist`
(install steps in its header) every 30 minutes and on every volume mount. Each poll passes a
gate, in order: `logs/nightly/pause` absent → on AC power (never on battery; lid can be shut) →
`TUNEWRANGLER_DOWNLOADED_PATH` and `TUNEWRANGLER_ITUNES_PATH` readable → `logs/nightly/run.lock` free → today's stages not all
settled. A skip writes `logs/nightly/gate.txt` and exits 0; an unreadable folder that isn't simply
missing (macOS blocks it, or its permission prompt goes unanswered for a minute) notifies and exits 1.

Stages, with per-day state in `logs/nightly/state.json`: **download** (`deno task py --sc-actions`
with the playlist cache off; done only when `last_run.json` says the batch finished) → **rename**
(`rM --auto`; exit 1 still counts, 75 retries) → **prune** (`--prune-playlist --apply`, never
`--allow-bulk`) and **tag** (`rb:tag embed`, `suggest --new-tag-precision 0.5 --skip-applied`,
`apply --yes --db-keep 7`; waits while Rekordbox is open). A failing stage is retried on later
polls, up to 3 attempts a day. A rename past 30 minutes is killed and retried
without costing an attempt, for up to 12 hours. Once download, rename and prune have settled, one macOS notification
goes out and `logs/nightly/<date>.md` gets the report; output from every stage is in
`logs/nightly/<date>.log` (kept 30 days). Once a day the report also counts tracks whose file name
and Rekordbox disagree (`rb sync-names`, read-only; never fails the night). Rekordbox import
stays manual, so a download is tagged on the first run after it's imported.

**Failure diagnosis.** `deno task diagnose` (`scripts/diagnose.ts`) runs once the core stages settle.
Each failed track leaves an evidence folder (`evidence.py`: its DEBUG log, last page, screenshots;
text redacted), which the droplet uploads to `<remote>/evidence`. Tracks that failed twice are
grouped by cause (gate host + state + reason), and up to 3 causes a night get one `claude -p`
session each. Its verdict: *our bug* (a PR on a `nightly-fix/` branch), *needs you* (the exact
step), *dead link*, or *unsure*. A captcha or sign-in is reported without a session. Results are in
`logs/nightly/diagnoses.json`; a cause is looked at again only when the link changes, a merged fix
didn't help, or (unsure or no working fix) once more and then after new downloader code.
The gate pages are untrusted and this repo is public, so keep these: the session has file tools
only, in a copy of the code (`diagnose_box.ts`); its code runs only under `sandbox-exec` (no
network, no home folder); a fix may touch only downloader source and `test_*.py`, needs a test that
fails without it, and is held back if it holds a private `.env` value; the script, not the session,
commits and opens the PR, and nothing merges it. A fix is proven only by the droplet's next run
after the merge. `--no-pr` prints the fix instead; add `--evidence DIR --commit REF` to replay an
old failure on old code. Env: `TUNEWRANGLER_DIAGNOSE_MODEL` (`opus`),
`TUNEWRANGLER_DIAGNOSE_MAX_USD` (`5` per cause).

**Download on the droplet.** With `TUNEWRANGLER_SC_REMOTE` set (`gdrive:TuneWrangler`, an rclone
remote), the download stage runs no Chrome: it `rclone move`s `<remote>/inbox` into
`logs/nightly/inbox/`, moves the files into `<DOWNLOADED_PATH>soundcloud/` (never overwriting;
a clash is parked in `logs/nightly/inbox/kept/<date>/`), and is done once
`<remote>/state/last_run.json` is from today; an unclean one is final, and it waits up to 12
hours for one. From the droplet's `track_index.json` it takes only soundcloud.com entries for
files now in that folder, never over a local entry: prune trusts those URLs. The droplet (`scripts/droplet/setup.sh` provisions it)
runs `scripts/droplet/nightly.sh` from cron every 30 minutes: up to 3 download attempts a day,
the bot Chrome shut down (`py --stop-chrome`) and files uploaded after each, the run record published only once the day settles. Laylo folders stay
on the droplet and only new files go up. Every laptop poll, even on battery, checks the published
record and sends one notification a day once its run started over 36 hours ago. The bot's SoundCloud token refreshes wherever it is used,
so only one machine should download. Unset the variable to download on the laptop again. The LaunchAgent
starts the real `deno` binary (in mise's install folder), not the mise shim: macOS ties access to the
external drive and the Music folder to the program launchd starts, and each mise upgrade counts as
a new one. That binary needs Full Disk Access; a deno upgrade asks again,
and moving to Deno 3 means editing the path in the plist.

## Architecture

### Deno/TypeScript (`src/`)

- **`src/cli/main.ts`** — CLI entry. Args parsed via `@std/cli/parse-args`. Commands registered in a record with metadata.
- **`src/cli/commands/`** — Command handlers. `index.ts` is a barrel of small handlers (`renameMusic`, `convertFlacs`, `addM3uToYoutube`, `playlistImport`, `validate`) that mostly delegate to a processor. `analyze.ts` and `logs.ts` are standalone handlers.
- **`src/processors/`** — `renameMusic.ts` is the manifest-driven flow over every source; the rest (`convertFlacs`, `addM3uToYoutubePlaylist`, `betterM3uSearch`, `analyzeDjCollection`) still use the older immediate-action pattern.
- **`src/core/parser.ts`** — `parseDownloadedSong()`: extracted parsing pipeline. Pure-ish entry point used by both `renameMusic` and the corpus tests. `parseBandcampSong()` handles Bandcamp's artist-first names (leading `NN` track number stripped).
- **`src/core/sources.ts`** — Scans each source folder and builds a `Song` per file: `buildSong()` parses names for downloaded/soundcloud/bandcamp, and names iTunes/Beatport files from their tags.
- **`src/core/confidence.ts`** — `scoreConfidence()`: returns `{level, reasons, decision}`.
- **`src/core/manifest.ts`** — `Manifest`/`ManifestEntry` types + `readManifest`/`writeManifest`. `parser_output` is immutable; `proposed` is user-editable.
- **`src/core/models/Song.ts`** — Song data model. Heavy mutation, regex-based methods (`checkRemix`, `checkFeat`, `checkWith`). Refactor target — see "Known tech debt" below.
- **`src/core/utils/`** — `common.ts` (move/cache/dedup/`validateConfiguration`), `logger.ts` (file-rotating), `unicode.ts`, `errors.ts`, `retry.ts`, `validation.ts`, `getYoutubeAuth.ts`.
- **`src/config/paths.ts`** — Every path comes from its `TUNEWRANGLER_*_PATH` variable in `.env`; no built-in defaults, so an unset one fails naming itself. `validate.ts` is the entry point for `deno task validate`.
- **`scripts/promote.ts`** — Copies an applied manifest into `tests/corpus/`.
- **`tests/corpus/`** — Promoted manifests, loaded automatically by the corpus test.

### Python (`soundcloud_dl/`)

- **`config.py`** — Loads `.env` from repo root. All settings via `TUNEWRANGLER_SC_*` env vars. Provides `get_log_dir()` (returns `logs/soundcloud_dl/`), `get_debug_dir()`, `get_processed_file()`, `get_playlist_cache_file()`.
- **`main.py`** — Entry. Phase 1 = pull track URLs from SoundCloud API. Phase 2 = iterate tracks through gate handlers in a CDP-attached Chrome.
- **`playlist.py`** — SoundCloud API: extracts track URLs from a playlist URL.
- **`chrome_bringup.py`** — Launches Chrome with `--remote-debugging-port`, attaches Playwright via CDP.
  `TUNEWRANGLER_SC_PROXY` sends it through a proxy; with `_PROXY_USER`/`_PROXY_PASSWORD` the
  credentials go in a generated extension (`proxy_auth.py`; needs Chrome for Testing), and
  `{session}` in the user name keeps one exit IP per launch. A few exits can't reach some hosts
  (`ERR_TUNNEL_CONNECTION_FAILED`), so `main.py` checks the gate's host before the SoundCloud
  actions and restarts Chrome on a new exit, up to twice per track.
  SoundCloud API calls (httpx: token, playlist, follow/like/repost/comment, prune) take the same proxy and the last launch's session.
  Media and asset CDNs skip the proxy
  (`chrome_traffic.py`, billed per byte), and every launch loads a blocker extension that drops
  ad and tracker hosts in all tabs.
- **`gate_handlers/`** — Per-host gate strategies. `base.py` defines `BaseGateHandler` with declarative steps (required/optional, depends_on). `__init__.py` maps URL hosts to handlers via `get_handler_for_url()`, with deferred imports. Every gate host routes to a Jev (judgment) handler in `jev.py`; an unregistered host falls back to one too. The only non-Jev route is `fanlink`, a link page that hands off to the real gate's handler. An unregistered host approves every SoundCloud consent screen; gaterush, InfluencePlanner and backstaged approve once per run (`oauth_approve_once`). Jev stops a run on a click cycle repeated 3 times (its confidence is not calibrated, so never gate on it), is never offered sign-in links (provider logins excepted), ends a gate that delivers a Google Drive folder as `unsupported` with the folder URL, and fetches a Dropbox file (`/scl/fi/`) that a gate opens in a new tab as the download. A droploud gate first checks droploud's session (`droploud_session.py`); signed out, it signs back in through "Continue with SoundCloud", approving only droploud's own grant, and if that fails the track ends `login_required`; after two failures (one, if SoundCloud is signed out too) later droploud gates in the run skip the attempt. The YAML step-list handlers (`hypeddit`, `toneden`, `followeb`, `pumpyoursound`) are still in the tree but unrouted — don't re-point a host at one. `captcha` and `oauth_popup` are shared helpers. Add a new host by subclassing `JevHandler` and registering it there.
- **`captcha.py`** — Detects Cloudflare/captcha walls; pauses for manual completion.
- **`resume.py`** — Records each URL's terminal state (`done`/`unsupported`/`captcha_pending`/`manual_review`/`failed`) in `logs/soundcloud_dl/processed.json`, per playlist. A track `done` or `unsupported` under any playlist is skipped on every playlist (`--retry-unsupported` lifts only the unsupported skip), so switching playlists doesn't redo settled gates. A `manual_review` or `failed` track is dropped after 2 tries, and gets 2 more if its download link or the downloader's code changes.
- **`playlist_cache.py`** — Caches playlist track lists in `logs/soundcloud_dl/playlist_cache.json` to skip API hits on re-runs.
- **`track_index.py`** — `record_track()` saves what SoundCloud reported (uploader, `metadata_artist`, `label_name`, url) in `logs/soundcloud_dl/track_index.json`, keyed by the filename stem a download is saved under. `deno task rM` reads it.
- **`playlist_prune.py`** — `deno task py --prune-playlist [--apply] [--allow-bulk]` removes tracks from `TUNEWRANGLER_SC_PLAYLIST_URL` once proven collected: a manifest `apply` entry links the track's URL to its approved name (a duplicate skip, to the file or same-run entry it matched; its `duplicate_of`), and that name (any extension) is in `TUNEWRANGLER_DJMUSIC_PATH`. Dry run by default; backs up the full track list to `logs/soundcloud_dl/playlist_backups/` before changing anything; refuses more than 20 removals of tracks never pruned before without `--allow-bulk` (emptying the playlist is fine). `logs/soundcloud_dl/prune_log.json` records each removal per playlist, so a track a stale SoundCloud client writes back counts as *returned* (exempt from the cap; 5+ in one run is flagged); `last_prune.json` records each run's result, errors included. Runs as the playlist **owner** (`--authorize-owner`, token in `logs/soundcloud_dl/owner_token.json`) — a different account from the bot token everything else uses.
- **`comment_guard.py`** — `keep_one_comment()`: after a gate run, deletes extra copies of the bot's own comment on a track (a gate rerun posts its comment box again on every attempt), keeping the lowest comment id. Only deletes a comment whose text matches the *current* `TUNEWRANGLER_SC_COMMENT` — one posted under an older value is left alone. `--dedupe-comments [--apply]` (`dedupe_comments.py`) sweeps every track ever processed the same way; dry run by default.
- **`gate_handlers/laylo.py`** — Laylo drops (`laylo.com`, a last-resort gate: any other gate on the track wins, and no SoundCloud follow/comment runs for it). RSVPs by email with `TUNEWRANGLER_SC_LAYLO_EMAIL` where the drop offers it, else by phone (`TUNEWRANGLER_SC_PHONE`, a Google Voice number forwarding texts to Gmail); either contact is only ever typed on laylo.com. A batch with a Laylo gate (known from the buy link or description) runs Chrome headed: headless RSVPs were accepted and never delivered. Laylo's own API answer decides what follows the click: a texted code (entered from Gmail), an accepted RSVP (any 2xx from `/rsvp` not saying `"success":false`), or nothing (left unrecorded for `manual_review`). The link then arrives by email or text; `gmail_inbox.py` reads it (Trash included) with the read-only token from `--authorize-gmail` (`logs/soundcloud_dl/gmail_token.json`). An email from a non-Laylo address (an artist's own domain) counts only if its `*.laylo.co` links name the drop's artist and no other. `laylo_drops.py` records each drop in `logs/soundcloud_dl/laylo_drops.json` once its RSVP is final, so a drop is never RSVP'd twice; it fetches the Dropbox link and keeps the whole folder under `<download dir>/laylo/<artist>-<slug>/` for review, copying in the one file matching the track (or the drop's only audio file). A track missing from
  a drop's folder re-fetches the link (at most every 12h; never for a deleted folder) and adds
  only new files: artists keep adding to one folder. `--laylo-forget <drop url>` clears a record.

### Python (`rekordbox/`)

- **`playlist-data/`** — JSON playlist definitions: one root file per folder (tag plus `Archive`
  exclusion); every lane root inherits `All` plus the lane list from
  `helpers/_lanes.json`, and a lane under `minTracks` matching tracks is skipped.
  `_`-prefixed files are inheritance bases, not playlists.
- **`core/playlist_manager.py`** — Reads the JSON, expands `base`/`link`, builds the playlist tree
  under the parent playlist (`TUNEWRANGLER_RB_PARENT_PLAYLIST`) via pyrekordbox. `core/database.py`
  wraps `~/Library/Pioneer/rekordbox/master.db`; nothing commits until the whole run succeeds.
- **`core/backup_manager.py`** — Zips the Pioneer library into `TUNEWRANGLER_RB_BACKUP_PATH` before
  every write (`playlist create` unless `--skip-backup` or `--dry-run`). Keeps the newest 10 of its
  own backups (marked inside each zip) and deletes older ones; other zips there are left alone.
  Only its own zips (metadata marker) are listed, restored or deleted. Backup and restore refuse
  while Rekordbox (or `rekordboxAgent`) runs. Restore takes a validated safety backup, stages the
  copy beside the live folders, then swaps by rename and renames the originals back on any
  failure. It refuses a symlinked folder or leftover `*.restoring-*`/`*.pre-restore-*` folders.
- **`core/config.py`** — Env-only (`TUNEWRANGLER_RB_*`, repo-root `.env`); no config file. CLI
  flags override env. An unset, blank or missing backup folder raises `ConfigurationError`.
- **`audit.py`** — `deno task rb:audit`: offline structure check of `playlist-data/` (leaf counts
  per context). The test suite pins its totals, so adding a genre means updating `tests/test_audit.py`.
- **`cli/`** — argparse entry (`rsp`): `playlist`, `backup` and `tag` subcommands. `tagging/` holds the embedding
  cache, evaluation and report; only `embed.py` imports essentia (extra `tagging`).

## Logs and state

All generated content lives under `logs/` (gitignored). Don't reintroduce a top-level `output/` directory — analysis CSVs go under `logs/tunewrangler/analysis/`.

```
logs/
├── tunewrangler/
│   ├── tunewrangler-YYYY-MM-DD.log         # rotating Deno logger
│   ├── manifests/
│   │   └── rename-manifest-<timestamp>.json # dry-run output
│   └── analysis/
│       └── *.csv                            # `analyze-dj` output
└── soundcloud_dl/
    ├── soundcloud_dl.log                   # Python stdlib logging
    ├── processed.json                      # resume state per playlist
    ├── playlist_cache.json                 # cached API responses
    └── debug/
        └── <track>.png                     # Playwright screenshots on failure
```

## Known tech debt

- **`Song.ts` is doing too many jobs** — model + parser + regex stack + normalizer + dedup state, all with mutation. Refactor target. Wait until `tests/corpus/` has 50+ entries before touching it (so changes are testable). The `parser.ts` extraction is the first step in this direction.
- **`checkRemix` has 7 near-identical regex branches** (REMIX/REFIX/FLIP/EDIT/BOOTLEG/REBOOT/DUB). Should be one data-driven loop.

## Conventions

- **Runtimes**: Deno and FFmpeg at the versions in `.mise.toml` (mise on the laptop; `scripts/droplet/setup.sh`
  reads the same file), Python 3.12.
- **Env vars**: Main tool uses `TUNEWRANGLER_*_PATH`; soundcloud_dl uses `TUNEWRANGLER_SC_*`; rekordbox uses `TUNEWRANGLER_RB_*` plus `TUNEWRANGLER_DJMUSIC_PATH` for `sync-names` (via the repo-root `.env`). soundcloud_dl always loads repo-root `.env` via its own config loader; on the Deno side only `rM`, `cli`, and `./tunewrangler` load it (via `--env-file`, needed for `--judge`'s `TYPESAFE_API_KEY`) — the other Deno tasks read only real environment variables. Template lives at `.env.example` (root).
- **Python tooling**: uv, ruff (line-length 100, select ALL minus D/COM812/ISC001), ty. `rekordbox/` uses a lenient ruff select (E,F,I,UP,B) for now; tighten later.
- **Markdown**: markdownlint enforced (`.markdownlint.json`). Lines under 100 chars; blank lines around code blocks and headers.
- **Commits**: Conventional (`feat:`, `fix:`, `refactor:`, etc.). **Land directly on `main`** — solo project, no feature branches unless explicitly requested.
- **Testing**: `deno task test` for the main tool (unit + regression corpus). `pytest` for soundcloud_dl. New rename-pipeline changes should add a corpus entry rather than handwritten tests where possible.
- **No summary docs**: Don't create post-task `*_SUMMARY.md` files. Document features in CLAUDE.md or README.md, not throwaway markdown.
- **Sandbox quirk**: Writes to the Google Drive cloud-mount path (`/Users/tseitz/Library/CloudStorage/...`) require running with `dangerouslyDisableSandbox: true`.
