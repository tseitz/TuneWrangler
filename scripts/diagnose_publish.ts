/** Turns a checked fix into a pull request. Never touches main or the checkout it runs from. */
import { dirname, join } from "@std/path";
import { exec, must } from "./diagnose_box.ts";

export interface Fix {
  branch: string;
  commit: string;
  files: Map<string, string>;
  title: string;
  message: string;
  body: string;
}

export function wrap(text: string, width = 95): string {
  const lines = [""];
  for (const word of text.split(/\s+/)) {
    const line = lines.at(-1)!;
    if (line && line.length + 1 + word.length > width) lines.push(word);
    else lines[lines.length - 1] = line ? `${line} ${word}` : word;
  }
  return lines.join("\n");
}

/** Commits the fix on its own branch, in a worktree that is gone again when this returns. */
export async function commitFix(repo: string, fix: Fix): Promise<void> {
  if (!fix.branch.startsWith("nightly-fix/")) throw new Error(`not a nightly branch: ${fix.branch}`);
  const tree = join(`${repo.replace(/\/$/, "")}.worktrees`, fix.branch.replaceAll("/", "-"));
  await must("git", ["worktree", "add", "--no-track", "-b", fix.branch, tree, fix.commit], { cwd: repo });
  try {
    for (const [path, text] of fix.files) {
      await Deno.mkdir(dirname(join(tree, path)), { recursive: true });
      await Deno.writeTextFile(join(tree, path), text);
    }
    const paths = [...fix.files.keys()];
    await must("git", ["add", "--", ...paths], { cwd: tree });
    await must("git", ["commit", "-m", fix.title, "-m", wrap(fix.message), "--", ...paths], { cwd: tree });
  } finally {
    // --force only discards what a failed commit left; the fix came from the box, not from here.
    await must("git", ["worktree", "remove", "--force", tree], { cwd: repo });
  }
}

export async function openPr(repo: string, fix: Fix): Promise<string> {
  await commitFix(repo, fix);
  await must("git", ["push", "origin", `refs/heads/${fix.branch}:refs/heads/${fix.branch}`], { cwd: repo });
  const bodyFile = await Deno.makeTempFile({ prefix: "tw-pr-" });
  try {
    await Deno.writeTextFile(bodyFile, fix.body);
    const out = await must("gh", [
      "pr", "create", "--head", fix.branch, "--base", "main", "--title", fix.title, "--body-file", bodyFile,
    ], { cwd: repo });
    const url = out.match(/https:\/\/github\.com\/\S+\/pull\/\d+/)?.[0];
    if (!url) throw new Error(`gh printed no PR link: ${out.slice(-300)}`);
    const dropped = await exec("git", ["branch", "-D", fix.branch], { cwd: repo });
    if (dropped.code !== 0) console.error(`could not delete the local ${fix.branch}: ${dropped.text}`);
    return url;
  } catch (error) {
    throw new Error(`${fix.branch} was pushed, but its PR was not opened: ${error instanceof Error ? error.message : error}`);
  } finally {
    await Deno.remove(bodyFile);
  }
}
