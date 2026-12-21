/**
 * One Claude session per cause of a failed download: find out why, and open a PR if it is our bug.
 *
 *   deno task diagnose                      what the nightly job runs
 *   deno task diagnose --no-pr              print the fix instead; nothing is pushed or remembered
 *   deno task diagnose --evidence DIR       use these evidence folders, whatever the last run says
 *   deno task diagnose --commit REF         against older code; only with --no-pr
 *
 * The session has file tools only, and works in a copy (diagnose_box.ts). This script runs the
 * checks, scans for private values and opens the PR. It never merges.
 */
import { join } from "@std/path";
import { parseArgs } from "@std/cli/parse-args";
import { childEnv, claudeUnavailable, resolveClaudeBin } from "../src/core/suggest.ts";
import { Box, exec, must } from "./diagnose_box.ts";
import { type Fix, openPr } from "./diagnose_publish.ts";
import {
  branchName,
  buildFixPrompt,
  buildPrompt,
  type Cause,
  changeProblem,
  type Diagnosis,
  DIAGNOSIS_SCHEMA,
  diagnosisLines,
  entryFor,
  type Evidence,
  type Failure,
  groupByCause,
  leaks,
  type LedgerEntry,
  MAX_CAUSES,
  needsDiagnosis,
  oneLine,
  parseDiagnosis,
  parseFailure,
  plainLine,
  prBody,
  privateValues,
  type PrState,
  prTitle,
  relevantPrs,
} from "./diagnose_lib.ts";

const REPO = new URL("..", import.meta.url).pathname;
const LOG_DIR = join(REPO, "logs/nightly");
const SC_LOGS = join(REPO, "logs/soundcloud_dl");
const LEDGER = join(LOG_DIR, "diagnoses.json");
const REMOTE = Deno.env.get("TUNEWRANGLER_SC_REMOTE")?.trim() || null;
const MODEL = Deno.env.get("TUNEWRANGLER_DIAGNOSE_MODEL")?.trim() || "opus";
const SESSION_TIMEOUT_MS = 20 * 60_000;
const ROUNDS = 3;
const MAX_TRACKS_SHOWN = 3;
const KEEP_EVIDENCE_DAYS = 60;
/** The nightly job kills this after 4 hours, which would lose every result. */
const LAST_START_MS = 2 * 3_600_000;

function maxUsd(): number {
  const parsed = parseFloat(Deno.env.get("TUNEWRANGLER_DIAGNOSE_MAX_USD") ?? "");
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 5;
}

async function readJson(path: string): Promise<unknown> {
  try {
    return JSON.parse(await Deno.readTextFile(path));
  } catch (e) {
    if (e instanceof Deno.errors.NotFound) return null;
    throw new Error(`Could not read ${path}: ${e}`);
  }
}

async function saveLedger(ledger: LedgerEntry[]): Promise<void> {
  await Deno.writeTextFile(`${LEDGER}.tmp`, JSON.stringify(ledger, null, 2));
  await Deno.rename(`${LEDGER}.tmp`, LEDGER);
}

async function fetchEvidence(): Promise<string> {
  if (!REMOTE) return join(SC_LOGS, "evidence");
  const dir = join(LOG_DIR, "evidence");
  const incoming = join(LOG_DIR, "evidence-incoming");
  await Deno.mkdir(dir, { recursive: true });
  await Deno.mkdir(incoming, { recursive: true });
  const rclone = Deno.env.get("TUNEWRANGLER_RCLONE_BIN") ?? "rclone";
  const { code, text } = await exec(rclone, ["move", `${REMOTE}/evidence`, incoming, "--delete-empty-src-dirs"]);
  // 3: no such folder, so nothing has failed yet.
  if (code !== 0 && code !== 3) {
    // Half a folder may have arrived; the next fetch brings the rest.
    console.log(`diagnosis: could not fetch the droplet's evidence: ${oneLine(text.slice(-200))}`);
    return dir;
  }
  for await (const entry of Deno.readDir(incoming)) {
    if (!entry.isDirectory) continue;
    // Whole folders: pages from a track's earlier failure would mislead the session.
    await Deno.remove(join(dir, entry.name), { recursive: true }).catch((e) => {
      if (!(e instanceof Deno.errors.NotFound)) throw e;
    });
    await Deno.rename(join(incoming, entry.name), join(dir, entry.name));
  }
  return dir;
}

async function loadEvidence(root: string): Promise<Evidence[]> {
  const found: Evidence[] = [];
  const cutoff = Date.now() - KEEP_EVIDENCE_DAYS * 86_400_000;
  try {
    for await (const entry of Deno.readDir(root)) {
      if (!entry.isDirectory || entry.name.startsWith(".")) continue;
      const dir = join(root, entry.name);
      const failure = parseFailure(await readJson(join(dir, "failure.json")).catch(() => null));
      if (!failure) console.error(`skipping ${dir}: no readable failure.json`);
      else if (Date.parse(failure.failed_at) < cutoff) await Deno.remove(dir, { recursive: true });
      else found.push({ dir, failure });
    }
  } catch (e) {
    if (!(e instanceof Deno.errors.NotFound)) throw e;
  }
  return found;
}

