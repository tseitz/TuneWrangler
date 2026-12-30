/**
 * Drives the real scripts/nightly.ts in a copy of the repo whose slow or risky tasks are stand-ins.
 * Usage and commands: SKILL.md beside this file, or run it with no arguments.
 */
import { basename, dirname, fromFileUrl, join, resolve } from "@std/path";
import { copy } from "@std/fs";

const REPO = resolve(dirname(fromFileUrl(import.meta.url)), "../../..");
const SANDBOX = resolve(
  Deno.env.get("TW_NIGHTLY_SANDBOX") ?? join(Deno.env.get("TMPDIR") ?? "/tmp", "tunewrangler-nightly-sandbox"),
);
const MARKER = join(SANDBOX, ".tunewrangler-nightly-sandbox");
const COPY = join(SANDBOX, "repo");
const DRIVE = join(SANDBOX, "drive");
const BIN = join(SANDBOX, "bin");
const LOGS = join(COPY, "logs/nightly");
const SCENARIO = join(SANDBOX, "scenario.json");
const NOTICES = join(SANDBOX, "notifications.log");
const FOLDERS = { downloaded: "Downloaded", itunes: "iTunes", collection: "Collection", backup: "Backup" };
const folder = (name: keyof typeof FOLDERS) => join(SANDBOX, FOLDERS[name]);

/** Exit code per stand-in, plus the power source. "set" changes one. */
const DEFAULTS: Record<string, string> = {
  power: "ac",
  download: "0",
  prune: "0",
  embed: "0",
  suggest: "0",
  apply: "0",
  "sync-names": "0",
  diagnose: "0",
};

const HELP = `driver.ts <command>       sandbox: ${SANDBOX}  (override: TW_NIGHTLY_SANDBOX)
  init [--local-download]       wipe and rebuild; by default downloads arrive from a stand-in droplet
  droplet [file...]             the droplet finishes a run today, with these new files
  set <name> <value>            make a stand-in fail: ${Object.keys(DEFAULTS).join(", ")}
                                value is an exit code; for power, ac or battery
  poll [--force]                one real nightly poll
  show                          stages, report, notifications
  diagnose [evidence dir] [--real-claude]
                                real scripts/diagnose.ts --no-pr on one failed track
  smoke                         init, then check a day of polls`;

function fail(message: string): never {
  console.error(message);
  Deno.exit(2);
}

async function readText(path: string): Promise<string | null> {
  try {
    return await Deno.readTextFile(path);
  } catch (error) {
    if (error instanceof Deno.errors.NotFound) return null;
    throw error;
  }
}

async function requireSandbox(): Promise<void> {
  if (await readText(MARKER) === null) fail(`No sandbox at ${SANDBOX}. Run: driver.ts init`);
}

async function executable(name: string, body: string): Promise<string> {
  const path = join(BIN, name);
  await Deno.writeTextFile(path, body, { mode: 0o755 });
  return path;
}

/** Stand-in for the py, rb and diagnose tasks: prints the lines nightly.ts reads from the real ones. */
const STAND_IN = `
const [task, ...args] = Deno.args;
const name = task === "py" ? (args.includes("--prune-playlist") ? "prune" : "download")
  : task === "rb:tag" ? args[0] : task === "rb" ? args[0] : task;
const code = Number(JSON.parse(Deno.readTextFileSync(${JSON.stringify(SCENARIO)}))[name] ?? 0);
const now = new Date();
const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 19);
Deno.mkdirSync("logs/soundcloud_dl", { recursive: true });
const save = (file, value) => Deno.writeTextFileSync("logs/soundcloud_dl/" + file, JSON.stringify(value));
console.log("[stand-in] " + [task, ...args].join(" ") + " -> exit " + code);
if (name === "download") {
  save("last_run.json", { run_started_at: local, finished: code === 0, stopped_early: code !== 0,
    error: code === 0 ? null : "stand-in failure", counts: { done: 0 }, needs_attention: [] });
}
if (name === "prune") {
  save("last_prune.json", { run_started_at: local, error: code === 0 ? null : "stand-in failure",
    removed: 1, returned: 0, kept: 4, mass_return: false });
}
if (code === 0) {
  if (name === "embed") console.log("  failed now:       0");
  if (name === "suggest") console.log("manifest: /sandbox/tag-manifest.json");
  if (name === "apply") {
    console.log("Added 3 tags on 1 tracks; skipped 0");
    console.log("apply log (for tag undo): /sandbox/tag-manifest.applied.json");
  }
  if (name === "sync-names") console.log("drift: 2 tracks (0 held)");
}
Deno.exit(code);
`;

