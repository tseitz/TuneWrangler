---
name: run-nightly
description: Run, test and drive TuneWrangler's nightly job (deno task nightly) and failure diagnosis (deno task diagnose) in a sandbox. Use when asked to run or try the nightly, check a change to scripts/nightly.ts, its stages, retries, report or notification, simulate the droplet's downloads, or try the diagnosis, without touching the real Collection, playlist, Drive or Rekordbox.
---

# Run the nightly job

`scripts/nightly.ts` is polled every 30 minutes and runs download → rename → prune and tag, then
sends one notification. Drive it with `.claude/skills/run-nightly/driver.ts`, which runs the real
script in a copy of the repo. Paths are relative to the repo root.

- **Real:** `nightly.ts`, `rM --auto`, and rclone, with a plain folder as the droplet's Drive.
- **Stand-ins:** `py`, `rb`, `rb:tag` and `diagnose`, which print the lines the nightly reads; and the
  notification, the power source and `claude`.

**Don't try a change out with `deno task nightly --force`.** It starts today over for real: Drive,
the Collection, the playlist and Rekordbox.

Not covered: `scripts/droplet/nightly.sh` (it needs Linux) and the LaunchAgent. The stages have their
own skills: `run-tunewrangler`, `run-soundcloud-dl`, `run-rekordbox`.

## Prerequisites

Deno and FFmpeg at the versions in `.mise.toml`, and rclone. No build step. macOS only.

## Run (agent path)

Check a day of polls (about 2 seconds; exits 1 if a check fails). It rebuilds the sandbox first:

```bash
deno run -A .claude/skills/run-nightly/driver.ts smoke
```

The sandbox copies `src/` and `scripts/`, so **run `init` again after every code change**. Then step
through a night, here with Rekordbox open at first:

```bash
deno run -A .claude/skills/run-nightly/driver.ts init
deno run -A .claude/skills/run-nightly/driver.ts set apply 75
deno run -A .claude/skills/run-nightly/driver.ts poll
deno run -A .claude/skills/run-nightly/driver.ts show
deno run -A .claude/skills/run-nightly/driver.ts set apply 0
deno run -A .claude/skills/run-nightly/driver.ts poll
```

Run the day again with new files from the droplet:

```bash
deno run -A .claude/skills/run-nightly/driver.ts droplet "Some Artist - New Tune (VIP).wav"
deno run -A .claude/skills/run-nightly/driver.ts poll --force
deno run -A .claude/skills/run-nightly/driver.ts show
```

| Command | What it does |
| --- | --- |
| `init [--local-download]` | Wipes and rebuilds; the flag downloads with `py` instead of the droplet |
| `droplet [files]` | The droplet finishes a clean run today with these new files |
| `set <stand-in> <exit code>` | Makes a stand-in fail; run the driver with no arguments for the names |
| `set power <ac or battery>` | Changes the power source |
| `poll [--force]` | One poll; prints why it was skipped, or `ran` |
| `show` | Stages, report, notifications, Collection, and the log's path |

The sandbox is `$TMPDIR/tunewrangler-nightly-sandbox`; `TW_NIGHTLY_SANDBOX` moves it.

### Diagnosis

Runs the real `scripts/diagnose.ts --no-pr` on a sample failure, with a stand-in answer from
`claude`. It opens no PR and saves no verdict, but it does use the real clone: `git fetch`, and
`logs/nightly/diagnoses.json` to skip failures already looked at:

```bash
deno run -A .claude/skills/run-nightly/driver.ts diagnose
```

Pass an evidence folder, or one track's folder in it, to use a real failure (it works on a copy).
Without `.env` its private-value check knows little, so don't publish a fix it prints.
`--real-claude` asks Claude for real, up to $5 per cause; that path hasn't been tried here.

## Test

```bash
deno task test
```

## Gotchas

- **The notification and power check are fixed paths** (`/usr/bin/osascript`, `/usr/bin/pmset`), so
  changing `PATH` doesn't stop a real notification. `init` rewrites them in the copy, and refuses if
  `nightly.ts` no longer has them.
- **`diagnose` gets a cleared environment.** A variable set for the nightly never reaches it.
- **With a folder as the remote, the pull deletes the empty `inbox/`, and the next pull fails on it**
  ("directory not found"). Google Drive keeps it. `droplet` with no files puts it back.
- **Run records need local time.** The report compares the date in the text, so a UTC time written in
  the evening counts as tomorrow's and the download line goes blank.
- **`--force` ignores the battery**, so test the power check with a plain `poll`.

## Troubleshooting

- **download "rclone could not fetch the droplet's downloads"**: `poll --force` without a `droplet`
  first. See the `inbox/` gotcha.
- **"claude second opinion skipped" in the report**: expected; `claude` looks logged out here.
