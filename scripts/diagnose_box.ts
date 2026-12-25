/**
 * A throwaway copy of the downloader for one diagnosis. A session that read untrusted pages edits
 * it, so nothing in it runs outside the macOS sandbox: no network, no keychain, no other programs,
 * no reading the rest of the home folder, and no writing to the code while it is being checked.
 * The profile can't stop ctypes reading other processes' environments, so RUN_TESTS and
 * changeProblem() both refuse it.
 */
import { dirname, join, relative } from "@std/path";
import { walk } from "@std/fs";
import { isTest } from "./diagnose_lib.ts";

const PROFILE = `(version 1)
(allow default)
(deny network*)
(deny mach-lookup)
(deny appleevent-send)
(deny signal)
(allow signal (target same-sandbox))
(deny process-exec*)
(allow process-exec* (subpath (param "VENV")) (subpath (param "PYTHON")))
(deny file-map-executable)
(allow file-map-executable (subpath (param "VENV")) (subpath (param "PYTHON")) (subpath "/usr/lib") (subpath "/System"))
(deny file-read* (subpath "/Users") (subpath "/Volumes") (subpath "/private/tmp") (subpath "/private/var/folders"))
(allow file-read-metadata)
(allow file-read* (subpath (param "ROOT")) (subpath (param "PYTHON")))
(deny file-write*)
(allow file-write* (subpath (param "TMP")) (subpath (param "WRITABLE")) (literal "/dev/null"))
`;
/** Runs pytest with ctypes and new programs refused, since the profile can't refuse ctypes. */
const RUN_TESTS = `
import _posixsubprocess, subprocess, sys

def install():
    def refuse(event, args):
        if event == "object.__setattr__" and args[0] is refuse:
            raise PermissionError("the block can't be rewritten")
        if event.startswith(("ctypes.", "gc.get_")) or event in {"os.exec", "os.posix_spawn", "subprocess.Popen"}:
            raise PermissionError(f"{event} is not allowed here")
        if event == "import" and args[0] in {"ctypes", "_ctypes"}:
            raise ImportError(f"{args[0]} is not allowed here")

    def no_fork_exec(*_):
        raise PermissionError("starting a program is not allowed here")

    _posixsubprocess.fork_exec = subprocess._fork_exec = no_fork_exec
    sys.addaudithook(refuse)

install()
sys.path.insert(0, "")
import pytest
sys.exit(pytest.main(sys.argv[1:]))
`;
const PACKAGE = "soundcloud_dl/soundcloud_dl";
const TESTS = "soundcloud_dl/tests/";
const CHECK_TIMEOUT_MS = 10 * 60_000;
const MAX_OUTPUT = 12_000;

export interface Output {
  code: number;
  stdout: string;
  /** Both streams, for a person or a session to read. */
  text: string;
}

export async function exec(
  cmd: string,
  args: string[],
  options: { cwd?: string; env?: Record<string, string>; clearEnv?: boolean; timeoutMs?: number; input?: string } = {},
): Promise<Output> {
  const { timeoutMs = 5 * 60_000, input, ...rest } = options;
  const child = new Deno.Command(cmd, {
    args,
    ...rest,
    stdin: input === undefined ? "null" : "piped",
    stdout: "piped",
    stderr: "piped",
    // Its own process group, so the timeout also ends anything it started.
    detached: true,
  }).spawn();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timedOut = new Promise<null>((resolve) => timer = setTimeout(() => resolve(null), timeoutMs));
  const output = child.output();
  if (input !== undefined) {
    // A child that quits early closes the pipe; its exit code and output say why.
    await new Blob([input]).stream().pipeTo(child.stdin).catch(() => undefined);
  }
  const out = await Promise.race([output, timedOut]);
  clearTimeout(timer);
  if (!out) {
    output.catch(() => undefined);
    try {
      Deno.kill(-child.pid, "SIGKILL");
    } catch (e) {
      if (!(e instanceof Deno.errors.NotFound)) throw e;
    }
    return { code: 124, stdout: "", text: `${cmd} timed out after ${timeoutMs / 1000}s` };
  }
  const decode = (bytes: Uint8Array) => new TextDecoder().decode(bytes);
  const stdout = decode(out.stdout).trim();
  return { code: out.code, stdout, text: `${stdout}\n${decode(out.stderr)}`.trim() };
}