async function init(localDownload: boolean): Promise<void> {
  try {
    await Deno.stat(SANDBOX);
    if (await readText(MARKER) === null) fail(`${SANDBOX} exists and is not a sandbox this driver made; not touching it`);
    await Deno.remove(SANDBOX, { recursive: true });
  } catch (error) {
    if (!(error instanceof Deno.errors.NotFound)) throw error;
  }
  const dirs = [...Object.values(FOLDERS).map((f) => join(SANDBOX, f)), BIN, join(COPY, "logs/soundcloud_dl"), join(DRIVE, "state")];
  for (const dir of dirs) await Deno.mkdir(dir, { recursive: true });
  for (const sub of ["soundcloud", "bandcamp", "beatport"]) await Deno.mkdir(join(folder("downloaded"), sub));
  await Deno.writeTextFile(MARKER, "");
  await Deno.writeTextFile(SCENARIO, JSON.stringify(DEFAULTS, null, 2));
  await Deno.writeTextFile(NOTICES, "");

  for (const name of ["src", "scripts", "deno.lock"]) await copy(join(REPO, name), join(COPY, name));
  const standIn = await executable("task.ts", STAND_IN);
  const config = JSON.parse(await Deno.readTextFile(join(REPO, "deno.json")));
  // rM is the real one, against the sandbox's folders. Everything else that could act is replaced.
  const tasks: Record<string, string> = { rM: config.tasks.rM };
  for (const name of ["py", "rb", "rb:tag", "diagnose"]) tasks[name] = `deno run -A "${standIn}" ${name}`;
  await Deno.writeTextFile(join(COPY, "deno.json"), JSON.stringify({ ...config, tasks }, null, 2));

  const osascript = await executable("osascript", `#!/bin/sh\nprintf '%s\\n' "$2" >> "${NOTICES}"\n`);
  const pmset = await executable(
    "pmset",
    `#!/bin/sh\ngrep -q '"power": "ac"' "${SCENARIO}" && echo "Now drawing from 'AC Power'" || echo "Now drawing from 'Battery Power'"\n`,
  );
  const nightly = join(COPY, "scripts/nightly.ts");
  let source = await Deno.readTextFile(nightly);
  for (const [real, fake] of [["/usr/bin/osascript", osascript], ["/usr/bin/pmset", pmset]]) {
    if (!source.includes(`"${real}"`)) fail(`nightly.ts no longer calls ${real}; update this driver, or it could send real notices`);
    source = source.replaceAll(`"${real}"`, () => JSON.stringify(fake));
  }
  await Deno.writeTextFile(nightly, source);

  const claude = await executable("claude-logged-out", `#!/bin/sh\necho '{"loggedIn":false}'\n`);
  await Deno.writeTextFile(join(COPY, ".env"), [
    `TUNEWRANGLER_DOWNLOADED_PATH="${folder("downloaded")}/"`,
    `TUNEWRANGLER_ITUNES_PATH="${folder("itunes")}/"`,
    `TUNEWRANGLER_DJMUSIC_PATH="${folder("collection")}/"`,
    `TUNEWRANGLER_BACKUP_PATH="${folder("backup")}/"`,
    `TUNEWRANGLER_CLAUDE_BIN="${claude}"`,
    // rclone takes a plain folder as a remote.
    `TUNEWRANGLER_SC_REMOTE="${localDownload ? "" : DRIVE}"`,
    `TUNEWRANGLER_SC_CHROME_DEBUG_PORT="1"`,
    "",
  ].join("\n"));
  if (localDownload) await tone(join(folder("downloaded"), "soundcloud/Mungk - Sentinel.wav"));
  else await droplet(["Mungk - Sentinel.wav", "Dimly - Cliche.wav"]);
  console.log(`Sandbox ready: ${SANDBOX}`);
}

