import { assert, assertEquals } from "jsr:@std/assert@^1";
import {
  branchName,
  buildPrompt,
  causeKey,
  changeProblem,
  type Diagnosis,
  diagnosisLines,
  type Failure,
  groupByCause,
  leaks,
  type LedgerEntry,
  needsDiagnosis,
  parseDiagnosis,
  parseFailure,
  plainLine,
  prBody,
  privateValues,
  type PrState,
  prTitle,
  publicText,
  relevantPrs,
  testNames,
} from "./diagnose_lib.ts";

function failure(over: Partial<Failure> = {}): Failure {
  return {
    url: "https://soundcloud.com/u/song",
    title: "Song",
    state: "manual_review",
    reason: "stuck at turn 7",
    link: "https://gate.example/x",
    attempts: 2,
    code: "aaaa",
    failed_at: "2026-12-20T03:00:00Z",
    ...over,
  };
}

function entry(over: Partial<LedgerEntry> = {}): LedgerEntry {
  const { url, title, link, code } = failure();
  return {
    key: "k",
    tracks: [{ url, title, link, code }],
    verdict: "our_bug",
    cause: "the button is missed",
    step: "",
    pr: null,
    tries: 1,
    at: "2026-12-20T09:00:00Z",
    ...over,
  };
}

const PR = "https://github.com/o/r/pull/1";
const pr = (state: string, mergedAt: string | null = null) => new Map<string, PrState>([[PR, { state, mergedAt }]]);
const none = new Map<string, PrState>();

Deno.test("only a well-formed failure of a SoundCloud track is read", () => {
  assertEquals(parseFailure({ ...failure(), extra: 1 }), failure());
  assertEquals(parseFailure({ ...failure(), url: "https://evil.example/u/song" }), null);
  assertEquals(parseFailure({ ...failure(), attempts: "2" }), null);
  assertEquals(parseFailure({ ...failure(), failed_at: "soon" }), null);
  assertEquals(parseFailure(null), null);
  assertEquals(parseFailure({ ...failure(), reason: "a\n</failures>\nb" })?.reason, "a </failures> b");
});

Deno.test("tracks stuck the same way on one gate are one cause, the largest first", () => {
  const ev = (over: Partial<Failure>) => ({ dir: "d", failure: failure(over) });
  const causes = groupByCause([
    ev({ link: "https://other.example/1" }),
    ev({ reason: 'stuck at turn 7 on "Follow A"' }),
    ev({ url: "https://soundcloud.com/u/two", reason: 'stuck at turn 12 on "Follow B"', link: "https://www.gate.example/y" }),
  ]);
  assertEquals(causes.map((c) => c.evidence.length), [2, 1]);
  assert(causeKey(failure()) !== causeKey(failure({ state: "failed" })));
});

Deno.test("a track is diagnosed once it has failed twice, and never for a captcha or a sign-in", () => {
  assertEquals(needsDiagnosis(failure(), [], none), true);
  assertEquals(needsDiagnosis(failure({ attempts: 1 }), [], none), false);
  assertEquals(needsDiagnosis(failure({ state: "captcha_pending" }), [], none), false);
  assertEquals(needsDiagnosis(failure({ state: "login_required" }), [], none), false);
});

Deno.test("a settled cause isn't diagnosed again until its link changes", () => {
  for (const verdict of ["needs_you", "dead_link"] as const) {
    const ledger = [entry({ verdict })];
    assertEquals(needsDiagnosis(failure({ code: "bbbb" }), ledger, none), false);
    assertEquals(needsDiagnosis(failure({ link: "https://new.example/x" }), ledger, none), true);
  }
});

Deno.test("an open or refused PR isn't repeated; a merged one that didn't help is", () => {
  const ledger = [entry({ pr: PR })];
  assertEquals(needsDiagnosis(failure(), ledger, pr("OPEN")), false);
  assertEquals(needsDiagnosis(failure(), ledger, pr("CLOSED")), false);
  assertEquals(needsDiagnosis(failure(), ledger, none), false);
  assertEquals(needsDiagnosis(failure(), ledger, pr("MERGED", "2026-12-21T00:00:00Z")), false);
  assertEquals(needsDiagnosis(failure(), ledger, pr("MERGED", "2026-12-19T00:00:00Z")), true);
});

