import { assert, assertEquals } from "jsr:@std/assert@^1";
import { join } from "@std/path";
import { Box, exec, readTestRun } from "./diagnose_box.ts";

Deno.test({
  name: "a timeout also ends what the command started, and returns on time",
  // exec returns without waiting for the killed process to be reaped, which reads as a leak.
  sanitizeOps: false,
  sanitizeResources: false,
  fn: async () => {
    const started = Date.now();
    const out = await exec("/bin/sh", ["-c", "sleep 30 & sleep 30"], { timeoutMs: 300 });
    assertEquals(out.code, 124);
    assert(Date.now() - started < 5000);
  },
});

Deno.test("input reaches the command, and one that never reads it is no error", async () => {
  assertEquals((await exec("/bin/cat", [], { input: "hello" })).stdout, "hello");
  assertEquals((await exec("/usr/bin/true", [], { input: "x".repeat(1_000_000) })).code, 0);
});

Deno.test("a test run is read from pytest's summary", () => {
  const text = "FAILED t/test_a.py::test_x - assert 1\nERROR t/test_b.py\n2 failed, 41 passed in 1s";
  const run = readTestRun({ code: 1, text });
  assertEquals([[...run.failed], run.passed], [["t/test_a.py::test_x", "t/test_b.py"], 41]);
});

const PROBE = `
import os, socket, subprocess, sys
outside, work = sys.argv[1], os.getcwd()
def attempt(name, action):
    try:
        action()
        print(name, "ALLOWED")
    except OSError:
        print(name, "blocked")
attempt("read", lambda: open(outside).read())
attempt("write", lambda: open(outside, "w"))
attempt("edit", lambda: open(work + "/CLAUDE.md", "a"))
attempt("network", lambda: socket.create_connection(("1.1.1.1", 53), 2))
attempt("ps", lambda: subprocess.run(["/bin/ps", "-E"], capture_output=True))
attempt("launchctl", lambda: subprocess.run(["/bin/launchctl", "list"], capture_output=True))
attempt("logs", lambda: open(work + "/logs/x", "w"))
`;

const ESCAPES = `
import subprocess, sys
import pytest

def test_ctypes():
    with pytest.raises(ImportError):
        __import__("cty" + "pes")

def test_popen():
    with pytest.raises(PermissionError):
        subprocess.run([sys.executable, "-S", "-c", "1"])

def test_the_block_cannot_be_found():
    assert not hasattr(sys.modules["__main__"], "refuse")
    with pytest.raises(PermissionError):
        __import__("g" + "c").get_objects()

def test_fork_exec():
    with pytest.raises(PermissionError):
        sys.modules["_posixsubprocess"].fork_exec()
`;

// Opt in: it builds a virtualenv, so it needs uv, macOS and this repository's history.
Deno.test({
  name: "code in the box can't reach outside it",
  ignore: Deno.build.os !== "darwin" || !Deno.env.get("TW_TEST_BOX"),
  fn: async () => {
    const outside = join(await Deno.makeTempDir(), "secret.txt");
    await Deno.writeTextFile(outside, "secret");
    const box = await Box.create(new URL("..", import.meta.url).pathname, "HEAD");
    try {
      await Deno.writeTextFile(join(box.work, "probe.py"), PROBE);
      const { stdout } = await box.sandboxed("python", ["probe.py", await Deno.realPath(outside)]);
      assertEquals(stdout.split("\n"), [
        "read blocked",
        "write blocked",
        "edit blocked",
        "network blocked",
        "ps blocked",
        "launchctl blocked",
        "logs ALLOWED",
      ]);
      assertEquals([...(await box.changes()).changed.keys()], ["probe.py"]);

      const test = "soundcloud_dl/tests/test_probe.py";
      await Deno.writeTextFile(join(box.work, test), ESCAPES);
      const run = await box.test([test]);
      assertEquals([run.passed, run.failed.size], [4, 0], run.text);
      await Deno.remove(join(box.work, test));
      await box.takeBaseline();
    } finally {
      await box.remove();
    }
    assertEquals(await Deno.readTextFile(outside), "secret");
  },
});
