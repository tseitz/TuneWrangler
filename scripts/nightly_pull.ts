import { walk } from "@std/fs";
import { basename, dirname, extname, join, relative } from "@std/path";

export interface MoveResult {
  moved: string[];
  /** Already at the destination: parked under `park`, never overwritten. */
  kept: string[];
}

/** Moves every file under `from` to the same path under `to`, across volumes. */
export async function moveNew(from: string, to: string, park: string): Promise<MoveResult> {
  const result: MoveResult = { moved: [], kept: [] };
  let entries;
  try {
    entries = await Array.fromAsync(walk(from, { includeDirs: false, includeSymlinks: false }));
  } catch (e) {
    if (e instanceof Deno.errors.NotFound) return result;
    throw e;
  }
  for (const entry of entries) {
    const rel = relative(from, entry.path);
    if (rel.split("/").some((part) => part.startsWith("."))) continue;
    const dest = join(to, rel);
    await Deno.mkdir(dirname(dest), { recursive: true });
    try {
      // Claims the name atomically; the rename below then only ever replaces this placeholder.
      (await Deno.open(dest, { createNew: true, write: true })).close();
    } catch (e) {
      if (!(e instanceof Deno.errors.AlreadyExists)) throw e;
      // Out of the staging folder, or the next fetch would overwrite it.
      await Deno.mkdir(dirname(join(park, rel)), { recursive: true });
      await Deno.rename(entry.path, join(park, rel));
      result.kept.push(rel);
      continue;
    }
    const partial = join(dirname(dest), `.${basename(rel)}.tw-partial`);
    try {
      await Deno.copyFile(entry.path, partial);
      await Deno.rename(partial, dest);
    } catch (e) {
      await Deno.remove(partial).catch(() => {});
      await Deno.remove(dest).catch(() => {});
      throw e;
    }
    await Deno.remove(entry.path);
    result.moved.push(rel);
  }
  return result;
}

function isFacts(value: unknown): boolean {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const url = (value as { url?: unknown }).url;
  if (typeof url !== "string") return false;
  try {
    const { protocol, hostname } = new URL(url);
    const host = hostname.toLowerCase().replace(/\.$/, "");
    return protocol === "https:" && (host === "soundcloud.com" || host.endsWith(".soundcloud.com"));
  } catch {
    return false;
  }
}

/**
 * Adds the droplet's entry only for a file that is here to name, only if it is a SoundCloud record,
 * and never over a local one: prune trusts these URLs as proof a track is collected, and removes
 * it with the owner token.
 */
export function mergeTrackIndex(
  local: Record<string, unknown>,
  remote: unknown,
  stemsHere: Set<string>,
): Record<string, unknown> {
  if (typeof remote !== "object" || remote === null || Array.isArray(remote)) return local;
  const taken = Object.entries(remote).filter(([stem, facts]) => stemsHere.has(stem) && isFacts(facts));
  return { ...Object.fromEntries(taken), ...local };
}

/** File names without extension, as track_index.json keys them. */
export async function stemsIn(folder: string): Promise<Set<string>> {
  const stems = new Set<string>();
  try {
    for await (const e of Deno.readDir(folder)) {
      if (e.isFile) stems.add(basename(e.name, extname(e.name)));
    }
  } catch (e) {
    if (!(e instanceof Deno.errors.NotFound)) throw e;
  }
  return stems;
}