export async function must(cmd: string, args: string[], options: Parameters<typeof exec>[2] = {}): Promise<string> {
  const { code, stdout, text } = await exec(cmd, args, options);
  if (code !== 0) throw new Error(`${cmd} ${args[0]} exited ${code}: ${text.slice(-500)}`);
  return stdout;
}

export interface TestRun {
  code: number;
  failed: Set<string>;
  passed: number;
  text: string;
}

export function readTestRun({ code, text }: Pick<Output, "code" | "text">): TestRun {
  const failed = [...text.matchAll(/^(?:FAILED|ERROR) (\S+)/gm)].map((m) => m[1]);
  return { code, failed: new Set(failed), passed: Number(text.match(/(\d+) passed/)?.[1] ?? 0), text };
}

export interface Changes {
  changed: Map<string, string>;
  deleted: string[];
}

export type CheckResult = { problem: string } | { problem: null; files: Map<string, string>; redTests: string[] };

export class Box {
  private baseline: TestRun | null = null;

  private constructor(readonly root: string, private readonly python: string) {}

  get work(): string {
    return join(this.root, "work");
  }

  get evidence(): string {
    return join(this.root, "evidence");
  }

  static async create(repo: string, commit: string): Promise<Box> {
    // sandbox-exec matches real paths, and the temp folder is behind a symlink.
    const root = await Deno.realPath(await Deno.makeTempDir({ prefix: "tw-diagnose-" }));
    try {
      const tar = join(root, "code.tar");
      await must("git", ["archive", "-o", tar, commit, "soundcloud_dl", "CLAUDE.md"], { cwd: repo });
      for (const dir of ["work", "base", "evidence", "tmp"]) await Deno.mkdir(join(root, dir));
      for (const dir of ["work", "base"]) await must("tar", ["-xf", tar, "-C", join(root, dir)]);
      await Deno.mkdir(join(root, "work", "logs"));
      await Deno.writeTextFile(join(root, "profile.sb"), PROFILE);
      await Deno.writeTextFile(join(root, "run_tests.py"), RUN_TESTS);
      // Before any session: this builds the package, outside the sandbox.
      await must("uv", ["sync", "--frozen", "--project", "soundcloud_dl"], {
        cwd: join(root, "work"),
        env: { UV_PROJECT_ENVIRONMENT: join(root, "venv") },
      });
      const interpreter = await Deno.realPath(join(root, "venv/bin/python"));
      return new Box(root, dirname(dirname(dirname(interpreter))));
    } catch (error) {
      await Deno.remove(root, { recursive: true });
      throw error;
    }
  }

  async remove(): Promise<void> {
    await Deno.remove(this.root, { recursive: true });
  }

  async addEvidence(name: string, from: string): Promise<string> {
    const to = join(this.evidence, name);
    for await (const entry of walk(from, { includeDirs: false, includeSymlinks: false })) {
      const dest = join(to, relative(from, entry.path));
      await Deno.mkdir(dirname(dest), { recursive: true });
      await Deno.copyFile(entry.path, dest);
    }
    return to;
  }

  /** `writable` is the one folder besides the temp folder that the command may write to. */
  sandboxed(tool: string, args: string[], writable = join(this.work, "logs")): Promise<Output> {
    const tmp = join(this.root, "tmp");
    const venv = join(this.root, "venv");
    const params = { ROOT: this.root, VENV: venv, PYTHON: this.python, TMP: tmp, WRITABLE: writable };
    const defines = Object.entries(params).flatMap(([k, v]) => ["-D", `${k}=${v}`]);
    return exec("/usr/bin/sandbox-exec", [
      ...defines,
      "-f",
      join(this.root, "profile.sb"),
      join(venv, "bin", tool),
      ...args,
    ], {
      cwd: this.work,
      clearEnv: true,
      env: { HOME: tmp, TMPDIR: tmp, PATH: "/usr/bin:/bin", LANG: "en_US.UTF-8", PYTHONDONTWRITEBYTECODE: "1" },
      timeoutMs: CHECK_TIMEOUT_MS,
    });
  }

