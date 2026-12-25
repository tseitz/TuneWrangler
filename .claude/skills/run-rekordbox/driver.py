"""Drives the real rsp command (deno task rb) against a throwaway Rekordbox library.

Usage and commands: SKILL.md beside this file, or run it with no arguments.
"""

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import NoReturn

REPO = Path(__file__).resolve().parents[3]
REAL_HOME = Path.home()
SANDBOX = Path(
    os.environ.get("TW_RB_SANDBOX") or Path(tempfile.gettempdir()) / "tunewrangler-rb-sandbox"
).resolve()
MARKER = SANDBOX / ".tunewrangler-rb-sandbox"
HOME = SANDBOX / "home"
LIBRARY = HOME / "Library/Pioneer/rekordbox"
APP_DIR = HOME / "Library/Application Support/Pioneer"
COLLECTION = SANDBOX / "Collection"
BACKUPS = SANDBOX / "Backups"
TAGGING = SANDBOX / "tagging"
SYNC_NAMES = SANDBOX / "sync_names"
VOCAB_FILE = REPO / "rekordbox/playlist-data/helpers/_lanes.json"
REAL_TAGGING = REPO / "logs/rekordbox/tagging"

# (file stem, extension, artist, album, title, tags) as Rekordbox holds them. The third drifts.
SAMPLE = [
    ("Mungk - Sentinel", "aiff", "Mungk", "", "Sentinel", ["Dub", "GROOVY", "Daytime"]),
    ("Skee Mask - Compro - Rev8617", "aiff", "Skee Mask", "Compro", "Rev8617", ["Jungle"]),
    ("Dimly - Cliche", "aiff", "Dimly", "", "Cliche (Rekordbox Edit)", []),
    ("Four Tet - Baby", "aiff", "Four Tet", "Sixteen Oceans", "Baby", ["House", "Archive"]),
]


def fail(message: str) -> NoReturn:
    print(message, file=sys.stderr)
    sys.exit(2)


def enter_sandbox() -> None:
    """Must run before pyrekordbox is imported: it looks the library up under HOME on import."""
    os.environ.update(
        HOME=str(HOME),
        # Set even when blank, or config.py fills them in from the real .env.
        TUNEWRANGLER_RB_BACKUP_PATH=str(BACKUPS),
        TUNEWRANGLER_RB_TAGGING_DIR=str(TAGGING),
        TUNEWRANGLER_DJMUSIC_PATH=str(COLLECTION),
        TUNEWRANGLER_RB_PLAYLIST_DATA_PATH=os.environ.get("TW_RB_PLAYLIST_DATA", ""),
        TUNEWRANGLER_RB_PARENT_PLAYLIST="",
        TUNEWRANGLER_RB_DRY_RUN="",
        TUNEWRANGLER_RB_VERBOSE="",
        TUNEWRANGLER_RB_LOG_LEVEL="",
        TUNEWRANGLER_RB_LOG_FILE="",
    )
    # sync-names shells out to deno, whose cache and mise shims live under the real home.
    os.environ.setdefault("DENO_DIR", str(REAL_HOME / "Library/Caches/deno"))
    os.environ.setdefault("MISE_DATA_DIR", str(REAL_HOME / ".local/share/mise"))
    os.environ.setdefault("MISE_STATE_DIR", str(REAL_HOME / ".local/state/mise"))
    os.environ.setdefault("MISE_CONFIG_DIR", str(REAL_HOME / ".config/mise"))


def patch_process_checks(rekordbox_open: bool) -> None:
    """The user's own Rekordbox has nothing to do with this library, so it must not block writes."""
    from pyrekordbox.db6 import database as pyrb
    from rekordbox_smart_playlists.core import backup_manager

    pid = 4242 if rekordbox_open else 0
    pyrb.get_rekordbox_pid = lambda *_a, **_k: pid
    backup_manager.get_rekordbox_pid = lambda *_a, **_k: pid
    backup_manager.get_rekordbox_agent_pid = lambda *_a, **_k: 0


