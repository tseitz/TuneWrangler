/**
 * Drives the real `deno task rM` entry point against a throwaway music library.
 * Usage and commands: SKILL.md beside this file, or run it with no arguments.
 */
import { dirname, extname, fromFileUrl, join, resolve } from "@std/path";
import { walk } from "@std/fs";
import { buildEntry } from "../../../src/core/buildEntry.ts";
import { entryKey, type Manifest, readManifest, type Source, SOURCES, writeManifest } from "../../../src/core/manifest.ts";
import { isSkippedExtension } from "../../../src/core/sources.ts";
import { id3Flags, readTags, tagArgs, type TrackTags } from "../../../src/core/tagging.ts";
import { MusicCache } from "../../../src/core/utils/common.ts";

const REPO = resolve(dirname(fromFileUrl(import.meta.url)), "../../..");
const SANDBOX = resolve(Deno.env.get("TW_SANDBOX") ?? join(Deno.env.get("TMPDIR") ?? "/tmp", "tunewrangler-sandbox"));
const MARKER = join(SANDBOX, ".tunewrangler-sandbox");
const MANIFESTS = join(SANDBOX, "logs/tunewrangler/manifests");
const OFFLINE_CLAUDE = join(SANDBOX, "bin/claude-logged-out");

const FOLDERS: Record<Source | "collection" | "backup", string> = {
  downloaded: join(SANDBOX, "Downloaded"),
  soundcloud: join(SANDBOX, "Downloaded/soundcloud"),
  bandcamp: join(SANDBOX, "Downloaded/bandcamp"),
  beatport: join(SANDBOX, "Downloaded/beatport"),
  itunes: join(SANDBOX, "iTunes"),
  collection: join(SANDBOX, "Collection"),
  backup: join(SANDBOX, "Backup"),
};

const HELP = `driver.ts <command>       sandbox: ${SANDBOX}  (override: TW_SANDBOX)
  init                          wipe and rebuild the sandbox with sample tracks
  drop <folder> <file> [artist album title]
                                add a 1s track; folder: ${Object.keys(FOLDERS).join(", ")}
  rm [rM flags] [--real-claude] run rM in the sandbox (claude looks logged out unless --real-claude)
  show [manifest]               print a manifest's entries (default: newest)
  decide <source/src> <apply|review|skip> [new name]
                                edit the newest manifest, as the user would
  apply [manifest]              rM --apply (default: newest); refuses a manifest outside the sandbox
  retag [retag flags]           deno task retag over the sandbox Collection
  tree                          list the sandbox's files; Collection files with their tags
  name <source> <file> [artist album title]
                                what would rM call this file? No sandbox, no IO
  smoke                         init, dry run, edit, apply, then check the result`;

function fail(message: string): never {
  console.error(message);
  Deno.exit(2);
}

async function exists(path: string): Promise<boolean> {
  try {
    await Deno.lstat(path);
    return true;
  } catch (error) {
    if (error instanceof Deno.errors.NotFound) return false;
    throw error;
  }
}

async function requireSandbox(): Promise<void> {
  if (!await exists(MARKER)) fail(`No sandbox at ${SANDBOX}. Run: driver.ts init`);
}

/** The ffmpeg mise installs has no MP3 encoder. One second of empty 128 kbps frames, 417 bytes each. */
function silentMp3(): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(417 * 38);
  for (let at = 0; at < bytes.length; at += 417) bytes.set([0xff, 0xfb, 0x90, 0x00], at);
  return bytes;
}

async function drop(folder: string, file: string, tags?: TrackTags): Promise<void> {
  if (!(folder in FOLDERS)) fail(`Unknown folder "${folder}". One of: ${Object.keys(FOLDERS).join(", ")}`);
  const root = FOLDERS[folder as keyof typeof FOLDERS];
  const path = join(root, file);
  if (!path.startsWith(`${root}/`)) fail(`"${file}" would land outside ${root}`);
  await Deno.mkdir(dirname(path), { recursive: true });
  if (isSkippedExtension(path)) return await Deno.writeTextFile(path, "");
  const mp3 = extname(path).toLowerCase() === ".mp3";
  const source = mp3 ? ["-f", "mp3", "-i", "pipe:0", "-c", "copy"] : ["-f", "lavfi", "-i", "sine=frequency=220:duration=1"];
  const child = new Deno.Command("ffmpeg", {
    args: ["-v", "error", ...source, ...(tags ? tagArgs(tags) : []), ...id3Flags(extname(path)), "-y", path],
    stdin: "piped",
    stdout: "null",
    stderr: "piped",
  }).spawn();
  const stdin = child.stdin.getWriter();
  if (mp3) await stdin.write(silentMp3());
  await stdin.close();
  const out = await child.output();
  if (!out.success) throw new Error(`ffmpeg could not write ${path}: ${new TextDecoder().decode(out.stderr)}`);
}

