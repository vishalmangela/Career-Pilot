#!/usr/bin/env python3
"""CareerPilot AI restore tool: rebuilds a database and document store from an archive written by backup.py.

    restore.py ARCHIVE [--database NAME] [--create-database] [--replace] [--data-dir /data] [--no-data] [--verify-only]

What it does, in this order:

1. reads the whole archive once and checks every member against the manifest (an encrypted archive is also
   authenticated chunk by chunk) - nothing is touched if the archive is damaged or the passphrase is wrong;
2. makes sure the target is clean: the database must not exist (``--create-database``) or must be empty, and the
   data directory must not hold a document store - or ``--replace`` must be given, which drops and recreates
   the database and clears the document store first;
3. restores the dump with ``pg_restore`` in a single transaction (schema, data, sequences, extensions);
4. extracts the document store and hands the files to the application user;
5. compares the restored database with the manifest (row count and content checksum per table) and every
   restored file with its SHA-256, and prints a JSON report. Exit status 0 only when everything matches.

The same ``CP_MASTER_KEY`` the backup was taken under must be configured for the application afterwards;
it is not in the archive. Connection settings and the passphrase are read from the environment exactly as in
backup.py.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backup import (  # noqa: E402
    CHUNK,
    BackupError,
    apply_database_url,
    check_archive,
    expected_members,
    is_encrypted,
    load_manifest,
    open_archive,
    passphrase,
    psql,
    say,
    sha256_file,
    summary,
    table_stats,
    tool,
)

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
STORE_DIRS = ("storage", "secrets")
APP_UID = int(os.environ.get("CP_APP_UID", "10001"))
APP_GID = int(os.environ.get("CP_APP_GID", "10001"))


def ident(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise BackupError("the database name may contain only letters, digits and underscores")
    return '"' + name + '"'


def database_state(name: str) -> str:
    """'missing', 'empty' or 'in_use' for the target database."""
    ident(name)
    exists = psql(f"SELECT 1 FROM pg_database WHERE datname = '{name}';", database="postgres").strip()  # noqa: S608 - name is validated
    if not exists:
        return "missing"
    tables = psql("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                  "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') AND c.relkind IN ('r', 'p');", database=name).strip()
    return "in_use" if int(tables or 0) > 0 else "empty"


def prepare_database(name: str, *, create: bool, replace: bool) -> str:
    state = database_state(name)
    if state == "in_use":
        if not replace:
            raise BackupError(f"database {name} already holds tables; restore into a clean database or pass --replace")
        say("restore.database.drop", database=name)
        psql(f"DROP DATABASE {ident(name)} WITH (FORCE);", database="postgres")
        state = "missing"
    if state == "missing":
        if not (create or replace):
            raise BackupError(f"database {name} does not exist; pass --create-database")
        psql(f"CREATE DATABASE {ident(name)};", database="postgres")
    return state


def store_in_use(data_dir: Path) -> bool:
    return any((data_dir / d).is_dir() and any((data_dir / d).iterdir()) for d in STORE_DIRS)


def safe_target(data_dir: Path, member_name: str) -> Path:
    """Resolve ``data/<relative path>`` inside the data directory. Anything that could leave it is refused."""
    rel = PurePosixPath(member_name)
    if rel.is_absolute() or rel.parts[:1] != ("data",) or len(rel.parts) < 2 or any(p in ("", ".", "..") for p in rel.parts):
        raise BackupError(f"unsafe path in the archive: {member_name!r}")
    target = (data_dir / Path(*rel.parts[1:])).resolve()
    if data_dir.resolve() not in target.parents:
        raise BackupError(f"unsafe path in the archive: {member_name!r}")
    return target


def give_to_app(path: Path) -> None:
    """Running as root in the ops container: hand a restored path to the application's user."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        with contextlib.suppress(OSError):
            os.chown(path, APP_UID, APP_GID)


