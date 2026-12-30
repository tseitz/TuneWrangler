import { assertEquals } from "jsr:@std/assert@^1";
import { join } from "@std/path";

const SCRIPT = new URL("./nightly.sh", import.meta.url);

async function sandbox(clean: boolean) {
  const root = await Deno.makeTempDir();
  const at = (...parts: string[]) => join(root, ...parts);
  const bin = at("home", ".local", "bin");
  await Deno.mkdir(at("repo", "scripts", "droplet"), { recursive: true });
  await Deno.mkdir(at("repo", "logs", "soundcloud_dl"), { recursive: true });
  await Deno.mkdir(bin, { recursive: true });
  await Deno.copyFile(SCRIPT, at("repo", "scripts", "droplet", "nightly.sh"));

  const stubs: Record<string, string> = {
    flock: "exit 0",
    git: "exit 0",
    timeout: 'shift; exec "$@"',
    deno: `[[ "$*" == *--sc-actions* ]] || exit 0
echo '{"finished":${clean}}' >"${root}/repo/logs/soundcloud_dl/last_run.json"
echo x >>"${root}/downloads"; echo audio >"$HOME/inbox/soundcloud/track.wav"`,
    rclone: `[ -e "${root}/drive-down" ] && exit 1
[ "$1" != copyto ] || [ -e "$2" ] || exit 1
echo "$*" >>"${root}/drive"
[ "$1" != move ] || rm -f "$2"/*.wav`,
    jq: `case "$*" in *run_started_at*) echo now ;; *) echo ${clean} ;; esac`,
    date: 'case "$*" in "+%F") echo 2026-01-02 ;; "+%s" | -d*) echo 1000 ;; *) echo now ;; esac',
  };
  for (const [name, body] of Object.entries(stubs)) {
    await Deno.writeTextFile(join(bin, name), `#!/bin/bash\n${body}\n`, { mode: 0o755 });
  }

  await Deno.writeTextFile(at("repo", "logs", "soundcloud_dl", "track_index.json"), "{}");

  const lines = async (name: string) => {
    try {
      return (await Deno.readTextFile(at(name))).trim().split("\n");
    } catch (error) {
      if (error instanceof Deno.errors.NotFound) return [];
      throw error;
    }
  };
  return {
    poll: async (times: number) => {
      for (let i = 0; i < times; i++) {
        await new Deno.Command("bash", {
          args: [at("repo", "scripts", "droplet", "nightly.sh")],
          env: { HOME: at("home") },
          stdout: "null",
          stderr: "null",
        }).output();
      }
    },
    driveDown: () => Deno.writeTextFile(at("drive-down"), ""),
    driveUp: () => Deno.remove(at("drive-down")),
    setDay: async (value: string) => {
      await Deno.mkdir(at("repo", "logs", "nightly"), { recursive: true });
      await Deno.writeTextFile(at("repo", "logs", "nightly", "droplet-2026-01-02"), value);
    },
    rerunToday: () => Deno.remove(at("repo", "logs", "nightly", "droplet-2026-01-02")),
    record: async () => JSON.parse(await Deno.readTextFile(at("repo", "logs", "soundcloud_dl", "last_run.json"))),
    downloads: async () => (await lines("downloads")).length,
    published: async () => (await lines("drive")).filter((l) => l.includes("state/last_run.json")).length,
    uploaded: async () => (await lines("drive")).filter((l) => l.startsWith("move")).length,
    cleanup: () => Deno.remove(root, { recursive: true }),
  };
}

Deno.test("droplet nightly: a clean download runs once even while Drive refuses uploads", async () => {
  const box = await sandbox(true);
  try {
    await box.driveDown();
    await box.poll(5);
    assertEquals(await box.downloads(), 1);
    assertEquals(await box.published(), 0);

    await box.driveUp();
    await box.poll(3);
    assertEquals(await box.downloads(), 1);
    assertEquals(await box.uploaded(), 1);
    assertEquals(await box.published(), 1);
  } finally {
    await box.cleanup();
  }
});

Deno.test("droplet nightly: an unclean download stops at three attempts while Drive is down", async () => {
  const box = await sandbox(false);
  try {
    await box.driveDown();
    await box.poll(6);
    assertEquals(await box.downloads(), 3);
  } finally {
    await box.cleanup();
  }
});

Deno.test("droplet nightly: a third attempt that died before settling is not followed by a fourth", async () => {
  const box = await sandbox(false);
  try {
    await box.setDay("3");
    await box.poll(2);
    assertEquals(await box.downloads(), 0);
    assertEquals(await box.published(), 1);
    const record = await box.record();
    assertEquals([record.finished, record.needs_attention], [false, []]);
  } finally {
    await box.cleanup();
  }
});

Deno.test("droplet nightly: running a settled day again publishes the new run", async () => {
  const box = await sandbox(true);
  try {
    await box.poll(2);
    await box.rerunToday();
    await box.poll(2);
    assertEquals(await box.downloads(), 2);
    assertEquals(await box.published(), 2);
  } finally {
    await box.cleanup();
  }
});
