import { DownloadedSong, LocalSong, Song, Tags } from "../models/Song.ts";
import { FolderLocation } from "../models/types.ts";
import { getPath, loadConfig, validatePaths } from "../../config/index.ts";
import { logError } from "./errors.ts";
// ffmpeg npm package no longer needed - using Deno.Command for all conversions
import nodeId3 from "node-id3";
import { basename, dirname, extname, join } from "@std/path";
import { Semaphore } from "../models/Semaphore.ts";
import { id3Flags } from "../tagging.ts";
import { normalizeUnicode } from "./unicode.ts";
import type { DuplicateOf } from "../manifest.ts";

const MAX_CONCURRENT_OPERATIONS = 10;
const semaphore = new Semaphore(MAX_CONCURRENT_OPERATIONS);

export function getFolder(type: FolderLocation): string {
  return getPath(type);
}

export function logWithBreak(message: string): void {
  console.log(message);
  console.log(`
----------------------------------
`);
}

/**
 * Validates the current configuration and logs any issues
 */
export async function validateConfiguration(): Promise<boolean> {
  try {
    const config = loadConfig();
    const validation = await validatePaths(config);

    if (!validation.valid) {
      console.warn(" ⚠️  Configuration validation issues:");
      validation.errors.forEach((error) => console.warn(`  - ${error}`));
      console.warn("\nSet the missing TUNEWRANGLER_*_PATH variables in .env.");
    }

    console.log("✅ Configuration validation passed");
    return true;
  } catch (error) {
    logError(error, { operation: "validateConfiguration" });
    return false;
  }
}

/**
 * Hash-based music cache for O(1) duplicate detection.
 * Replaces the old array-based O(n) linear scan approach.
 */
export class MusicCache {
  private keys = new Map<string, DuplicateOf>();

  private static normalizeKey(artist: string, title: string): string {
    // Folded the same way the parser folds filenames, so "Reece Rosé" in an older file
    // matches the "Reece Rose" a new download is renamed to.
    const fold = (text: string) => normalizeUnicode((text || "").normalize("NFC")).toUpperCase();
    return `${fold(artist)}|||${fold(title)}`;
  }

  add(song: Song, origin: DuplicateOf): void {
    this.keys.set(MusicCache.normalizeKey(song.artist, song.title), origin);
  }

  has(song: Song): boolean {
    return this.keys.has(MusicCache.normalizeKey(song.artist, song.title));
  }

  /** What an earlier add() for the same track came from. */
  match(song: Song): DuplicateOf | undefined {
    return this.keys.get(MusicCache.normalizeKey(song.artist, song.title));
  }

  get size(): number {
    return this.keys.size;
  }
}

export async function cacheMusic(cacheDir: string): Promise<MusicCache> {
  const cache = new MusicCache();

  for await (const cacheEntry of Deno.readDir(cacheDir)) {
    if (cacheEntry.isFile) {
      const song = new LocalSong(cacheEntry.name, cacheDir);
      cache.add(song, { file: cacheEntry.name });
    }
  }

  return cache;
}

export function removeX(string: string) {
  return string.replace(/\sx\s/g, ", ");
}

export function addX(string: string) {
  return string.replace(/\,\s/g, " x ");
}


export function checkIfDuplicate(song: Song, cache: MusicCache): boolean {
  return cache.has(song);
}

export function dropReleaseType(str: string): string {
  return str.replace(/(?: -)+ (?:Single|EP)\b/g, "");
}

export function fixItunesLabeling(str: string): string {
  str = dropReleaseType(str);
  str = str.replaceAll(/\s?\/\s?/g, " x ");
  str = str.replaceAll(", ", " ");
  return str;
}

/**
 * Detects the bit depth of an audio file using ffprobe.
 * Returns 16 or 24 (defaults to 16 if detection fails).
 */
async function detectBitDepth(filePath: string): Promise<16 | 24> {
  try {
    const probeCommand = new Deno.Command("ffprobe", {
      args: [
        "-v", "error",
        "-select_streams", "a:0",
        "-show_entries", "stream=bits_per_raw_sample,bits_per_sample",
        "-of", "default=noprint_wrappers=1:nokey=0",
        filePath,
      ],
    });
    const result = await probeCommand.output();
    if (result.success) {
      const output = new TextDecoder().decode(result.stdout);
      const match = output.match(/bits_per_raw_sample=(\d+)/);
      const matchFallback = output.match(/bits_per_sample=(\d+)/);
      const bits = parseInt(match?.[1] || matchFallback?.[1] || "16", 10);
      if (bits >= 24) return 24;
    }
  } catch {
    console.log("Could not detect bit depth, defaulting to 16-bit");
  }
  return 16;
}