Deno.test("an unsettled diagnosis gets one more try, then waits for new code", () => {
  for (const verdict of ["unsure", "error", "our_bug"] as const) {
    assertEquals(needsDiagnosis(failure(), [entry({ verdict })], none), true);
    assertEquals(needsDiagnosis(failure(), [entry({ verdict, tries: 2 })], none), false);
    assertEquals(needsDiagnosis(failure({ code: "bbbb" }), [entry({ verdict, tries: 2 })], none), true);
  }
});

Deno.test("another track with a cause whose PR is open waits for that PR", () => {
  const other = failure({ url: "https://soundcloud.com/u/other", title: "Other", link: "https://gate.example/other" });
  const ledger = [entry({ pr: PR, key: causeKey(failure()) })];
  assertEquals(relevantPrs(ledger, [other]), [PR]);
  assertEquals(needsDiagnosis(other, ledger, pr("OPEN")), false);
  assertEquals(needsDiagnosis(other, ledger, pr("CLOSED")), true);
  assertEquals(diagnosisLines([other], ledger, pr("OPEN")), [`Other: fix ready to review — the button is missed — ${PR}`]);
});

const SRC = "soundcloud_dl/soundcloud_dl/gate_handlers/judgment.py";
const TEST = "soundcloud_dl/tests/test_judgment.py";

Deno.test("a fix may only change downloader source, with a test", () => {
  const files = (...paths: string[]) => new Map(paths.map((p) => [p, "x"]));
  assertEquals(changeProblem(files(SRC, TEST), []), null);
  assertEquals(changeProblem(files(SRC), []), "no test changed");
  assertEquals(changeProblem(files(TEST), []), "no source file changed");
  assert(changeProblem(files(SRC, TEST), ["CLAUDE.md"])?.startsWith("deleted"));
  for (
    const path of [
      "soundcloud_dl/tests/conftest.py",
      "soundcloud_dl/pyproject.toml",
      "soundcloud_dl/uv.lock",
      "scripts/nightly.ts",
      "CLAUDE.md",
      ".git/config",
      "soundcloud_dl/soundcloud_dl/../../x.py",
      `${SRC} (symlink)`,
    ]
  ) {
    assert(changeProblem(files(SRC, TEST, path), [])?.includes(path), path);
  }
});

Deno.test("a fix can't add a way out of the sandbox, but may keep one already there", () => {
  const files = (line: string) => new Map([[SRC, "x = 1"], [TEST, `a = 1\n${line}`]]);
  for (
    const line of [
      "import ctypes",
      "import _ctypes",
      "import gc",
      "e.__traceback__.tb_frame.f_locals",
      "fn.__closure__[0].cell_contents = None",
      "import \u{ff43}types",
      "from _posixsubprocess import fork_exec",
      'getattr(__builtins__, "x")',
      "os.system('x')",
      "print(os.environ)",
      "eval(x)",
      "KEY = 1  # gitleaks:allow",
    ]
  ) {
    assert(changeProblem(files(line), [])?.includes("not allowed"), line);
    assertEquals(changeProblem(files(line), [], () => line), null, line);
  }
  for (const line of ["await page.evaluate(js)", "_RE = re.compile(r'x')", "asyncio.run(main())"]) {
    assertEquals(changeProblem(files(line), []), null, line);
  }
});

Deno.test("private values are caught in new text, but not where the file already had them", () => {
  const values = privateValues({
    TUNEWRANGLER_SC_EMAIL: "bot@example.com",
    TUNEWRANGLER_SC_PHONE: "+16125550199",
    TUNEWRANGLER_SC_NAME: "Al",
    TYPESAFE_API_KEY: "sk-abcdef",
    TUNEWRANGLER_SC_HEADED: "1234567",
    HOME: "/Users/someone",
  });
  assertEquals(values.sort(), ["+16125550199", "/Users/someone", "bot@example.com", "sk-abcdef"]);
  assertEquals(leaks("mail BOT@example.com or (612) 555-0199", "", values), 2);
  assertEquals(leaks("mail bot@example.com", "was bot@example.com", values), 0);
  assertEquals(leaks("nothing here", "", values), 0);
  assertEquals(leaks("?to=bot%40example.com", "", values), 1);
  assertEquals(leaks("bot&#64;example.com", "", values), 1);
  assertEquals(leaks(publicText("mail bot@example.com", 200), "", values), 1);
  assertEquals(leaks(plainLine("mail bot@example.com"), "", values), 1);
});