/** Evidence outlives its failure: a track since downloaded, or taken off the playlist, isn't listed. */
async function stillFailing(): Promise<Set<string>> {
  const run = await readJson(join(SC_LOGS, "last_run.json")) as Record<string, unknown> | null;
  const items = [run?.needs_attention, run?.gave_up].flatMap((list) => (Array.isArray(list) ? list : []));
  return new Set(items.map((item) => item?.url).filter((url) => typeof url === "string"));
}

async function prStates(ledger: LedgerEntry[], failures: Failure[]): Promise<Map<string, PrState>> {
  const states = new Map<string, PrState>();
  for (const url of relevantPrs(ledger, failures)) {
    const { code, stdout, text } = await exec("gh", ["pr", "view", url, "--json", "state,mergedAt"], { cwd: REPO });
    if (code === 0) states.set(url, JSON.parse(stdout));
    else console.error(`could not look up ${url}: ${text.slice(-200)}`);
  }
  return states;
}

interface Answer {
  diagnosis: Diagnosis | null;
  costUsd: number;
  error: string | null;
}

async function ask(bin: string, box: Box, prompt: string, budget: number): Promise<Answer> {
  const { stdout, text } = await exec(bin, [
    // --restricted keeps the file tools inside the work and evidence folders.
    "-p",
    "--restricted",
    "--safe-mode",
    "--strict-mcp-config",
    "--setting-sources", "",
    "--tools", "Read,Edit,Write,Glob,Grep",
    "--permission-mode", "acceptEdits",
    "--permission-prompts", "none",
    "--add-dir", box.evidence,
    "--model", MODEL,
    "--no-session-persistence",
    "--output-format", "json",
    "--json-schema", JSON.stringify(DIAGNOSIS_SCHEMA),
    "--max-budget-usd", budget.toFixed(2),
  ], { cwd: box.work, clearEnv: true, env: childEnv(), input: prompt, timeoutMs: SESSION_TIMEOUT_MS });
  let json: Record<string, unknown>;
  try {
    json = JSON.parse(stdout);
  } catch {
    return { diagnosis: null, costUsd: 0, error: `the session gave no answer: ${text.slice(0, 200)}` };
  }
  const costUsd = typeof json.total_cost_usd === "number" ? json.total_cost_usd : 0;
  const diagnosis = json.is_error ? null : parseDiagnosis(json.structured_output);
  return { diagnosis, costUsd, error: diagnosis ? null : `the session ended with ${json.subtype ?? "no answer"}` };
}

type Finding = Pick<LedgerEntry, "verdict" | "cause" | "step"> & { fix: Fix | null };

async function diagnose(bin: string, cause: Cause, commit: string): Promise<Finding> {
  const box = await Box.create(REPO, commit);
  try {
    const shown = cause.evidence.slice(0, MAX_TRACKS_SHOWN);
    const dirs: string[] = [];
    for (const [i, e] of shown.entries()) dirs.push(await box.addEvidence(`track-${i + 1}`, e.dir));
    await box.takeBaseline();

    const prompt = buildPrompt(cause, dirs);
    let left = maxUsd();
    let problem: string | null = null;
    let lastBug: Finding | null = null;
    for (let round = 1; round <= ROUNDS && left > 0.1; round++) {
      const answer = await ask(bin, box, problem ? prompt + buildFixPrompt(problem) : prompt, left);
      left -= answer.costUsd;
      console.log(`  round ${round}: ${answer.diagnosis?.verdict ?? answer.error} ($${answer.costUsd.toFixed(2)})`);
      const d = answer.diagnosis;
      if (!d) return lastBug ?? { verdict: "error", cause: oneLine(answer.error!), step: "", fix: null };
      const found: Finding = { verdict: d.verdict, cause: oneLine(d.cause), step: oneLine(d.step), fix: null };
      if (d.verdict !== "our_bug") return lastBug ?? found;
      lastBug = found;

      const { changed, deleted } = await box.changes();
      const before = new Map<string, string>();
      for (const path of changed.keys()) before.set(path, await box.base(path));
      problem = changeProblem(changed, deleted, (path) => before.get(path) ?? "");
      if (problem) continue;
      const result = await box.check([...changed.keys()]);
      problem = result.problem;
      if (result.problem !== null) continue;

      const fix: Fix = {
        branch: branchName(cause, new Date().toISOString().slice(0, 16).replace(/[-:T]/g, "")),
        commit,
        files: result.files,
        title: prTitle(d.pr_title),
        message: plainLine(d.cause),
        body: prBody(d, cause, result.redTests, result.files),
      };
      const leaked = await leakCount(box, fix, d);
      if (leaked) return { ...found, cause: `${found.cause} (fix held back: it contains ${leaked} private value(s))` };
      return { ...found, fix };
    }
    if (problem) console.log(`  not passing:\n${problem.slice(-1500).replace(/^/gm, "  | ")}`);
    return lastBug ?? { verdict: "error", cause: "ran out of budget", step: "", fix: null };
  } finally {
    await box.remove();
  }
}

