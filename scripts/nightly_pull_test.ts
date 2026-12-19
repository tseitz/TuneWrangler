import { assertEquals } from "jsr:@std/assert@^1";
import { join } from "@std/path";
import { mergeTrackIndex, moveNew, stemsIn } from "./nightly_pull.ts";

Deno.test("moveNew moves new files, nested ones too, and parks a clash instead of overwriting", async () => {
  const from = await Deno.makeTempDir();
  const to = await Deno.makeTempDir();
  const park = join(await Deno.makeTempDir(), "kept");
  await Deno.mkdir(join(from, "laylo", "artist-drop"), { recursive: true });
  await Deno.writeTextFile(join(from, "a.wav"), "new a");
  await Deno.writeTextFile(join(from, "laylo", "artist-drop", "b.wav"), "b");
  await Deno.writeTextFile(join(from, ".DS_Store"), "");
  await Deno.writeTextFile(join(from, "same.wav"), "incoming");
  await Deno.writeTextFile(join(to, "same.wav"), "already here");

  const result = await moveNew(from, to, park);

  assertEquals(result.moved.sort(), ["a.wav", "laylo/artist-drop/b.wav"]);
  assertEquals(result.kept, ["same.wav"]);
  assertEquals(await Deno.readTextFile(join(to, "a.wav")), "new a");
  assertEquals(await Deno.readTextFile(join(to, "laylo", "artist-drop", "b.wav")), "b");
  assertEquals(await Deno.readTextFile(join(to, "same.wav")), "already here");
  assertEquals(await Deno.readTextFile(join(park, "same.wav")), "incoming");
  assertEquals((await Array.fromAsync(Deno.readDir(to), (e) => e.name)).sort(), ["a.wav", "laylo", "same.wav"]);
});

Deno.test("moveNew on a missing folder moves nothing", async () => {
  const to = await Deno.makeTempDir();
  assertEquals(await moveNew(join(to, "nope"), to, join(to, "kept")), { moved: [], kept: [] });
});

Deno.test("moveNew skips symlinks", async () => {
  const from = await Deno.makeTempDir();
  const to = await Deno.makeTempDir();
  const secret = join(await Deno.makeTempDir(), "secret.txt");
  await Deno.writeTextFile(secret, "s");
  await Deno.symlink(secret, join(from, "link.wav"));
  assertEquals(await moveNew(from, to, join(to, "kept")), { moved: [], kept: [] });
});

Deno.test("the droplet's track index adds only SoundCloud records for files here, never over local ones", () => {
  const sc = (u: string) => ({ url: u, uploader: "x" });
  const remote = {
    here: sc("https://soundcloud.com/a/b"),
    "not here": sc("https://soundcloud.com/a/c"),
    "here too": sc("https://evil.example/a"),
    third: "nope",
    lookalike: sc("https://evilsoundcloud.com/a"),
  };
  const merged = mergeTrackIndex({ old: 1 }, remote, new Set(["here", "here too", "third", "lookalike"]));
  assertEquals(merged, { old: 1, here: sc("https://soundcloud.com/a/b") });
  const kept = mergeTrackIndex({ here: sc("https://soundcloud.com/mine") }, remote, new Set(["here"]));
  assertEquals(kept, { here: sc("https://soundcloud.com/mine") });
  assertEquals(mergeTrackIndex({ old: 1 }, [1, 2], new Set(["0"])), { old: 1 });
});

Deno.test("stemsIn names files without their extension", async () => {
  const dir = await Deno.makeTempDir();
  await Deno.writeTextFile(join(dir, "Artist - Title.wav"), "");
  await Deno.mkdir(join(dir, "laylo"));
  assertEquals(await stemsIn(dir), new Set(["Artist - Title"]));
});
