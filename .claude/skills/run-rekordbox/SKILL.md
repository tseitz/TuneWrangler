---
name: run-rekordbox
description: Run, test and drive TuneWrangler's Rekordbox tool (deno task rb, rsp) against a throwaway master.db. Use when asked to run or try playlist create, sync-names, tag apply, tag undo or tag suggest, to check a change to rekordbox/ or its playlist JSON, or to see which playlists a change would build, without touching the real Rekordbox library.
---

# Run the Rekordbox tool

`deno task rb` writes smart playlists, tags and names into Rekordbox's `master.db`. Drive it with
`.claude/skills/run-rekordbox/driver.py`, which runs the real command against a fake home folder
holding its own encrypted `master.db`, Collection and backups. Paths are relative to the repo root.

**Don't try a change out with `deno task rb`.** Without `--dry-run` it writes to the real library.

Not covered: `backup restore`, `tag embed` and `tag evaluate`.

## Prerequisites

uv, plus Deno and FFmpeg at the versions in `.mise.toml`. No build step. macOS only. Rekordbox itself
isn't needed, and may be open for everything except `init --from-library`.

## Run (agent path)

Check everything (about 15 seconds; exits 1 if a check fails). It rebuilds the sandbox first:

```bash
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py smoke
```

Step through it. `rsp` takes whatever `deno task rb` takes:

```bash
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py init
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py \
  add "Ternion Sound - Lost.aiff" "Ternion Sound" "" "Lost" Halftime
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py rsp --dry-run playlist create --all
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py rsp sync-names
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py rsp sync-names --take-db "Dimly - Cliche" --yes
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py show Cliche
```

| Command | What it does |
| --- | --- |
| `init` | Wipes and rebuilds the sandbox: 4 tracks, one whose name differs from its file |
| `init --from-library` | Uses a copy of the real `master.db` and tagging caches instead |
| `rsp <args>` | Runs the real command; `rsp --rekordbox-open <args>` pretends Rekordbox is running |
| `show [text]` | Tracks with their tags, then the playlist tree |
| `add <file> <artist> <album> <title> [tags]` | Adds a 1-second track to the Collection and database |
| `manifest <id> <tags>` | Writes a tag manifest for one track, for `rsp tag apply`; prints its path |

The sandbox is `$TMPDIR/tunewrangler-rb-sandbox`; `TW_RB_SANDBOX` moves it. To try edited playlist
JSON without touching `rekordbox/playlist-data/`, point `TW_RB_PLAYLIST_DATA` at a copy. A tag must
already be in the repo's JSON to exist in the sandbox.

### On a copy of the real library

This is the way to see what a playlist or tagging change does to real tracks. Quit Rekordbox first;
the original is only read:

```bash
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py init --from-library
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py rsp --dry-run playlist create --all
uv run -q --project rekordbox python .claude/skills/run-rekordbox/driver.py rsp tag suggest --limit 10
```

`tag suggest` takes about a minute there. The next `init` or `smoke` replaces the copy.

## Test

```bash
deno task rb:test
deno task rb:audit
```

## Gotchas

- **pyrekordbox finds the library through `HOME`, when it is imported.** Changing `HOME` later does
  nothing. The driver sets it first, and refuses to go on if the database it opened isn't the
  sandbox's.
- **`sync-names` has no setting for its journal folder or lock.** Run by hand with only the folders
  overridden, it still writes to the real `logs/rekordbox/sync_names/`. The driver patches both.
- **pyrekordbox's tables can't be created as declared.** It marks nearly every column NOT NULL, while
  real rows have blanks. The driver lifts that before creating the database.
- **`sync-names` finds nothing after `--from-library`** (exit 1, "no Rekordbox tracks found"). The
  copied tracks point at the real Collection, and the sandbox's is empty.
- **`playlist create` over folders that already exist needs `--existing`.** Without a terminal it
  can't ask, so it refuses.

- **`tag apply` writes its log beside the manifest**, and the real `tag suggest --skip-applied` trusts
  those logs. So `rsp tag` refuses a manifest outside the sandbox.

## Troubleshooting

- **Exit 75**: only with `--rekordbox-open`. That's the tool refusing to write while Rekordbox runs.
- **`init --from-library` refuses**: Rekordbox is open. Quit it, or use plain `init`.