async function tone(path: string): Promise<void> {
  await Deno.mkdir(dirname(path), { recursive: true });
  const { success, stderr } = await new Deno.Command("ffmpeg", {
    args: ["-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=1", "-y", path],
  }).output();
  if (!success) throw new Error(`ffmpeg could not write ${path}: ${new TextDecoder().decode(stderr)}`);
}

/** The report compares the date in the text, so a UTC time looks like tomorrow's in the evening. */
function localTime(): string {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 19);
}

async function droplet(files: string[]): Promise<void> {
  // The pull removes this folder once it is empty, and fails if it is missing.
  await Deno.mkdir(join(DRIVE, "inbox/soundcloud"), { recursive: true });
  const index: Record<string, unknown> = {};
  for (const file of files) {
    if (file.includes("/")) fail("a droplet file is a name, not a path");
    await tone(join(DRIVE, "inbox/soundcloud", file));
    const stem = file.replace(/\.[^.]+$/, "");
    index[stem] = { url: `https://soundcloud.com/sandbox/${encodeURIComponent(stem)}`, title: stem, uploader: stem.split(" - ")[0] };
  }
  await Deno.writeTextFile(join(DRIVE, "state/track_index.json"), JSON.stringify(index));
  await Deno.writeTextFile(join(DRIVE, "state/last_run.json"), JSON.stringify({
    run_started_at: localTime(),
    finished: true,
    stopped_early: false,
    error: null,
    counts: { done: files.length },
    needs_attention: [],
  }));
}

async function setStandIn(name: string, value: string): Promise<void> {
  if (!(name in DEFAULTS)) fail(`Unknown stand-in "${name}". One of: ${Object.keys(DEFAULTS).join(", ")}`);
  const valid = name === "power" ? ["ac", "battery"].includes(value) : /^\d+$/.test(value);
  if (!valid) fail(name === "power" ? "power is ac or battery" : `${name} takes an exit code, not "${value}"`);
  const scenario = JSON.parse(await Deno.readTextFile(SCENARIO));
  await Deno.writeTextFile(SCENARIO, JSON.stringify({ ...scenario, [name]: value }, null, 2));
}

function cleanEnv(extra: Record<string, string>): Record<string, string> {
  const env: Record<string, string> = {};
  for (const key of ["HOME", "PATH", "USER", "TMPDIR", "LANG"]) {
    const value = Deno.env.get(key);
    if (value) env[key] = value;
  }
  return { ...env, ...extra };
}

async function poll(flags: string[], quiet = false): Promise<number> {
  const gate = join(LOGS, "gate.txt");
  await Deno.remove(gate).catch((e) => {
    if (!(e instanceof Deno.errors.NotFound)) throw e;
  });
  const { code, stderr } = await new Deno.Command(Deno.execPath(), {
    args: ["run", "-A", "--env-file", "scripts/nightly.ts", ...flags],
    cwd: COPY,
    clearEnv: true,
    env: cleanEnv({}),
  }).output();
  if (!quiet || code !== 0) {
    console.log(new TextDecoder().decode(stderr).trim());
    console.log((await readText(gate))?.trim() ?? "ran");
  }
  return code;
}

interface Stage {
  status: string;
  attempts: number;
  deferrals: number;
  detail: string | null;
}

async function stages(): Promise<Record<string, Stage>> {
  return JSON.parse(await readText(join(LOGS, "state.json")) ?? '{"stages":{}}').stages;
}

