import { walk } from "@std/fs";
import { dirname, join, relative } from "@std/path";

export interface MoveResult {
  moved: string[];
  /** Already at the destination: left where they were, never overwritten. */
  kept: string[];
}

/** Moves every file under `from` to the same path under `to`, across volumes. */
export async function moveNew(from: string, to: string): Promise<MoveResult> {
  const result: MoveResult = { moved: [], kept: [] };
  let entries;
  try {
    entries = await Array.fromAsync(walk(from, { includeDirs: false, skip: [/(^|\/)\./] }));
  } catch (e) {
    if (e instanceof Deno.errors.NotFound) return result;
    throw e;
  }
  for (const entry of entries) {
    const rel = relative(from, entry.path);
    const dest = join(to, rel);
    await Deno.mkdir(dirname(dest), { recursive: true });
    if (await exists(dest)) {
      result.kept.push(rel);
      continue;
    }
    // Copied under a hidden name and renamed in place, so rM never sees half a file.
    const partial = join(dirname(dest), `.${rel.split("/").pop()}.tw-partial`);
    try {
      await Deno.copyFile(entry.path, partial);
      await Deno.rename(partial, dest);
    } catch (e) {
      await Deno.remove(partial).catch(() => {});
      throw e;
    }
    await Deno.remove(entry.path);
    result.moved.push(rel);
  }
  return result;
}

async function exists(path: string): Promise<boolean> {
  try {
    await Deno.lstat(path);
    return true;
  } catch (e) {
    if (e instanceof Deno.errors.NotFound) return false;
    throw e;
  }
}

/** The droplet's entries win: it is the one downloading now. */
export function mergeTrackIndex(
  local: Record<string, unknown>,
  remote: Record<string, unknown>,
): Record<string, unknown> {
  return { ...local, ...remote };
}