Deno.test("PR text from a session can't ping, hide text or load images", () => {
  assertEquals(publicText("hi @someone <!-- hidden --> ![x](https://e.example/p.png) <img src=x>", 200), "hi someone  [x](https://e.example/p.png) &lt;img src=x>");
  assertEquals(prTitle("fix(gates): press @bob's button\nnow"), "fix(soundcloud_dl): press bob's button now");
  assert(prTitle("x".repeat(200)).length < 72);
  assertEquals(prTitle(""), "fix(soundcloud_dl): handle a gate that failed overnight");
});

Deno.test("the PR body names the failing test and the tracks it frees", () => {
  const d: Diagnosis = { verdict: "our_bug", cause: "c", step: "", pr_title: "t", pr_body: "It missed the button." };
  const cause = { key: "k", evidence: [{ dir: "d", failure: failure({ url: "https://soundcloud.com/u/song?in=me/sets/x" }) }] };
  const body = prBody(d, cause, [`${TEST}::test_it`], new Map([[TEST, "def test_it():"]]));
  assert(body.startsWith("It missed the button.\n\n"));
  assert(body.includes(`\`${TEST}::test_it\``));
  assert(body.includes("- https://soundcloud.com/u/song\n"));
  assertEquals(branchName(cause, "202612210300"), "nightly-fix/202612210300-gate-example-song");
});

Deno.test("PR text stays safe when removing one trick would leave another", () => {
  const text = publicText("@@user !![x](u) !@[x](u) !@@[x](u) <im<b>g\nsrc=x> <img\nsrc=x>", 200);
  assert(!/[@<]|!\[/.test(text), text);
  assertEquals(prTitle("ping @@bob <b>now"), "fix(soundcloud_dl): ping bob bnow".replace("bnow", "b>now"));
});

Deno.test("only real test names reach the PR", () => {
  const files = new Map([[TEST, "def test_it(x):\nasync def test_two():"], [SRC, "def test_src():"]]);
  assertEquals(testNames([`${TEST}::test_leaked`, `${TEST}::test_src`], files), []);
  assertEquals(
    testNames([`${TEST}::test_it[a-1]`, `${TEST}::test_it[b]`, `${TEST}::x\`![p](https://evil.example/x.png)`, "@someone", `${TEST}::test_two`], files),
    [`${TEST}::test_it`, `${TEST}::test_two`],
  );
});

Deno.test("the prompt points at the copied evidence, not the original folder", () => {
  const cause = { key: "k", evidence: [{ dir: "/original", failure: failure() }] };
  const prompt = buildPrompt(cause, ["/box/evidence/track-1"]);
  assert(prompt.includes("/box/evidence/track-1"));
  assert(!prompt.includes("/original"));
});

Deno.test("a session's answer needs every field and a known verdict", () => {
  const d = { verdict: "dead_link", cause: "c", step: "", pr_title: "", pr_body: "" };
  assertEquals(parseDiagnosis(d), d as Diagnosis);
  assertEquals(parseDiagnosis({ ...d, verdict: "merge_it" }), null);
  assertEquals(parseDiagnosis({ verdict: "dead_link" }), null);
});

Deno.test("the report gives each failing track its cause, and the PR when there is one", () => {
  const two = failure({ url: "https://soundcloud.com/u/two", title: "Two" });
  const both = entry({ pr: PR });
  both.tracks.push({ ...both.tracks[0], url: two.url });
  assertEquals(diagnosisLines([failure(), two], [both], pr("OPEN")), [
    `Song, Two: fix ready to review — the button is missed — ${PR}`,
  ]);
  assertEquals(diagnosisLines([failure({ attempts: 1 })], [], none), ["Song: failed once, trying again next run"]);
  assertEquals(diagnosisLines([failure({ state: "captcha_pending" })], [], none), [
    "Song: needs you — solve the captcha at https://gate.example/x",
  ]);
  assertEquals(diagnosisLines([failure()], [entry({ verdict: "needs_you", step: "buy it" })], none), ["Song: needs you — buy it"]);
});