async function convertToAiff(song: Song, outputFile: string, _artworkFile?: string) {
  try {
    const bitDepth = await detectBitDepth(song.fullFilename);
    const codec = bitDepth === 24 ? "pcm_s24be" : "pcm_s16be";
    console.log(`Converting to AIFF (${bitDepth}-bit): ${song.filename}`);

    const convertCommand = new Deno.Command("ffmpeg", {
      args: [
        "-i",
        song.fullFilename,
        "-c:a",
        codec,
        "-map_metadata",
        "0",
        "-metadata",
        `title=${song.title}`,
        "-metadata",
        `artist=${song.artist}`,
        "-metadata",
        `album=${song.album}`,
        "-metadata",
        `album_artist=${song.artist}`,
        ...id3Flags(".aiff"),
        "-f",
        "aiff",
        "-y",
        outputFile,
      ],
    });
    const convertResult = await convertCommand.output();
    if (!convertResult.success) {
      throw new Error(
        `FFmpeg conversion failed: ${new TextDecoder().decode(convertResult.stderr)}`
      );
    } else {
      console.log("Conversion successful");
    }
  } catch (error) {
    console.error("An error occurred:", error);
    throw error;
  }
}

export function mergeMetadata(song: Song) {
  const id3Tags = nodeId3.read(song.fullFilename);

  song.tags = {
    title: song.title,
    artist: song.artist,
    album: song.album,
    performerInfo: song.artist,
  };

  return { ...id3Tags, ...song.tags } as nodeId3.Tags & Partial<Tags>;
}

/** Destinations a move in this process is writing. Lower-cased: the Collection drive is exFAT,
 * which treats names differing only in case as the same file. */
const claimedPaths = new Set<string>();

async function pathExists(path: string): Promise<boolean> {
  try {
    await Deno.lstat(path);
    return true;
  } catch (error) {
    if (error instanceof Deno.errors.NotFound) return false;
    throw error;
  }
}

/**
 * The exFAT drive lists names decomposed (NFD) but unlinks only under the form the file was
 * created with, so a name read from a listing can stat fine and still fail to delete.
 */
export async function removeAnyForm(
  path: string,
  remove: (path: string) => Promise<void> = (p) => Deno.remove(p),
): Promise<void> {
  try {
    await remove(path);
  } catch (error) {
    if (!(error instanceof Deno.errors.NotFound)) throw error;
    for (const form of ["NFC", "NFD"] as const) {
      const other = path.normalize(form);
      if (other === path) continue;
      try {
        return await remove(other);
      } catch (retry) {
        if (!(retry instanceof Deno.errors.NotFound)) throw retry;
      }
    }
    throw error;
  }
}

async function removeIfPresent(path: string): Promise<void> {
  try {
    await Deno.remove(path);
  } catch (error) {
    if (!(error instanceof Deno.errors.NotFound)) throw error;
  }
}

/**
 * Writes the renamed, tagged file into moveDir, never over an existing file. ffmpeg writes a
 * hidden temp file beside the destination that is renamed into place, so a crash never leaves a
 * truncated file under a real name. rename(2) replaces its target, so the claim and the exists
 * check are what prevent an overwrite; across processes, rM's run lock covers it.
 */
export async function renameAndMove(
  moveDir: string,
  song: Song,
  mergedMetadata?: nodeId3.Tags & Partial<Tags>,
  clear: boolean = false
) {
  const isMp3 = song.extension === ".mp3";
  // All non-MP3 formats (WAV, M4A, FLAC, OGG, OPUS, etc.) → AIFF
  // extname of the final name, not the source's: an edited name may not end in the source's extension.
  const stem = song.finalFilename.slice(0, song.finalFilename.length - extname(song.finalFilename).length);
  const finalName = isMp3 ? song.finalFilename : `${stem}.aiff`;
  const finalPath = `${moveDir}${finalName}`;
  if (!stem.trim() || finalName !== basename(finalName) || finalName.includes("\0")) {
    throw new Error(`refusing to move ${song.fullFilename}: "${finalName}" is not a plain file name`);
  }

  // Claimed before the first await, so two moves to one name in this process can't both pass.
  const claim = finalPath.normalize("NFC").toLowerCase();
  if (claimedPaths.has(claim)) {
    throw new Error(`refusing to overwrite ${finalPath}: another move in this run is writing it`);
  }
  claimedPaths.add(claim);

  try {
    await semaphore.acquire();
    try {
      if (await pathExists(finalPath)) throw new Error(`refusing to overwrite ${finalPath}`);

      let tempImageFile: string | undefined;
      if (mergedMetadata && typeof mergedMetadata.image === "object" && mergedMetadata.image !== null) {
        tempImageFile = join(Deno.makeTempDirSync(), `cover-${song.title}.jpg`);
        await Deno.writeFile(tempImageFile, mergedMetadata.image.imageBuffer);
      }

      // Keeps the real extension: retagMp3 lets ffmpeg infer the format from it.
      const partialPath = `${moveDir}.tw-partial-${Deno.pid}-${crypto.randomUUID().slice(0, 8)}-${finalName}`;
      try {
        if (isMp3) await retagMp3(song, partialPath, tempImageFile);
        else await convertToAiff(song, partialPath, tempImageFile);
        await Deno.rename(partialPath, finalPath);
      } catch (error) {
        await removeIfPresent(partialPath).catch((cleanup) =>
          console.error(`Could not remove ${partialPath}: ${cleanup}`)
        );
        throw error;
      }

      if (clear) await removeAnyForm(song.fullFilename);

      if (tempImageFile) await Deno.remove(tempImageFile);
    } finally {
      semaphore.release();
    }
  } finally {
    claimedPaths.delete(claim);
  }
}