async function init(): Promise<void> {
  if (await exists(SANDBOX)) {
    if (!await exists(MARKER)) fail(`${SANDBOX} exists and is not a sandbox this driver made; not touching it`);
    await Deno.remove(SANDBOX, { recursive: true });
  }
  for (const dir of [...Object.values(FOLDERS), dirname(OFFLINE_CLAUDE), join(FOLDERS.downloaded, "Old Stuff")]) {
    await Deno.mkdir(dir, { recursive: true });
  }
  await Deno.writeTextFile(MARKER, "");
  await Deno.writeTextFile(join(SANDBOX, ".env"), [
    `TUNEWRANGLER_DOWNLOADED_PATH="${FOLDERS.downloaded}/"`,
    `TUNEWRANGLER_ITUNES_PATH="${FOLDERS.itunes}/"`,
    `TUNEWRANGLER_DJMUSIC_PATH="${FOLDERS.collection}/"`,
    `TUNEWRANGLER_BACKUP_PATH="${FOLDERS.backup}/"`,
    "",
  ].join("\n"));
  await Deno.writeTextFile(OFFLINE_CLAUDE, `#!/bin/sh\necho '{"loggedIn":false}'\n`, { mode: 0o755 });

  await Promise.all([
    drop("collection", "Gunpoint - Oh Ya.aiff"),
    drop("downloaded", "Gunpoint - Oh Ya.wav"),
    drop("downloaded", "Dimly - Cliche.wav"),
    drop("downloaded", "FOSSILS - FTP.mp3"),
    drop("downloaded", "EsDeeKid - 4 Raws (Roto Flip).wav"),
    drop("downloaded", "Lil Pimp - Cook Crack on da Stove - Lushreds Remix.wav"),
    drop("downloaded", "artwork.zip"),
    drop("soundcloud", "Noctiil - Noctiil & Jawnsin - BODY.wav"),
    drop("bandcamp", "Skee Mask - Compro - 03 Rev8617.wav"),
    drop("beatport", "19283746_Track.aiff", { artist: "Chris Lake, ANITA B QUEEN", album: "La Noche", title: "La Noche (Original Mix)" }),
    drop("itunes", "Four Tet/Sixteen Oceans/02 Baby.m4a", { artist: "Four Tet", album: "Sixteen Oceans", title: "Baby" }),
  ]);
  console.log(`Sandbox ready: ${SANDBOX}`);
}

const runRename = (flags: string[], options = {}) => runScript("renameMusic.ts", flags, options);

async function runScript(
  script: string,
  flags: string[],
  { realClaude = false, quiet = false }: { realClaude?: boolean; quiet?: boolean } = {},
): Promise<{ code: number; output: string }> {
  await requireSandbox();
  // A cleared environment and the sandbox's own .env: nothing here can name the real library.
  const env: Record<string, string> = {};
  for (const key of ["HOME", "PATH", "USER", "TMPDIR", "LANG"]) {
    const value = Deno.env.get(key);
    if (value) env[key] = value;
  }
  if (!realClaude) env.TUNEWRANGLER_CLAUDE_BIN = OFFLINE_CLAUDE;
  const out = await new Deno.Command(Deno.execPath(), {
    args: [
      "run", "-A", "--config", join(REPO, "deno.json"), `--env-file=${join(SANDBOX, ".env")}`,
      join(REPO, "src/processors", script), ...flags,
    ],
    cwd: SANDBOX, // manifests, logs and rm.lock are cwd-relative
    clearEnv: true,
    env,
  }).output();
  const output = new TextDecoder().decode(out.stdout) + new TextDecoder().decode(out.stderr);
  if (!quiet) console.log(output.replace(/\n-{34}\n\n?/g, ""));
  return { code: out.code, output };
}

async function newestManifest(): Promise<string> {
  await requireSandbox();
  const names = await exists(MANIFESTS) ? [...Deno.readDirSync(MANIFESTS)].map((f) => f.name).sort() : [];
  if (names.length === 0) fail("No manifest yet. Run: driver.ts rm");
  return join(MANIFESTS, names.at(-1)!);
}