def require_sandbox() -> None:
    if not MARKER.exists():
        fail(f"No sandbox at {SANDBOX}. Run: driver.py init")


def open_db():
    from pyrekordbox import Rekordbox6Database, config

    path = config.get_config("rekordbox7", "db_path")
    if Path(path) != LIBRARY / "master.db":
        fail(f"refusing: pyrekordbox resolved {path}, which is not the sandbox library")
    return Rekordbox6Database()


def tone(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=1", "-y", path],
        check=True,
    )


def analysis_file(path: Path, track_name: str) -> None:
    """The smallest file pyrekordbox parses: a header and the path tag a rename rewrites."""
    text = f"?/{track_name}\0".encode("utf-16-be")
    ppth = b"PPTH" + struct.pack(">III", 16, 16 + len(text), len(text)) + text
    head = b"PMAI" + struct.pack(">II", 28, 28 + len(ppth)) + bytes(16)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + ppth)


def write_library_pointers() -> None:
    """The two files pyrekordbox reads to find master.db; it asserts that they agree."""
    settings = APP_DIR / "rekordbox6/rekordbox3.settings"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        f'<PROPERTIES><VALUE name="masterDbDirectory" val="{LIBRARY}"/></PROPERTIES>\n'
    )
    options = APP_DIR / "rekordboxAgent/storage/options.json"
    options.parent.mkdir(parents=True)
    options.write_text(json.dumps({"options": [["db-path", str(LIBRARY / "master.db")]]}))


def tag_names() -> list[str]:
    """Every tag the real playlist JSON names, so its preflight passes here."""
    from rekordbox_smart_playlists.tagging.apply import ALLOWED_TAGS
    from rekordbox_smart_playlists.tagging.library import AUTOTAG_MARKER

    names = set(ALLOWED_TAGS) | {AUTOTAG_MARKER}

    def collect(node: object) -> None:
        if isinstance(node, list):
            for item in node:
                collect(item)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key in {"contains", "doesNotContain", "mainConditions", "negativeConditions"}:
                    names.update(value)
                else:
                    collect(value)

    for path in (REPO / "rekordbox/playlist-data").rglob("*.json"):
        collect(json.loads(path.read_text()))
    return sorted(names)


def build_synthetic() -> None:
    from pyrekordbox.db6 import tables
    from pyrekordbox.db6.database import BLOB, deobfuscate, sqlite3
    from rekordbox_smart_playlists.core.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    (LIBRARY / "masterPlaylists6.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<MASTER_PLAYLIST Version="3.0.0" AutomaticSync="0">'
        '<PRODUCT Name="rekordbox" Version="7.0.0" Company="Pioneer DJ"/><PLAYLISTS/></MASTER_PLAYLIST>\n'
    )
    url = f"sqlite+pysqlcipher://:{deobfuscate(BLOB)}@/{LIBRARY / 'master.db'}?"
    engine = create_engine(url, module=sqlite3)
    # The models call nearly every column NOT NULL; Rekordbox's own schema doesn't.
    for table in tables.Base.metadata.tables.values():
        for column in table.columns:
            column.nullable = not column.primary_key
    tables.Base.metadata.create_all(engine)
    with Session(engine) as session:
        # pyrekordbox can't write an empty date.
        now = datetime.now()
        session.add(
            tables.AgentRegistry(registry_id="localUpdateCount", int_1=1, date_1=now, date_2=now)
        )
        session.add(tables.DjmdMyTag(ID="1", Seq=1, Name="Sandbox", Attribute=1, ParentID="root"))
        for i, name in enumerate(tag_names(), 1):
            row = tables.DjmdMyTag(ID=str(1000 + i), Seq=i, Name=name, Attribute=0, ParentID="1")
            session.add(row)
        session.commit()
    engine.dispose()
    with open_db() as db:
        db.create_playlist_folder(Config().default_parent_playlist)
        db.commit()
    for stem, ext, artist, album, title, tags in SAMPLE:
        add_track(f"{stem}.{ext}", artist, album, title, tags)