/**
 * Converts a local FLAC (or other lossless) file to AIFF with proper metadata.
 * Preserves original bit depth (16 or 24-bit) and removes the source file on success.
 */
export async function convertLocalToAiff(moveDir: string, song: LocalSong) {
  song.tags = {
    title: song.title,
    artist: song.artist,
    album: song.album,
  };

  if (song.tags) {
    const outputFile = `${moveDir}${song.filename.slice(0, song.filename.lastIndexOf("."))}.aiff`;

    try {
      await convertToAiff(song, outputFile);
      await Deno.remove(song.fullFilename);
    } catch (e) {
      console.log(e, song.filename);
    }
  } else {
    console.log("No tags for, leaving in place: ", song.filename);
  }
}

/**
 * Copies `${startDir}${name}` to `${backupDir}${backupName}`, creating its folders. Refuses an
 * existing target: the caller deletes the original next, so an overwritten backup loses a file.
 */
export async function backupFile(startDir: string, backupDir: string, name: string, backupName = name) {
  const target = `${backupDir}${backupName}`;
  await Deno.mkdir(dirname(target), { recursive: true });
  try {
    (await Deno.open(target, { write: true, createNew: true })).close();
  } catch (error) {
    if (error instanceof Deno.errors.AlreadyExists) throw new Error(`refusing to overwrite backup ${target}`);
    throw error;
  }
  try {
    await Deno.copyFile(`${startDir}${name}`, target);
  } catch (error) {
    await Deno.remove(target).catch((cleanup) => console.error(`Could not remove ${target}: ${cleanup}`));
    throw error;
  }
}

export function setFinalDownloadedSongName(song: DownloadedSong): DownloadedSong {
  if (song.dashCount === 0) {
    song.finalFilename = `${song.artist} - ${song.title}${song.extension}`;
  } else if (song.dashCount === 1) {
    song.finalFilename = song.album
      ? `${song.artist} - ${song.album} - ${song.title}${song.extension}`
      : `${song.artist} - ${song.title}${song.extension}`;
  } else {
    song.finalFilename = song.album
      ? `${song.artist} - ${song.album} - ${song.title}${song.extension}`
      : `${song.artist} - ${song.title}${song.extension}`;
  }
  return song;
}

/**
 * Retags an MP3 file without re-encoding the audio stream.
 * Uses -c:a copy to preserve the original audio bitstream exactly,
 * avoiding generation loss from lossy-to-lossy transcoding.
 */
async function retagMp3(song: Song, outputFile: string, _artworkFile?: string) {
  try {
    console.log(`Retagging MP3 (no re-encode): ${song.filename}`);

    const retagCommand = new Deno.Command("ffmpeg", {
      args: [
        "-i",
        song.fullFilename,
        "-c:a",
        "copy",
        "-map_metadata",
        "0",
        "-id3v2_version",
        "3",
        "-metadata",
        `title=${song.title}`,
        "-metadata",
        `artist=${song.artist}`,
        "-metadata",
        `album=${song.album}`,
        "-metadata",
        `album_artist=${song.artist}`,
        "-y",
        outputFile,
      ],
    });

    const retagResult = await retagCommand.output();
    if (retagResult.success) {
      console.log(`Retag complete: ${outputFile}`);
      return;
    }

    // If stream copy fails (e.g. corrupted metadata), try without -map_metadata
    console.log("First retag attempt failed, trying without metadata copy...");
    const retagCommandNoMetadata = new Deno.Command("ffmpeg", {
      args: [
        "-i",
        song.fullFilename,
        "-c:a",
        "copy",
        "-id3v2_version",
        "3",
        "-metadata",
        `title=${song.title}`,
        "-metadata",
        `artist=${song.artist}`,
        "-metadata",
        `album=${song.album}`,
        "-metadata",
        `album_artist=${song.artist}`,
        "-y",
        outputFile,
      ],
    });

    const retagResultNoMetadata = await retagCommandNoMetadata.output();
    if (!retagResultNoMetadata.success) {
      throw new Error(
        `FFmpeg retag failed: ${new TextDecoder().decode(retagResultNoMetadata.stderr)}`
      );
    }

    console.log(`Retag complete (without original metadata): ${outputFile}`);
  } catch (error) {
    console.error("An error occurred:", error);
    throw error;
  }
}

export function isProcessable(folderItem: Deno.DirEntry): boolean {
  return (
    folderItem.isFile &&
    folderItem.name !== ".DS_Store" &&
    folderItem.name !== ".spotdl-cache" &&
    // macOS AppleDouble metadata, written beside every file on a non-Mac-formatted drive
    !folderItem.name.startsWith("._")
  );
}