/** --apply moves files in the manifest's own folders, whatever the environment says. */
async function assertSandboxManifest(path: string): Promise<Manifest> {
  const manifest = await readManifest(path);
  const folders = [manifest.source_dir, manifest.move_dir, manifest.cache_dir, ...Object.values(manifest.source_dirs ?? {})];
  const outside = folders.filter((dir) => !resolve(dir).startsWith(`${SANDBOX}/`));
  if (outside.length > 0) fail(`Refusing to apply ${path}: it points outside the sandbox at ${[...new Set(outside)].join(", ")}`);
  return manifest;
}

async function show(path?: string): Promise<void> {
  const file = path ?? await newestManifest();
  console.log(file);
  for (const e of (await readManifest(file)).entries) {
    console.log(`\n${e.decision.toUpperCase().padEnd(6)} ${e.confidence.padEnd(6)} ${entryKey(e)}\n    -> ${e.proposed}`);
    if (e.parser_output !== e.proposed) console.log(`    parser said: ${e.parser_output}`);
    for (const reason of e.reasons) console.log(`    · ${reason}`);
  }
}

async function decide(key: string, decision: string, name?: string): Promise<void> {
  const path = await newestManifest();
  const manifest = await readManifest(path);
  if (!["apply", "review", "skip"].includes(decision)) fail(`Decision must be apply, review or skip, not "${decision}"`);
  if (!manifest.entries.some((e) => entryKey(e) === key)) {
    fail(`No entry "${key}". Entries:\n${manifest.entries.map((e) => `  ${entryKey(e)}`).join("\n")}`);
  }
  const entries = manifest.entries.map((e) =>
    entryKey(e) === key ? { ...e, decision: decision as typeof e.decision, proposed: name ?? e.proposed } : e
  );
  const draft = join(SANDBOX, "manifest-draft.json");
  await writeManifest(draft, { ...manifest, entries });
  try {
    await readManifest(draft); // rM's own validation, before the good manifest is replaced
  } catch (error) {
    await Deno.remove(draft);
    fail(`rM would refuse that edit: ${error instanceof Error ? error.message : error}`);
  }
  await Deno.rename(draft, path);
  console.log(`${key}: ${decision}${name ? ` as "${name}"` : ""}`);
}

async function tree(): Promise<void> {
  await requireSandbox();
  const paths: string[] = [];
  for await (const file of walk(SANDBOX, { includeDirs: false })) paths.push(file.path);
  for (const path of paths.sort()) {
    const shown = path.slice(SANDBOX.length + 1);
    if (!path.startsWith(`${FOLDERS.collection}/`)) {
      console.log(shown);
      continue;
    }
    const { artist, album, title } = await readTags(path);
    console.log(`${shown}   [artist=${artist} | album=${album} | title=${title}]`);
  }
}

function name(source: string, file: string, tags?: TrackTags): void {
  if (!(SOURCES as readonly string[]).includes(source)) fail(`Source must be one of: ${SOURCES.join(", ")}`);
  if (isSkippedExtension(file)) fail(`rM skips ${extname(file) || "files with no extension"}`);
  const result = buildEntry({ source: source as Source, src: file, dir: "/nonexistent/", tags }, new MusicCache());
  if (!result) Deno.exit(1);
  const { proposed, confidence, decision, reasons } = result.entry;
  console.log(JSON.stringify({ proposed, confidence, decision, reasons }, null, 2));
}