async function dayFile(extension: string): Promise<string> {
  const { date } = JSON.parse(await readText(join(LOGS, "state.json")) ?? '{"date":"none"}');
  return join(LOGS, `${date}.${extension}`);
}

async function notices(): Promise<string[]> {
  return (await Deno.readTextFile(NOTICES)).split("\n").filter((l) => l.includes("with title"));
}

async function show(): Promise<void> {
  for (const [name, s] of Object.entries(await stages())) {
    console.log(`${name.padEnd(9)} ${s.status.padEnd(8)} attempts ${s.attempts}, deferrals ${s.deferrals}  ${s.detail ?? ""}`);
  }
  console.log(`\n${await readText(await dayFile("md")) ?? "no report yet"}`);
  console.log(`notifications:\n${(await Deno.readTextFile(NOTICES)).trim() || "none"}`);
  console.log(`\nCollection: ${collection().join(", ") || "empty"}\nfull output: ${await dayFile("log")}`);
}

const collection = () => [...Deno.readDirSync(folder("collection"))].map((f) => f.name).sort();

/** A copy, because diagnose.ts deletes evidence older than 60 days. */
async function copyEvidence(from: string): Promise<string> {
  const root = await Deno.makeTempDir({ dir: SANDBOX, prefix: "evidence-" });
  const single = await readText(join(from, "failure.json")) !== null;
  await copy(from, single ? join(root, basename(from)) : root, { overwrite: true });
  return root;
}

async function sampleEvidence(): Promise<string> {
  const root = await Deno.makeTempDir({ dir: SANDBOX, prefix: "evidence-" });
  const dir = join(root, "sandbox-track");
  await Deno.mkdir(dir, { recursive: true });
  await Deno.writeTextFile(join(dir, "failure.json"), JSON.stringify({
    url: "https://soundcloud.com/sandbox/cliche",
    title: "Cliche",
    state: "manual_review",
    reason: "stuck at jev_iter_3_no_progress",
    link: "https://gate.example.com/cliche",
    code: "sandbox",
    failed_at: new Date().toISOString(),
    attempts: 2,
  }));
  await Deno.writeTextFile(join(dir, "page.html"), "<h1>Follow to unlock</h1><button>Follow</button>");
  return root;
}

/** Runs in the real repo, because it checks out a commit; --no-pr keeps it from pushing or remembering. */
async function diagnose(evidence: string | undefined, realClaude: boolean, quiet = false): Promise<{ code: number; output: string }> {
  const answer = {
    total_cost_usd: 0,
    structured_output: { verdict: "needs_you", cause: "stand-in answer", step: "nothing to do", pr_title: "", pr_body: "" },
  };
  const claude = await executable(
    "claude-diagnosis",
    `#!/bin/sh\ncase "$1" in\n  --version) echo stand-in ;;\n  auth) echo '{"loggedIn":true}' ;;\n  *) cat > /dev/null; echo '${JSON.stringify(answer)}' ;;\nesac\n`,
  );
  const extra: Record<string, string> = realClaude ? {} : { TUNEWRANGLER_CLAUDE_BIN: claude };
  const { code, stdout, stderr } = await new Deno.Command(Deno.execPath(), {
    args: ["run", "-A", "scripts/diagnose.ts", "--no-pr", "--commit", "HEAD", "--evidence", evidence ? await copyEvidence(resolve(evidence)) : await sampleEvidence()],
    cwd: REPO,
    clearEnv: true,
    env: cleanEnv(extra),
  }).output();
  const output = new TextDecoder().decode(stdout) + new TextDecoder().decode(stderr);
  if (!quiet) console.log(output);
  const looked = output.includes("round 1:");
  if (!looked) console.error("Nothing was diagnosed: too old, failed only once, or already in logs/nightly/diagnoses.json");
  return { code: looked ? code : 1, output };
}

