import { assertEquals } from "jsr:@std/assert@^1";
import { join } from "@std/path";
import { mergeTrackIndex, moveNew } from "./nightly_pull.ts";

Deno.test("moveNew moves new files, nested ones too, and never overwrites", async () => {
  const from = await Deno.makeTempDir();
  const to = await Deno.makeTempDir();
  await Deno.mkdir(join(from, "laylo", "artist-drop"), { recursive: true });
  await Deno.writeTextFile(join(from, "a.wav"), "new a");
  await Deno.writeTextFile(join(from, "laylo", "artist-drop", "b.wav"), "b");
  await Deno.writeTextFile(join(from, ".DS_Store"), "");
  await Deno.writeTextFile(join(from, "same.wav"), "incoming");
  await Deno.writeTextFile(join(to, "same.wav"), "already here");

  const result = await moveNew(from, to);

  assertEquals(result.moved.sort(), ["a.wav", "laylo/artist-drop/b.wav"]);
  assertEquals(result.kept, ["same.wav"]);
  assertEquals(await Deno.readTextFile(join(to, "a.wav")), "new a");
  assertEquals(await Deno.readTextFile(join(to, "laylo", "artist-drop", "b.wav")), "b");
  assertEquals(await Deno.readTextFile(join(to, "same.wav")), "already here");
  assertEquals(await Deno.readTextFile(join(from, "same.wav")), "incoming");
  assertEquals(await Array.fromAsync(Deno.readDir(to), (e) => e.name).then((n) => n.sort()), ["a.wav", "laylo", "same.wav"]);
});

Deno.test("moveNew on a missing folder moves nothing", async () => {
  const to = await Deno.makeTempDir();
  assertEquals(await moveNew(join(to, "nope"), to), { moved: [], kept: [] });
});

Deno.test("the droplet's track index entries win over the laptop's", () => {
  assertEquals(mergeTrackIndex({ a: 1, b: 1 }, { b: 2, c: 2 }), { a: 1, b: 2, c: 2 });
});