def add_track(file: str, artist: str, album: str, title: str, tags: list[str]) -> str:
    from pyrekordbox.db6 import tables

    if "/" in file:
        fail("a track is a file name, not a path")
    path = COLLECTION / file
    tone(path)
    with open_db() as db:
        content_id = str(db.generate_unused_id(tables.DjmdContent))
        dat = f"/PIONEER/USBANLZ/{content_id}/ANLZ0000.DAT"
        now = datetime.now()
        artist_row = db.get_artist(Name=artist).first() or db.add_artist(artist) if artist else None
        album_row = db.get_album(Name=album).first() or db.add_album(album) if album else None
        db.add(
            tables.DjmdContent.create(
                ID=content_id,
                UUID=content_id,
                FolderPath=str(path),
                FileNameL=file,
                Title=title,
                ArtistID=artist_row.ID if artist_row else None,
                AlbumID=album_row.ID if album_row else None,
                BPM=14000,
                Length=1,
                TrackInfoUpdated="1",
                AnalysisDataPath=dat,
                rb_local_deleted=0,
                created_at=now - timedelta(days=1),
                updated_at=now,
            )
        )
        for name in tags:
            tag = db.get_my_tag(Name=name).first()
            if tag is None:
                fail(f"no tag named {name!r}")
            row_id = f"{content_id}-{tag.ID}"
            db.add(
                tables.DjmdSongMyTag.create(
                    ID=row_id, UUID=row_id, MyTagID=tag.ID, ContentID=content_id
                )
            )
        db.commit()
    analysis_file(LIBRARY / "share" / dat.strip("/"), file)
    return content_id


def copy_library() -> None:
    """A copy of the real master.db and tagging caches. Tracks still point at the real files."""
    from pyrekordbox.utils import get_rekordbox_agent_pid, get_rekordbox_pid

    if get_rekordbox_pid() or get_rekordbox_agent_pid():
        fail("Rekordbox is running, so a copy of master.db could be torn. Close it first.")
    source = REAL_HOME / "Library/Pioneer/rekordbox"
    for name in ("master.db", "masterPlaylists6.xml"):
        shutil.copy2(source / name, LIBRARY / name)
    for name in ("embeddings.npz", "index.json", "oof_scores.npz", "evaluation.json"):
        if (REAL_TAGGING / name).exists():
            shutil.copy2(REAL_TAGGING / name, TAGGING / name)
    for name in ("models", "manifests"):
        if (REAL_TAGGING / name).is_dir():
            shutil.copytree(REAL_TAGGING / name, TAGGING / name)


def init(from_library: bool) -> None:
    if SANDBOX.exists():
        if not MARKER.exists():
            fail(f"{SANDBOX} exists and is not a sandbox this driver made; not touching it")
        shutil.rmtree(SANDBOX)
    for folder in (LIBRARY / "share", COLLECTION, BACKUPS, TAGGING, SYNC_NAMES):
        folder.mkdir(parents=True)
    MARKER.touch()
    # In its own process: pyrekordbox finds the library on import, so master.db must come first.
    write_library_pointers()
    (LIBRARY / "master.db").touch()
    step = "_copy" if from_library else "_build"
    code = subprocess.run([sys.executable, __file__, step], check=False).returncode
    if code != 0:
        shutil.rmtree(SANDBOX)
        sys.exit(code)
    print(f"Sandbox ready: {SANDBOX}" + (" (copy of your library)" if from_library else ""))


def refuse_outside_paths(argv: list[str]) -> None:
    """`tag apply` logs beside its manifest, and the real `tag suggest` would trust that log."""
    for arg in argv:
        path = Path(arg.split("=", 1)[-1])
        if path.is_file() and SANDBOX not in path.resolve().parents:
            fail(f"{path} is outside the sandbox; copy it under {TAGGING / 'manifests'} first")