async function leakCount(box: Box, fix: Fix, d: Diagnosis): Promise<number> {
  const values = privateValues(Deno.env.toObject());
  let count = leaks([d.pr_title, d.pr_body, d.cause, fix.title, fix.message, fix.body, fix.branch, ...fix.files.keys()].join("\n"), "", values);
  for (const [path, text] of fix.files) count += leaks(text, await box.base(path), values);
  return count;
}

async function printFix(fix: Fix): Promise<void> {
  console.log(`\n${fix.branch}\n${fix.title}\n\n${fix.body}`);
  const dir = await Deno.makeTempDir({ prefix: "tw-fix-" });
  for (const [path, text] of fix.files) await Deno.writeTextFile(join(dir, path.replaceAll("/", "__")), text);
  console.log(`files: ${dir}`);
}

async function main(): Promise<void> {
  const args = parseArgs(Deno.args, { boolean: ["pr"], negatable: ["pr"], string: ["evidence", "commit"], default: { pr: true } });
  if (Deno.build.os !== "darwin") throw new Error("diagnose needs the macOS sandbox");
  if (args.commit && args.pr) throw new Error("--commit needs --no-pr");
  await Deno.mkdir(LOG_DIR, { recursive: true });

  const all = await loadEvidence(args.evidence ?? await fetchEvidence());
  const failing = args.evidence ? null : await stillFailing();
  const current = failing ? all.filter((e) => failing.has(e.failure.url)) : all;
  const failures = current.map((e) => e.failure);
  const ledger = (await readJson(LEDGER) ?? []) as LedgerEntry[];
  const prs = await prStates(ledger, failures);

  const causes = groupByCause(current.filter((e) => needsDiagnosis(e.failure, ledger, prs))).slice(0, MAX_CAUSES);
  let problem: unknown = null;
  try {
    if (causes.length) await diagnoseAll(causes, ledger, args.commit ?? "origin/main", args.pr);
  } catch (e) {
    problem = e;
  }
  for (const line of diagnosisLines(failures, ledger, prs)) console.log(`diagnosis: ${line}`);
  if (problem) throw problem;
}

async function diagnoseAll(causes: Cause[], ledger: LedgerEntry[], ref: string, openIt: boolean): Promise<void> {
  const started = Date.now();
  const bin = await resolveClaudeBin();
  const unavailable = await claudeUnavailable(bin);
  if (unavailable) throw new Error(unavailable);
  await must("git", ["fetch", "-q", "origin", "main"], { cwd: REPO });
  const commit = await must("git", ["rev-parse", ref], { cwd: REPO });
  for (const cause of causes) {
    if (Date.now() - started > LAST_START_MS) break;
    await settle(bin!, cause, commit, ledger, openIt);
  }
}

async function settle(bin: string, cause: Cause, commit: string, ledger: LedgerEntry[], openIt: boolean) {
  console.log(`${cause.key} (${cause.evidence.length} track(s))`);
  let finding: Finding;
  let pr: string | null = null;
  try {
    finding = await diagnose(bin, cause, commit);
  } catch (e) {
    finding = { verdict: "error", cause: oneLine(e instanceof Error ? e.message : String(e)), step: "", fix: null };
  }
  if (finding.fix && !openIt) await printFix(finding.fix);
  if (finding.fix && openIt) {
    try {
      pr = await openPr(REPO, finding.fix);
    } catch (e) {
      const why = oneLine(e instanceof Error ? e.message : String(e));
      finding = { ...finding, verdict: "error", cause: `${finding.cause} — ${why}` };
    }
  }
  const earlier = entryFor(ledger, cause.evidence[0].failure);
  const sameCode = earlier?.tracks.some((t) => t.code === cause.evidence[0].failure.code);
  ledger.push({
    key: cause.key,
    tracks: cause.evidence.map(({ failure: { url, title, link, code } }) => ({ url, title, link, code })),
    verdict: finding.verdict,
    cause: finding.cause,
    step: finding.step,
    pr,
    tries: sameCode ? earlier!.tries + 1 : 1,
    at: new Date().toISOString(),
  });
  if (openIt) await saveLedger(ledger);
}

try {
  await main();
  // A process that outlived its timeout would otherwise keep this one open.
  Deno.exit(0);
} catch (e) {
  console.error(e instanceof Error ? e.message : String(e));
  Deno.exit(1);
}