async function smoke(): Promise<void> {
  const problems: string[] = [];
  const check = (label: string, ok: boolean) => {
    console.log(`${ok ? "ok  " : "FAIL"} ${label}`);
    if (!ok) problems.push(label);
  };
  const collection = () => [...Deno.readDirSync(FOLDERS.collection)].map((f) => f.name);

  await init();
  const dry = await runRename([], { quiet: true });
  check("dry run exits 0", dry.code === 0);
  if (dry.code !== 0) {
    console.error(dry.output);
    Deno.exit(1);
  }
  check("dry run moved nothing", collection().length === 1 && await exists(join(FOLDERS.downloaded, "Dimly - Cliche.wav")));
  const { entries } = await readManifest(await newestManifest());
  check("every source is in the manifest", SOURCES.every((s) => entries.some((e) => (e.source ?? "downloaded") === s)));
  check("the track already in the Collection is a skip", entries.find((e) => e.src === "Gunpoint - Oh Ya.wav")?.decision === "skip");

  await decide("downloaded/Dimly - Cliche.wav", "apply", "Dimly - Edited By Hand.wav");
  await decide("downloaded/FOSSILS - FTP.mp3", "review");
  await assertSandboxManifest(await newestManifest());
  const applied = await runRename(["--apply", await newestManifest()], { quiet: true });
  check("apply exits 0", applied.code === 0);
  if (applied.code !== 0) console.error(applied.output);
  const edited = join(FOLDERS.collection, "Dimly - Edited By Hand.aiff");
  check("a wav arrives as aiff under the edited name", await exists(edited));
  check("its tags follow the edited name", await exists(edited) && (await readTags(edited)).title === "Edited By Hand");
  check("the source file is gone", !await exists(join(FOLDERS.downloaded, "Dimly - Cliche.wav")));
  check("a review entry stays put", await exists(join(FOLDERS.downloaded, "FOSSILS - FTP.mp3")));
  check("the duplicate is cleared from its source", !await exists(join(FOLDERS.downloaded, "Gunpoint - Oh Ya.wav")));
  const backups: string[] = [];
  for await (const f of walk(FOLDERS.backup, { includeDirs: false })) backups.push(f.name);
  check("originals are backed up", backups.includes("Dimly - Cliche.wav") && backups.includes("Gunpoint - Oh Ya.wav"));

  await drop("collection", "Mungk - Sentinel.aiff", { artist: "Wrong", album: "", title: "" });
  const retagged = async (...flags: string[]) => {
    await runScript("retagFromFilename.ts", ["--only", "Mungk - Sentinel.aiff", ...flags], { quiet: true });
    const { artist, title } = await readTags(join(FOLDERS.collection, "Mungk - Sentinel.aiff"));
    return `${artist}/${title}`;
  };
  check("retag without --yes writes nothing", await retagged() === "Wrong/");
  check("retag --yes fills only what is missing", await retagged("--yes") === "Wrong/Sentinel");
  check("retag --overwrite replaces the rest", await retagged("--overwrite", "--yes") === "Mungk/Sentinel");

  await Deno.rename(FOLDERS.collection, `${FOLDERS.collection}-unplugged`);
  check("a missing Collection exits 75", (await runRename([], { quiet: true })).code === 75);
  await Deno.rename(`${FOLDERS.collection}-unplugged`, FOLDERS.collection);

  console.log(problems.length === 0 ? "\nsmoke passed" : `\n${problems.length} check(s) failed`);
  if (problems.length > 0) Deno.exit(1);
}

const [command, ...rest] = Deno.args;
const tagsFrom = ([artist, album, title]: string[]): TrackTags | undefined =>
  artist === undefined ? undefined : { artist, album: album ?? "", title: title ?? "" };

switch (command) {
  case "init":
    await init();
    break;
  case "drop":
    if (rest.length < 2) fail(HELP);
    await requireSandbox();
    await drop(rest[0], rest[1], tagsFrom(rest.slice(2)));
    break;
  case "rm": {
    if (rest.some((f) => f.startsWith("--apply"))) fail("Use: driver.ts apply [manifest]");
    if (rest.some((f) => f.startsWith("--manifest"))) fail("--manifest can write outside the sandbox; leave it out");
    const realClaude = rest.includes("--real-claude");
    Deno.exitCode = (await runRename(rest.filter((f) => f !== "--real-claude"), { realClaude })).code;
    break;
  }
  case "apply": {
    const path = rest[0] ? resolve(rest[0]) : await newestManifest();
    await assertSandboxManifest(path);
    Deno.exitCode = (await runRename(["--apply", path])).code;
    break;
  }
  case "retag":
    if (rest.some((f) => f.startsWith("--dir"))) fail("retag works on the sandbox Collection; leave --dir out");
    Deno.exitCode = (await runScript("retagFromFilename.ts", rest)).code;
    break;
  case "show":
    await show(rest[0]);
    break;
  case "decide":
    if (rest.length < 2) fail(HELP);
    await decide(rest[0], rest[1], rest[2]);
    break;
  case "tree":
    await tree();
    break;
  case "name":
    if (rest.length < 2) fail(HELP);
    name(rest[0], rest[1], tagsFrom(rest.slice(2)));
    break;
  case "smoke":
    await smoke();
    break;
  default:
    fail(HELP);
}