def rsp(argv: list[str], rekordbox_open: bool = False) -> int:
    if "tag" in argv:
        refuse_outside_paths(argv)
    with open_db():
        pass
    patch_process_checks(rekordbox_open)
    from rekordbox_smart_playlists.cli import sync_names
    from rekordbox_smart_playlists.cli.main import main
    from rekordbox_smart_playlists.core import config

    # Neither of these has an environment variable of its own.
    config._ENV_MAPPING["TW_RB_SYNC_NAMES_DIR"] = "sync_names_dir"
    os.environ["TW_RB_SYNC_NAMES_DIR"] = str(SYNC_NAMES)
    sync_names.RUN_LOCK = SANDBOX / "rm.lock"
    return main(argv)


def run(*argv: str, rekordbox_open: bool = False) -> tuple[int, str]:
    flag = ["--rekordbox-open"] if rekordbox_open else []
    out = subprocess.run(
        [sys.executable, __file__, "rsp", *flag, *argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    return out.returncode, out.stdout


def tracks() -> list[dict]:
    with open_db() as db:
        return [
            {
                "id": str(c.ID),
                "file": Path(c.FolderPath or "").name,
                "on_disk": Path(c.FolderPath or "/nonexistent").exists(),
                "artist": c.ArtistName or "",
                "album": c.AlbumName or "",
                "title": c.Title or "",
                "tags": sorted(c.MyTagNames or []),
            }
            for c in db.get_content()
            if not c.rb_local_deleted
        ]


def playlist_paths() -> list[str]:
    with open_db() as db:
        rows = {str(p.ID): p for p in db.get_playlist()}
        paths = []
        for row in rows.values():
            parts, at = [row.Name], str(row.ParentID)
            while at in rows:
                parts.append(rows[at].Name)
                at = str(rows[at].ParentID)
            paths.append(" / ".join(reversed(parts)))
        return sorted(paths)


def show(needle: str) -> None:
    found = [t for t in tracks() if needle.lower() in t["file"].lower()]
    for t in found[:50]:
        print(f"{t['id']}  {t['file']}{'' if t['on_disk'] else '  [FILE MISSING]'}")
        print(
            f"    {t['artist']} | {t['album']} | {t['title']}    tags: {', '.join(t['tags']) or '-'}"
        )
    if len(found) > 50:
        print(f"... and {len(found) - 50} more; pass part of a file name")
    paths = playlist_paths()
    print(f"\n{len(found)} tracks, {len(paths)} playlists and folders")
    for path in paths[:40]:
        print(f"  {path}")
    if len(paths) > 40:
        print(f"  ... and {len(paths) - 40} more; see: rsp playlist list")


def tag_manifest(content_id: str, tags: list[str]) -> Path:
    from rekordbox_smart_playlists.tagging import manifest as mf
    from rekordbox_smart_playlists.tagging.library import load_vocabulary

    now = datetime.now()
    path = TAGGING / "manifests" / f"tag-manifest-{now:%Y%m%d-%H%M%S}.json"
    entry = mf.Entry(content_id, "", "", 140.0, [], [], tags, "apply")
    vocab = mf.vocabulary_hash(load_vocabulary(VOCAB_FILE))
    mf.write_manifest(mf.Manifest(now.isoformat(), vocab, {}, "made by driver.py", [entry]), path)
    return path


def smoke() -> int:
    problems = []

    def check(label: str, ok: bool, output: str = "") -> None:
        print(f"{'ok  ' if ok else 'FAIL'} {label}")
        if not ok:
            problems.append(label)
            if output:
                print("\n".join(f"     | {line}" for line in output.splitlines()[-25:]))

    def track(file: str) -> dict:
        return next((t for t in tracks() if t["file"] == file), {})

    before = playlist_paths()
    code, out = run("--dry-run", "playlist", "create", "--all")
    check("playlist create --all --dry-run exits 0", code == 0, out)
    check("the dry run wrote nothing", playlist_paths() == before and not any(BACKUPS.iterdir()))
    code, out = run("playlist", "create", "--file", "daytime.json")
    check("playlist create exits 0", code == 0, out)
    check("the Daytime folder is in the library", any("Daytime" in p for p in playlist_paths()))
    check("it backed the library up first", any(BACKUPS.glob("*.zip")), out)
    code, out = run("playlist", "create", "--file", "daytime.json")
    check(
        "a second create refuses to guess without a terminal",
        code == 1 and "--existing" in out,
        out,
    )

    code, out = run("sync-names")
    check("sync-names finds the one drifted track", code == 0 and "drift: 1 tracks" in out, out)
    code, out = run("sync-names", "--take-db", "Dimly - Cliche", "--yes")
    renamed = "Dimly - Cliche (Rekordbox Edit).aiff"
    check("--take-db --yes exits 0 (retag included)", code == 0, out)
    check("the file and its row are renamed together", track(renamed).get("on_disk", False), out)
    code, out = run("sync-names")
    check("nothing drifts afterwards", "drift: 0 tracks" in out, out)

    target = track(renamed)
    manifest = str(tag_manifest(target["id"], ["Dub", "GROOVY"]))
    code, out = run("tag", "apply", manifest, "--yes", "--db-keep", "2", rekordbox_open=True)
    check("tag apply exits 75 while Rekordbox is open", code == 75, out)
    check("and tags nothing", track(renamed)["tags"] == [])
    code, out = run("tag", "apply", manifest, "--yes", "--db-keep", "2")
    check(
        "tag apply --yes adds the tags",
        track(renamed)["tags"] == ["Autotagged", "Dub", "GROOVY"],
        out,
    )
    log = re.search(r"apply log \(for tag undo\): (.+)", out)
    code, out = run("tag", "undo", log.group(1), "--yes") if log else (1, "no apply log printed")
    check("tag undo takes them off again", code == 0 and track(renamed)["tags"] == [], out)

    print("\nsmoke passed" if not problems else f"\n{len(problems)} check(s) failed")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="driver.py", description=f"sandbox: {SANDBOX}  (override: TW_RB_SANDBOX)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="wipe and rebuild the sandbox")
    p.add_argument("--from-library", action="store_true", help="copy your real master.db")
    sub.add_parser(
        "rsp",
        help="run rsp (deno task rb) with these arguments; --rekordbox-open first pretends "
        "Rekordbox is running",
    )
    p = sub.add_parser("show", help="tracks with their tags, and the playlist tree")
    p.add_argument("needle", nargs="?", default="", help="only files containing this")
    p = sub.add_parser(
        "add", help="add a 1s track; artist, album and title as Rekordbox holds them"
    )
    for name in ("file", "artist", "album", "title"):
        p.add_argument(name)
    p.add_argument("tags", nargs="*")
    p = sub.add_parser("manifest", help="write a tag manifest for one track; prints its path")
    p.add_argument("content_id")
    p.add_argument("tags", nargs="+")
    sub.add_parser("smoke", help="init, then playlist create, sync-names and tag apply/undo")
    sub.add_parser("_build")
    sub.add_parser("_copy")
    # rsp's own flags go through untouched; argparse would claim them.
    if sys.argv[1:2] == ["rsp"]:
        rest = sys.argv[2:]
        rekordbox_open = rest[:1] == ["--rekordbox-open"]
        require_sandbox()
        enter_sandbox()
        return rsp(rest[1:] if rekordbox_open else rest, rekordbox_open)
    args = parser.parse_args()

    if args.command == "_copy":
        copy_library()
        return 0
    if args.command in {"init", "smoke"}:
        init(getattr(args, "from_library", False))
        if args.command == "init":
            return 0
    require_sandbox()
    enter_sandbox()
    patch_process_checks(rekordbox_open=False)
    if args.command == "_build":
        build_synthetic()
    elif args.command == "show":
        show(args.needle)
    elif args.command == "add":
        print(add_track(args.file, args.artist, args.album, args.title, args.tags))
    elif args.command == "manifest":
        print(tag_manifest(args.content_id, args.tags))
    elif args.command == "smoke":
        return smoke()
    return 0


if __name__ == "__main__":
    sys.exit(main())