def restore(archive: Path, *, database: str, create: bool, replace: bool, data_dir: Path | None, verify: bool) -> dict[str, Any]:
    env = {**os.environ, "PGDATABASE": database}
    manifest: dict[str, Any] | None = None
    expected: dict[str, tuple[int, str]] = {}
    restored_files = 0
    with open_archive(archive) as tar:
        for member in tar:
            if manifest is None:
                manifest = load_manifest(tar, member)
                expected = expected_members(manifest)
                continue
            if not member.isfile() or member.name not in expected:
                raise BackupError(f"unexpected member in the archive: {member.name!r}")
            source = tar.extractfile(member)
            if source is None:
                raise BackupError(f"cannot read {member.name} from the archive")
            if member.name == "db.dump":
                say("restore.database.start", database=database, bytes=member.size)
                # messages go to a file, not a pipe: a pipe nobody reads while the dump is being fed would stall both sides
                with tempfile.TemporaryFile() as messages:
                    proc = subprocess.Popen([tool("pg_restore"), "--no-owner", "--no-privileges", "--exit-on-error",  # noqa: S603
                                             "--single-transaction", "--dbname", database],
                                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=messages, env=env)
                    try:
                        assert proc.stdin is not None
                        shutil.copyfileobj(source, proc.stdin, CHUNK)
                        proc.stdin.close()
                    except (BrokenPipeError, OSError):
                        pass  # pg_restore stopped early; its exit status and messages say why
                    code = proc.wait()
                    messages.seek(0)
                    err = messages.read().decode("utf-8", "replace")
                if code != 0:
                    raise BackupError("pg_restore failed: " + err.strip()[-800:])
                continue
            if data_dir is None:
                continue
            target = safe_target(data_dir, member.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".restoring")
            with tmp.open("wb") as out:
                shutil.copyfileobj(source, out, CHUNK)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
            restored_files += 1
    if manifest is None:
        raise BackupError("the archive is empty")

    report: dict[str, Any] = {"archive": archive.name, "database": database, "restored_files": restored_files, **summary(manifest)}
    if data_dir is not None:
        # the directory itself too: on a fresh volume first mounted by this (root) container it would otherwise
        # stay root-owned and the application could not create new entries in it
        give_to_app(data_dir)
        for root, dirs, files in os.walk(data_dir):
            for name in (*dirs, *files):
                give_to_app(Path(root) / name)
    if not verify:
        report["verified"] = False
        return report

    want = manifest["database"]["tables"]
    have = table_stats(database, checksums=bool(manifest["database"].get("content_checksums")))
    mismatched = sorted(t for t in set(want) | set(have) if want.get(t) != have.get(t))
    bad_files = []
    if data_dir is not None:
        for e in manifest["data"]["entries"]:
            p = safe_target(data_dir, "data/" + e["path"])
            if not p.is_file() or p.stat().st_size != e["size"] or sha256_file(p) != e["sha256"]:
                bad_files.append(e["path"])
    report.update({
        "verified": True, "tables_compared": len(want), "rows_expected": sum(t["rows"] for t in want.values()),
        "rows_restored": sum(t["rows"] for t in have.values()), "tables_mismatched": mismatched,
        "content_checksums_compared": bool(manifest["database"].get("content_checksums")),
        "files_compared": len(manifest["data"]["entries"]) if data_dir is not None else 0, "files_mismatched": bad_files,
        "ok": not mismatched and not bad_files,
    })
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="restore.py", description="Restore a CareerPilot AI backup archive")
    ap.add_argument("archive")
    ap.add_argument("--database", default=None, help="target database (default: PGDATABASE)")
    ap.add_argument("--database-url", default=None, help="postgresql://... (default: libpq environment or CP_DATABASE_URL)")
    ap.add_argument("--create-database", action="store_true", help="create the target database when it does not exist")
    ap.add_argument("--replace", action="store_true",
                    help="DROP the target database and clear the document store first. Everything in them is lost.")
    ap.add_argument("--data-dir", default=os.environ.get("CP_DATA_DIR", "/data"))
    ap.add_argument("--no-data", action="store_true", help="restore the database only")
    ap.add_argument("--no-verify", action="store_true", help="skip the comparison with the manifest")
    ap.add_argument("--verify-only", action="store_true", help="check the archive and change nothing")
    args = ap.parse_args(argv)
    archive = Path(args.archive)
    try:
        if not archive.is_file():
            raise BackupError(f"{archive} does not exist")
        if is_encrypted(archive):
            passphrase()
        manifest = check_archive(archive)  # pass 1: nothing is changed unless the archive is intact
        say("restore.archive.ok", **summary(manifest))
        if args.verify_only:
            print(json.dumps({"ok": True, "changed": False, **summary(manifest)}))
            return 0
        apply_database_url(args.database_url)
        database = args.database or os.environ.get("PGDATABASE") or ""
        if not database:
            raise BackupError("no target database: pass --database or set PGDATABASE")
        data_dir = None if args.no_data or not manifest["data"]["included"] else Path(args.data_dir).resolve()
        if data_dir is not None:
            data_dir.mkdir(parents=True, exist_ok=True)
            if store_in_use(data_dir) and not args.replace:
                raise BackupError(f"{data_dir} already holds a document store; restore into an empty directory or pass --replace")
        before = prepare_database(database, create=args.create_database, replace=args.replace)
        if data_dir is not None and args.replace:
            for d in STORE_DIRS:
                shutil.rmtree(data_dir / d, ignore_errors=True)
        report = restore(archive, database=database, create=args.create_database, replace=args.replace, data_dir=data_dir,
                         verify=not args.no_verify)
        report["database_before"] = before
        report["reminder"] = "configure the application with the CP_MASTER_KEY this backup was taken under"
        say("restore.done", **{k: v for k, v in report.items() if k not in ("tables_mismatched", "files_mismatched")})
        print(json.dumps(report))
        return 0 if report.get("ok", True) else 3
    except BackupError as e:
        say("restore.failed", error=str(e))
        print(f"restore failed: {e}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired:
        print("restore failed: a database command did not finish in time", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
