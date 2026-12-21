import { assertEquals, assertRejects } from "jsr:@std/assert@^1";
import { dirname, join } from "@std/path";
import { must } from "./diagnose_box.ts";
import { commitFix, wrap } from "./diagnose_publish.ts";

const FILE = "soundcloud_dl/soundcloud_dl/new.py";

async function repo(): Promise<string> {
  const dir = join(await Deno.realPath(await Deno.makeTempDir()), "clone");
  await Deno.mkdir(dir);
  const git = (...args: string[]) => must("git", args, { cwd: dir });
  await git("init", "-q", "-b", "main");
  await git("config", "user.name", "t");
  await git("config", "user.email", "t@example.com");
  await git("config", "core.hooksPath", "/dev/null");
  await Deno.writeTextFile(join(dir, "a.txt"), "a");
  await git("add", "a.txt");
  await git("commit", "-q", "-m", "first");
  return dir;
}

function fix(over = {}) {
  return {
    branch: "nightly-fix/1-x",
    commit: "main",
    files: new Map([[FILE, "x = 1\n"]]),
    title: "fix: x",
    message: "why it broke",
    body: "",
    ...over,
  };
}

Deno.test("a fix is committed on its own branch; main and the checkout stay as they were", async () => {
  const dir = await repo();
  const git = (...args: string[]) => must("git", args, { cwd: dir });
  const before = await git("rev-parse", "main");
  await Deno.writeTextFile(join(dir, "a.txt"), "unsaved work");

  await commitFix(dir, fix());

  assertEquals(await git("rev-parse", "main"), before);
  assertEquals(await git("branch", "--show-current"), "main");
  assertEquals(await Deno.readTextFile(join(dir, "a.txt")), "unsaved work");
  assertEquals(await git("show", "--format=%s%n%b", "--name-only", "nightly-fix/1-x"), `fix: x\nwhy it broke\n\n\n${FILE}`);
  assertEquals((await git("worktree", "list")).split("\n").length, 1);
  await Deno.remove(dirname(dir), { recursive: true });
});

Deno.test("a failed commit still removes the worktree", async () => {
  const dir = await repo();
  await assertRejects(() => commitFix(dir, fix({ files: new Map([["a.txt", "a"]]) })));
  assertEquals((await must("git", ["worktree", "list"], { cwd: dir })).split("\n").length, 1);
  await assertRejects(() => commitFix(dir, fix({ branch: "main" })), Error, "not a nightly branch");
  await Deno.remove(dirname(dir), { recursive: true });
});

Deno.test("commit text is wrapped", () => {
  assertEquals(wrap("aa bb cc", 5), "aa bb\ncc");
});