async function smoke(): Promise<void> {
  const problems: string[] = [];
  const check = (label: string, ok: boolean, detail: unknown = "") => {
    console.log(`${ok ? "ok  " : "FAIL"} ${label}${ok ? "" : `  -> ${JSON.stringify(detail)}`}`);
    if (!ok) problems.push(label);
  };
  const status = async (name: string) => (await stages())[name]?.status;
  const calls = async (needle: string) => (await readText(await dayFile("log")) ?? "").split(`[stand-in] ${needle}`).length - 1;

  await init(false);
  await setStandIn("power", "battery");
  await poll([], true);
  check("on battery, a poll does nothing", (await readText(join(LOGS, "gate.txt")))?.includes("on battery") ?? false);

  await setStandIn("power", "ac");
  await setStandIn("apply", "75");
  check("a poll on AC exits 0", await poll([], true) === 0);
  const got = collection();
  check("the droplet's files are renamed into the Collection", got.join() === "Dimly - Cliche.aiff,Mungk - Sentinel.aiff", got);
  check("tag waits while Rekordbox is open", await status("tag") === "pending" && await status("prune") === "done", await stages());
  check("one notification goes out anyway", (await notices()).length === 1, await notices());
  check("the report counts the droplet's downloads", (await readText(await dayFile("md")))?.includes("2 downloaded") ?? false);
  check("the report counts drifted names", (await readText(await dayFile("md")))?.includes("names: 2 tracks") ?? false);

  await setStandIn("apply", "0");
  await poll([], true);
  check("the next poll finishes tag", await status("tag") === "done", await stages());
  check("without embedding again", await calls("rb:tag embed") === 1, await calls("rb:tag embed"));
  check("or notifying again", (await notices()).length === 1, await notices());
  await poll([], true);
  check("then polls skip until tomorrow", (await readText(join(LOGS, "gate.txt")))?.includes("finished") ?? false);

  await droplet([]);
  await setStandIn("prune", "1");
  await poll(["--force"], true);
  await poll([], true);
  check("a failing prune is retried", await status("prune") === "pending", await stages());
  await poll([], true);
  check("and given up on after 3 attempts", await status("prune") === "gave_up", await stages());
  check("which the notification says", (await notices()).at(-1)?.includes("prune failed") ?? false, await notices());

  await setStandIn("power", "battery");
  const quiet = async () => (await notices()).filter((l) => l.includes("gone quiet")).length;
  check("a droplet on schedule raises no alert", await quiet() === 0, await notices());
  const record = join(DRIVE, "state/last_run.json");
  const run = JSON.parse(await Deno.readTextFile(record));
  await Deno.writeTextFile(record, JSON.stringify({ ...run, run_started_at: "2026-01-01T00:00:00" }));
  await poll([], true);
  check("a quiet droplet does, even on battery", await quiet() === 1, await notices());
  await poll([], true);
  check("but once a day", await quiet() === 1, await notices());

  const { output } = await diagnose(undefined, false, true);
  check("the diagnosis reads a failure and reports it", output.includes("diagnosis: Cliche: needs you"), output);

  console.log(problems.length === 0 ? "\nsmoke passed" : `\n${problems.length} check(s) failed`);
  if (problems.length > 0) Deno.exit(1);
}

const [command, ...rest] = Deno.args;
switch (command) {
  case "init":
    await init(rest.includes("--local-download"));
    break;
  case "droplet":
    await requireSandbox();
    await droplet(rest);
    break;
  case "set":
    if (rest.length !== 2) fail(HELP);
    await requireSandbox();
    await setStandIn(rest[0], rest[1]);
    break;
  case "poll":
    await requireSandbox();
    Deno.exitCode = await poll(rest);
    break;
  case "show":
    await requireSandbox();
    await show();
    break;
  case "diagnose":
    await requireSandbox();
    Deno.exitCode = (await diagnose(rest.find((a) => !a.startsWith("--")), rest.includes("--real-claude"))).code;
    break;
  case "smoke":
    await smoke();
    break;
  default:
    fail(HELP);
}