  async test(paths: string[]): Promise<TestRun> {
    return readTestRun(await this.sandboxed("python", [join(this.root, "run_tests.py"), "-q", "-p", "no:cacheprovider", ...paths]));
  }

  /** A few tests need a port or a signal the sandbox denies, so a fix is held to what passed before it. */
  async takeBaseline(): Promise<void> {
    const run = await this.test([TESTS]);
    if (run.passed === 0) throw new Error(`the tests don't run in the sandbox: ${run.text.slice(-500)}`);
    this.baseline = run;
  }

  async changes(): Promise<Changes> {
    const list = async (dir: string) => {
      const files = new Map<string, boolean>();
      for await (const e of walk(dir, { includeDirs: false, followSymlinks: false })) {
        const path = relative(dir, e.path);
        if (!path.startsWith("logs/")) files.set(path, e.isSymlink);
      }
      return files;
    };
    const [before, after] = [await list(join(this.root, "base")), await list(this.work)];
    const changed = new Map<string, string>();
    for (const [path, symlink] of after) {
      if (symlink) {
        changed.set(`${path} (symlink)`, "");
        continue;
      }
      const text = await Deno.readTextFile(join(this.work, path));
      if (!before.has(path) || text !== await this.base(path)) changed.set(path, text);
    }
    return { changed, deleted: [...before.keys()].filter((p) => !after.has(p)) };
  }

  base(path: string): Promise<string> {
    return Deno.readTextFile(join(this.root, "base", path)).catch((e) => {
      if (e instanceof Deno.errors.NotFound) return "";
      throw e;
    });
  }

  /** The checks a commit needs, plus proof that a changed test fails without the fix. */
  async check(paths: string[]): Promise<CheckResult> {
    if (!this.baseline) throw new Error("takeBaseline() first");
    const sources = paths.filter((p) => !isTest(p));
    const tests = paths.filter(isTest);
    const python = sources.filter((p) => p.endsWith(".py"));
    if (python.length) {
      const format = await this.sandboxed("ruff", ["format", "--no-cache", ...python], join(this.work, PACKAGE));
      if (format.code !== 0) return { problem: tail("ruff format", format.text) };
    }
    // What is checked below is what gets published: the checks can't write to the code.
    const files = new Map<string, string>();
    for (const path of paths) files.set(path, await Deno.readTextFile(join(this.work, path)));

    const red = await this.withoutFix(sources, () => this.test(tests));
    const redTests = [...red.failed].filter((t) => !this.baseline!.failed.has(t));
    if (redTests.length === 0) {
      return { problem: tail("The changed tests pass without the source change, so they prove nothing", red.text) };
    }

    const green = await this.test([TESTS]);
    const broken = [...green.failed].filter((t) => !this.baseline!.failed.has(t));
    if (broken.length || ![0, 1].includes(green.code)) return { problem: tail("pytest", green.text) };
    if (green.passed < this.baseline.passed) {
      return { problem: `Only ${green.passed} tests pass; ${this.baseline.passed} did before the change.` };
    }
    for (const [tool, args] of [
      ["ruff", ["check", "--no-cache", PACKAGE]],
      ["ty", ["check", "--python", join(this.root, "venv"), PACKAGE]],
    ] as const) {
      const { code, text } = await this.sandboxed(tool, [...args]);
      if (code !== 0) return { problem: tail(`${tool} check`, text) };
    }
    return { problem: null, files, redTests };
  }

  private async withoutFix<T>(sources: string[], action: () => Promise<T>): Promise<T> {
    const fixed = new Map<string, string>();
    for (const path of sources) {
      fixed.set(path, await Deno.readTextFile(join(this.work, path)));
      const before = await this.base(path);
      if (before) await Deno.writeTextFile(join(this.work, path), before);
      else await Deno.remove(join(this.work, path));
    }
    try {
      return await action();
    } finally {
      for (const [path, text] of fixed) await Deno.writeTextFile(join(this.work, path), text);
    }
  }
}

function tail(what: string, text: string): string {
  return `${what}:\n${text.slice(-MAX_OUTPUT)}`;
}
