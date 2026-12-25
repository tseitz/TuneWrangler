---
name: run-tunewrangler
description: Run, test and drive TuneWrangler's main Deno tool, mainly the rename flow (deno task rM) and retag, against a throwaway music library. Use when asked to run rM, try a rename or parser change, see what a file would be named, check --apply, --auto, --suggest or retag, or confirm a change works without touching the real Collection.
---

# Run TuneWrangler

TuneWrangler's `rM` renames downloaded tracks and moves them into the DJ Collection. Drive it with
`.claude/skills/run-tunewrangler/driver.ts`, which runs the real `src/processors/renameMusic.ts` in
a sandbox: its own folders, `.env`, manifests and lock. Paths are relative to the repo root.

**Don't try a change out with `deno task rM`.** It reads `.env`, so `--apply`, `--auto` and
`--move` move real files into the real Collection.

The rest has its own skills: `run-soundcloud-dl`, `run-rekordbox`, `run-nightly`. Not covered
anywhere: `cF`, `ytRb`, `playlistImport`, `cli`, and SoundCloud credit checks (the sandbox has no
`track_index.json`).

## Prerequisites

Deno and FFmpeg at the versions in `.mise.toml`. No build step. Verified on macOS only.

## Run (agent path)

Check the whole flow (about 2 seconds; exits 1 if a check fails). It rebuilds the sandbox first, so
anything you dropped or edited there is lost:

```bash
deno run -A .claude/skills/run-tunewrangler/driver.ts smoke
```

Ask what one file would be named. This is the quickest check for a `parser.ts`, `confidence.ts` or
`sources.ts` change. iTunes and Beatport files are named from tags, so pass artist, album, title:

```bash
deno run -A .claude/skills/run-tunewrangler/driver.ts name downloaded "EsDeeKid - 4 Raws (Roto Flip).wav"
deno run -A .claude/skills/run-tunewrangler/driver.ts name itunes "02 Baby.m4a" "Four Tet" "Sixteen Oceans" "Baby"
```

`name` knows nothing about the Collection, so it never reports a duplicate. It shows the source's
extension; on apply, everything but MP3 becomes `.aiff`.

Step through a run, editing the manifest as the user would:

```bash
deno run -A .claude/skills/run-tunewrangler/driver.ts init
deno run -A .claude/skills/run-tunewrangler/driver.ts drop soundcloud "Some Artist - New Tune (VIP).wav"
deno run -A .claude/skills/run-tunewrangler/driver.ts rm
deno run -A .claude/skills/run-tunewrangler/driver.ts show
deno run -A .claude/skills/run-tunewrangler/driver.ts decide "downloaded/Dimly - Cliche.wav" apply "Dimly - Renamed.wav"
deno run -A .claude/skills/run-tunewrangler/driver.ts apply
deno run -A .claude/skills/run-tunewrangler/driver.ts tree
```

| Command | What it does |
| --- | --- |
| `init` | Wipes and rebuilds the sandbox: 9 tracks over all 5 sources, one already in the Collection |
| `drop <folder> <file> [artist album title]` | Adds a 1-second track, tagged if you pass tags |
| `rm [flags]` | Runs `rM` with those flags and passes its exit code through |
| `show [manifest]` | Each entry's decision, confidence, name and reasons |
| `decide <source/src> <decision> [name]` | Edits the newest manifest |
| `apply [manifest]` | `rM --apply`; refuses a manifest that points outside the sandbox |
| `retag [flags]` | Runs `retag` over the sandbox Collection; writes only with `--yes` |
| `tree` | Every sandbox file; Collection files with the tags they ended up with |

The sandbox is `$TMPDIR/tunewrangler-sandbox`. Set `TW_SANDBOX` to use another folder, for example
when two sessions run at once.

### Claude's second opinion

`claude` looks logged out in the sandbox, so `rm --auto` takes its fallback: `bandcamp`, `beatport`
and `itunes` entries wait as `review`. Add `--real-claude` for real calls (about $0.02 for the
sample tracks):

```bash
deno run -A .claude/skills/run-tunewrangler/driver.ts init
deno run -A .claude/skills/run-tunewrangler/driver.ts rm --suggest --real-claude
deno run -A .claude/skills/run-tunewrangler/driver.ts show
```

## Test

```bash
deno task test
```

This includes the corpus of names the user approved (`tests/corpus/`). Run it after any parser change.

## Gotchas

- **`--apply` ignores the environment's source and Collection folders.** It moves files between the
  folders written in the manifest, so overriding `TUNEWRANGLER_*_PATH` doesn't make a real manifest
  safe to apply. Only the driver's `apply` checks this.
- **Manifests, logs and `rm.lock` are relative to the working directory.** The driver runs `rM` from
  inside the sandbox; running it from the repo mixes test manifests in with the real ones.
- **mise's FFmpeg can't encode MP3** (`Automatic encoder selection failed`). It can copy MP3 audio,
  which is all `rM` needs. For a test MP3 use `drop`, which writes the frames itself.
- **An AIFF written by plain `ffmpeg -metadata` loses its artist.** Without `-write_id3v2 1` it
  keeps only the title, and a Beatport file then lands in `review` as "file has no artist tag".
- **The Lushreds sample is one of the examples in Claude's prompt.** Claude fixing it proves the
  call works, not that a prompt change helps. Use `drop` with a name that isn't in
  `src/core/suggest-examples.txt`.

## Troubleshooting

- **Exit 75**: the `Downloaded`, `iTunes`, `Collection` or `Backup` folder is missing, or another
  `apply` or `--auto` run holds the lock. Nothing changed. If a folder is missing, run `init`.
- **`rm --suggest` exits 2 with "claude CLI is not logged in"**: that's the sandbox's stand-in. Add
  `--real-claude`.
- **`rm --judge` fails with "requires a usable TYPESAFE_API_KEY"**: the driver doesn't pass your
  `.env` keys through, so `--judge` can't run here.
- **`name` exits 1 with "No artist found"**: the file name has no ` - ` and no remix credit, so `rM` would leave the file
  out of the manifest.
