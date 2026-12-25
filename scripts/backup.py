#!/usr/bin/env python3
"""CareerPilot AI backup tool.

One archive holds everything needed to rebuild an installation except the master key:

* ``db.dump``     - PostgreSQL custom-format dump (``pg_dump -Fc``) taken from one exported snapshot;
* ``data/...``    - the document store and file-backed secret references from ``CP_DATA_DIR``
                    (documents are already encrypted at rest with keys derived from ``CP_MASTER_KEY``);
* ``manifest.json`` - what is inside: schema revision, row count and content checksum of every table as of
                    the same snapshot, size and SHA-256 of every file.

``CP_MASTER_KEY`` is deliberately NOT in the archive. Without it the restored documents and stored secrets
cannot be decrypted, so keep it in a separate, safe place.

Usage (inside the ``ops`` container, see scripts/backup.ps1 / scripts/backup.sh):

    backup.py create [--out-dir /backups] [--data-dir /data] [--encrypt] [--keep N]
    backup.py verify  ARCHIVE
    backup.py manifest ARCHIVE
    backup.py list [--out-dir /backups]

The database is addressed through the usual libpq variables (PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE)
or ``--database-url`` / ``CP_DATABASE_URL``. The archive passphrase comes from ``CP_BACKUP_PASSPHRASE`` only;
it is never accepted on the command line and never printed. Needs ``pg_dump`` and ``psql`` of the server's major
version on PATH; encryption needs the ``cryptography`` package. Standard library otherwise.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any
from urllib.parse import unquote, urlsplit

FORMAT = "careerpilot-backup/1"
MAGIC = b"CPBK1\n"
CHUNK = 1024 * 1024
SCRYPT_N_LOG2, SCRYPT_R, SCRYPT_P = 15, 8, 1
PREFIX = "careerpilot-backup-"
PASSPHRASE_ENV = "CP_BACKUP_PASSPHRASE"  # noqa: S105 - the name of an environment variable, not a secret
# never part of a backup: partial writes, and the development-only key file (a production key lives outside the data dir)
SKIP_NAMES = {"dev-master.key"}
SKIP_SUFFIXES = (".tmp", ".partial")
# session settings that make ``row::text`` render identically when the checksum is taken and when it is checked
STABLE_SESSION = ("SET TIME ZONE 'UTC'; SET DateStyle = 'ISO, YMD'; SET IntervalStyle = 'postgres'; "
                  "SET extra_float_digits = 3; SET bytea_output = 'hex'; SET standard_conforming_strings = on;")
STATS_SQL = """
SELECT format(
  'SELECT %L, count(*), coalesce(sum((''x'' || substr(md5(cp_row_::text), 1, 15))::bit(60)::bigint), 0) FROM %I.%I AS cp_row_',
  c.relname, n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition
ORDER BY c.relname
\\gexec
"""
COUNTS_SQL = """
SELECT format('SELECT %L, count(*), NULL FROM %I.%I', c.relname, n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition
ORDER BY c.relname
\\gexec
"""


class BackupError(Exception):
    pass


def say(event: str, **fields: Any) -> None:
    """One JSON line per step on stderr. Never carries credentials or record content."""
    print(json.dumps({"event": event, **fields}, default=str), file=sys.stderr, flush=True)


# ----------------------------------------------------------------------------------------- database access


def apply_database_url(url: str | None) -> None:
    """Translate a database URL into libpq environment variables, so no credential is ever put on a command line."""
    url = url or os.environ.get("CP_DATABASE_URL") or ""
    if not url:
        return
    u = urlsplit(url.replace("postgresql+asyncpg://", "postgresql://", 1))
    if u.scheme not in ("postgresql", "postgres"):
        raise BackupError("the database URL must start with postgresql://")
    for key, value in (("PGHOST", u.hostname), ("PGPORT", str(u.port) if u.port else None), ("PGUSER", unquote(u.username or "") or None),
                       ("PGPASSWORD", unquote(u.password or "") or None), ("PGDATABASE", unquote(u.path.lstrip("/")) or None)):
        if value:
            os.environ[key] = value


def tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise BackupError(f"{name} was not found on PATH; run this inside the ops image (see scripts/backup.*)")
    return path


def psql(sql: str, *, database: str | None = None, env: dict[str, str] | None = None, timeout: int = 3600) -> str:
    """Run a psql script (it may contain backslash commands) and return its unaligned, tuples-only output."""
    cmd = [tool("psql"), "-X", "-q", "-A", "-t", "-F", "|", "-v", "ON_ERROR_STOP=1"]
    if database:
        cmd += ["-d", database]
    r = subprocess.run(cmd, input=sql, capture_output=True, text=True, timeout=timeout, env={**os.environ, **(env or {})},  # noqa: S603
                       check=False)
    if r.returncode != 0:
        raise BackupError("psql failed: " + (r.stderr or r.stdout).strip()[-800:])
    return r.stdout


def parse_stats(text: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        parts = line.strip().split("|")
        if len(parts) != 3 or not parts[1].isdigit():
            continue
        out[parts[0]] = {"rows": int(parts[1])}
        if parts[2] not in ("", None):
            out[parts[0]]["checksum"] = parts[2]
    return out


def table_stats(database: str | None = None, *, checksums: bool = True) -> dict[str, dict[str, Any]]:
    """Row count and order-independent content checksum of every table in ``public``."""
    return parse_stats(psql(STABLE_SESSION + (STATS_SQL if checksums else COUNTS_SQL), database=database))


def server_facts(database: str | None = None) -> dict[str, Any]:
    out = psql("SELECT current_database(), current_setting('server_version'), "
               "coalesce((SELECT string_agg(extname || ' ' || extversion, ', ' ORDER BY extname) FROM pg_extension "
               "WHERE extname <> 'plpgsql'), '');\n"
               "SELECT (to_regclass('public.alembic_version') IS NOT NULL) AS has_alembic \\gset\n"
               "\\if :has_alembic\n"
               "SELECT 'revision=' || version_num FROM alembic_version LIMIT 1;\n"
               "\\endif\n", database=database)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    first = next((ln for ln in lines if not ln.startswith("revision=")), "")
    name, version, extensions = (first.split("|") + ["", "", ""])[:3]
    revision = next((ln.split("=", 1)[1] for ln in lines if ln.startswith("revision=")), None)
    return {"name": name, "server_version": version, "extensions": extensions, "alembic_revision": revision}


def dump_database(dest: Path, *, checksums: bool) -> dict[str, dict[str, Any]]:
    """Take the dump and the table statistics from ONE exported snapshot, so the manifest describes exactly what
    the dump contains even while the application keeps writing."""
    ok = dest.with_suffix(".ok")
    for p in (dest, ok):
        p.unlink(missing_ok=True)
    env = {"CP_DUMP_FILE": str(dest), "CP_DUMP_OK": str(ok), "CP_PG_DUMP": tool("pg_dump")}
    script = (
        "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + STABLE_SESSION + "\n"
        "SELECT pg_export_snapshot() AS snapshot \\gset\n"
        "\\setenv CP_SNAPSHOT :snapshot\n"
        + (STATS_SQL if checksums else COUNTS_SQL) +
        # \! passes the line to the shell unchanged; everything it needs arrives through the environment
        '\\! "$CP_PG_DUMP" --snapshot="$CP_SNAPSHOT" --format=custom --compress=6 --no-owner --no-privileges '
        '--file="$CP_DUMP_FILE" && : > "$CP_DUMP_OK"\n'
        "COMMIT;\n")
    stats = parse_stats(psql(script, env=env, timeout=6 * 3600))
    if not ok.exists() or not dest.exists() or dest.stat().st_size == 0:
        raise BackupError("pg_dump did not complete; see the messages above")
    ok.unlink(missing_ok=True)
    return stats


# ----------------------------------------------------------------------------------------- encryption


def passphrase() -> bytes:
    value = os.environ.get(PASSPHRASE_ENV, "")
    if len(value) < 12:
        raise BackupError(f"{PASSPHRASE_ENV} must be set to at least 12 characters to encrypt or decrypt an archive")
    return value.encode("utf-8")


def derive_key(secret: bytes, salt: bytes, n_log2: int = SCRYPT_N_LOG2, r: int = SCRYPT_R, p: int = SCRYPT_P) -> bytes:
    # the parameters are read from an archive header before anything is authenticated: bound them, so a crafted
    # file cannot ask for gigabytes of memory (2**18 with r=8 needs 256 MiB; this tool writes 2**15 = 32 MiB)
    if not (14 <= n_log2 <= 18 and r == 8 and 1 <= p <= 2):
        raise BackupError("the archive header asks for unsupported key-derivation parameters")
    return hashlib.scrypt(secret, salt=salt, n=1 << n_log2, r=r, p=p, maxmem=512 * 1024 * 1024, dklen=32)


def _aesgcm(key: bytes) -> Any:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as e:  # pragma: no cover - depends on the host
        raise BackupError("archive encryption needs the 'cryptography' package (it is present in the ops image)") from e
    return AESGCM(key)


class EncryptWriter(io.RawIOBase):
    """AES-256-GCM in 1 MiB chunks. Every chunk is authenticated together with its position and whether it is the
    last one, so a truncated or re-ordered archive fails to open instead of restoring partially."""

    def __init__(self, raw: IO[bytes]) -> None:
        super().__init__()
        self.raw, self.buf, self.counter = raw, bytearray(), 0
        salt, self.prefix = os.urandom(16), os.urandom(4)
        self.aead = _aesgcm(derive_key(passphrase(), salt))
        raw.write(MAGIC + salt + bytes([SCRYPT_N_LOG2, SCRYPT_R, SCRYPT_P]) + self.prefix)

    def writable(self) -> bool:
        return True

    def _emit(self, data: bytes, final: bool) -> None:
        nonce = self.prefix + struct.pack(">Q", self.counter)
        sealed = self.aead.encrypt(nonce, data, MAGIC + (b"\x01" if final else b"\x00"))
        self.raw.write(struct.pack(">I", len(sealed)) + sealed)
        self.counter += 1

    def write(self, b: Any) -> int:
        self.buf += b
        while len(self.buf) >= CHUNK:
            self._emit(bytes(self.buf[:CHUNK]), False)
            del self.buf[:CHUNK]
        return len(b)

    def finish(self) -> None:
        self._emit(bytes(self.buf), True)
        self.buf.clear()
        self.raw.flush()


class DecryptReader(io.RawIOBase):
    def __init__(self, raw: IO[bytes]) -> None:
        super().__init__()
        self.raw, self.buf, self.counter, self.done = raw, bytearray(), 0, False
        head = raw.read(len(MAGIC) + 16 + 3 + 4)
        if len(head) != len(MAGIC) + 23 or not head.startswith(MAGIC):
            raise BackupError("this is not an encrypted CareerPilot backup")
        salt, params, self.prefix = head[6:22], head[22:25], head[25:29]
        self.aead = _aesgcm(derive_key(passphrase(), salt, params[0], params[1], params[2]))

    def readable(self) -> bool:
        return True

    def _fill(self) -> None:
        size_raw = self.raw.read(4)
        if len(size_raw) != 4:
            raise BackupError("the archive is truncated")
        (size,) = struct.unpack(">I", size_raw)
        if size < 16 or size > CHUNK + 16:
            raise BackupError("the archive is damaged")
        sealed = self.raw.read(size)
        if len(sealed) != size:
            raise BackupError("the archive is truncated")
        nonce = self.prefix + struct.pack(">Q", self.counter)
        for final in (False, True):
            try:
                data = self.aead.decrypt(nonce, sealed, MAGIC + (b"\x01" if final else b"\x00"))
            except Exception:  # noqa: BLE001, S112 - cryptography raises InvalidTag; try the other flag, then give up
                continue
            self.buf += data
            self.counter += 1
            self.done = final
            if final and self.raw.read(1):
                raise BackupError("the archive has trailing data")
            return
        raise BackupError("the archive could not be decrypted: wrong passphrase or damaged file")

    def readinto(self, b: Any) -> int:
        while not self.buf and not self.done:
            self._fill()
        n = min(len(b), len(self.buf))
        b[:n] = self.buf[:n]
        del self.buf[:n]
        return n


def is_encrypted(path: Path) -> bool:
    with path.open("rb") as f:
        return f.read(len(MAGIC)) == MAGIC


@contextlib.contextmanager
def open_archive(path: Path) -> Any:
    """Yield a sequential tar reader over a plain or encrypted archive."""
    with path.open("rb") as raw:
        stream: Any = io.BufferedReader(DecryptReader(raw), CHUNK) if is_encrypted(path) else raw
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            yield tar


# ----------------------------------------------------------------------------------------- archive


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def data_entries(data_dir: Path | None) -> list[dict[str, Any]]:
    """Regular files under the data directory, with size and SHA-256. Links are never followed or stored."""
    if data_dir is None or not data_dir.is_dir():
        return []
    out = []
    for root, dirs, files in os.walk(data_dir, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not (Path(root) / d).is_symlink())
        for name in sorted(files):
            p = Path(root) / name
            if name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES) or p.is_symlink() or not p.is_file():
                continue
            out.append({"path": p.relative_to(data_dir).as_posix(), "size": p.stat().st_size, "sha256": sha256_file(p)})
    return out


class _Hashing:
    """File wrapper that hashes what tarfile reads from it."""

    def __init__(self, f: IO[bytes]) -> None:
        self.f, self.h = f, hashlib.sha256()

    def read(self, n: int = -1) -> bytes:
        block = self.f.read(n)
        self.h.update(block)
        return block


def _add(tar: tarfile.TarFile, name: str, path: Path, *, size: int, sha256: str) -> None:
    """Add one file and prove that what went into the archive is what the manifest says."""
    try:
        st = path.stat()
        if st.st_size != size:
            raise BackupError(f"{name} changed while the backup was running; run the backup again")
        info = tarfile.TarInfo(name)
        info.size, info.mtime, info.mode = size, int(st.st_mtime), 0o600
        with path.open("rb") as f:
            reader = _Hashing(f)
            tar.addfile(info, reader)  # type: ignore[arg-type]
    except FileNotFoundError:
        raise BackupError(f"{name} was removed while the backup was running; run the backup again") from None
    if reader.h.hexdigest() != sha256:
        raise BackupError(f"{name} changed while the backup was running; run the backup again")


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = len(data), int(time.time()), 0o600
    tar.addfile(info, io.BytesIO(data))


def hand_over(path: Path) -> None:
    """Give the finished archive to the operator's own user when the wrapper script asked for it."""
    uid, gid = os.environ.get("CP_BACKUP_UID", ""), os.environ.get("CP_BACKUP_GID", "")
    with contextlib.suppress(OSError, ValueError, AttributeError):
        os.chmod(path, 0o600)
        if uid.isdigit() and int(uid) > 0:
            os.chown(path, int(uid), int(gid) if gid.isdigit() else -1)


def create(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = None if args.no_data else Path(args.data_dir).resolve()
    if data_dir is not None and not data_dir.is_dir():
        raise BackupError(f"the data directory {data_dir} does not exist (use --no-data to back up the database only)")
    if args.encrypt:
        passphrase()  # fail before any work is done
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = args.name or f"{PREFIX}{stamp}"
    final = out_dir / (name + (".tar.enc" if args.encrypt else ".tar"))
    if final.exists():
        raise BackupError(f"{final.name} already exists")
    work = Path(tempfile.mkdtemp(prefix=f".{name}.", suffix=".partial", dir=out_dir))
    partial = work / "archive.partial"
    try:
        facts = server_facts()
        say("backup.dump.start", database=facts["name"], server_version=facts["server_version"])
        tables = dump_database(work / "db.dump", checksums=not args.no_content_checksums)
        dump = work / "db.dump"
        entries = data_entries(data_dir)
        manifest = {
            "format": FORMAT, "name": name, "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "encrypted": bool(args.encrypt),
            "database": {**facts, "dump_bytes": dump.stat().st_size, "dump_sha256": sha256_file(dump), "tables": tables,
                         "rows_total": sum(t["rows"] for t in tables.values()), "content_checksums": not args.no_content_checksums},
            "data": {"included": data_dir is not None, "files": len(entries), "bytes": sum(e["size"] for e in entries), "entries": entries},
            "not_included": ["CP_MASTER_KEY (without it the documents and stored secrets cannot be decrypted)",
                             "Redis (short-lived cache, rate limits and session working memory only)",
                             "Temporal history (schedules and the dispatcher are recreated when the worker starts)"],
        }
        with partial.open("wb") as raw:
            sink: Any = EncryptWriter(raw) if args.encrypt else raw
            with tarfile.open(fileobj=sink, mode="w|", format=tarfile.PAX_FORMAT) as tar:
                _add_bytes(tar, "manifest.json", json.dumps(manifest, indent=1, sort_keys=True).encode())
                _add(tar, "db.dump", dump, size=manifest["database"]["dump_bytes"], sha256=manifest["database"]["dump_sha256"])
                for e in entries:
                    assert data_dir is not None
                    _add(tar, "data/" + e["path"], data_dir / e["path"], size=e["size"], sha256=e["sha256"])
            if args.encrypt:
                sink.finish()
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(partial, final)
        hand_over(final)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    removed = prune(out_dir, args.keep) if args.keep else []
    report = {"archive": str(final), "bytes": final.stat().st_size, "sha256": sha256_file(final), "encrypted": bool(args.encrypt),
              "tables": len(tables), "rows_total": manifest["database"]["rows_total"], "data_files": len(entries),
              "alembic_revision": facts["alembic_revision"], "removed_old": removed}
    say("backup.done", **report)
    print(json.dumps(report))
    return 0


def archives(out_dir: Path) -> list[Path]:
    found = [p for p in out_dir.glob(PREFIX + "*") if p.is_file() and p.name.endswith((".tar", ".tar.enc"))]
    return sorted(found, key=lambda p: p.name, reverse=True)


def prune(out_dir: Path, keep: int) -> list[str]:
    removed = []
    for old in archives(out_dir)[max(keep, 1):]:
        old.unlink()
        removed.append(old.name)
    return removed


def load_manifest(tar: tarfile.TarFile, member: tarfile.TarInfo) -> dict[str, Any]:
    if member.name != "manifest.json" or not member.isfile() or member.size > 256 * 1024 * 1024:
        raise BackupError("the archive does not start with manifest.json")
    manifest = json.load(tar.extractfile(member))  # type: ignore[arg-type]
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError("unsupported archive format")
    return manifest


def expected_members(manifest: dict[str, Any]) -> dict[str, tuple[int, str]]:
    expected = {"db.dump": (int(manifest["database"]["dump_bytes"]), str(manifest["database"]["dump_sha256"]))}
    expected.update({"data/" + e["path"]: (int(e["size"]), str(e["sha256"])) for e in manifest["data"]["entries"]})
    return expected


def read_manifest(path: Path) -> dict[str, Any]:
    with open_archive(path) as tar:
        for member in tar:
            return load_manifest(tar, member)
    raise BackupError("the archive is empty")


def check_archive(path: Path) -> dict[str, Any]:
    """Read the whole archive once and compare every member with the manifest. Returns the manifest."""
    manifest: dict[str, Any] | None = None
    expected: dict[str, tuple[int, str]] = {}
    seen: set[str] = set()
    with open_archive(path) as tar:
        for member in tar:
            if manifest is None:
                manifest = load_manifest(tar, member)
                expected = expected_members(manifest)
                continue
            if not member.isfile() or member.name not in expected or member.name in seen:
                raise BackupError(f"unexpected member in the archive: {member.name!r}")
            h, size, f = hashlib.sha256(), 0, tar.extractfile(member)
            for block in iter(lambda f=f: f.read(CHUNK), b""):  # type: ignore[union-attr]
                h.update(block)
                size += len(block)
            if (size, h.hexdigest()) != expected[member.name]:
                raise BackupError(f"checksum mismatch for {member.name}")
            seen.add(member.name)
    if manifest is None:
        raise BackupError("the archive is empty")
    missing = sorted(set(expected) - seen)
    if missing:
        raise BackupError(f"{len(missing)} file(s) listed in the manifest are missing, first: {missing[0]}")
    return manifest


def summary(manifest: dict[str, Any]) -> dict[str, Any]:
    db = manifest["database"]
    return {"name": manifest["name"], "created_at": manifest["created_at"], "encrypted": manifest["encrypted"],
            "database": db["name"], "server_version": db["server_version"], "alembic_revision": db["alembic_revision"],
            "tables": len(db["tables"]), "rows_total": db["rows_total"], "data_files": manifest["data"]["files"],
            "data_bytes": manifest["data"]["bytes"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="backup.py", description="CareerPilot AI backup tool")
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser("create", help="write a new backup archive")
    c.add_argument("--out-dir", default=os.environ.get("CP_BACKUP_DIR_IN_CONTAINER", "/backups"))
    c.add_argument("--data-dir", default=os.environ.get("CP_DATA_DIR", "/data"))
    c.add_argument("--database-url", default=None, help="postgresql://... (default: libpq environment or CP_DATABASE_URL)")
    c.add_argument("--name", default=None, help="archive name without extension (default: careerpilot-backup-<UTC time>)")
    c.add_argument("--encrypt", action="store_true", default=bool(os.environ.get(PASSPHRASE_ENV)),
                   help=f"encrypt with {PASSPHRASE_ENV} (default when that variable is set)")
    c.add_argument("--no-encrypt", dest="encrypt", action="store_false")
    c.add_argument("--no-data", action="store_true", help="database only")
    c.add_argument("--no-content-checksums", action="store_true", help="row counts only (faster on very large tables)")
    c.add_argument("--keep", type=int, default=int(os.environ.get("CP_BACKUP_KEEP", "0") or 0), help="keep only the newest N archives")
    for name, text in (("verify", "check an archive against its manifest"), ("manifest", "print an archive's manifest")):
        p = sub.add_parser(name, help=text)
        p.add_argument("archive")
    ls = sub.add_parser("list", help="list archives in a directory")
    ls.add_argument("--out-dir", default=os.environ.get("CP_BACKUP_DIR_IN_CONTAINER", "/backups"))
    args = ap.parse_args(argv)
    try:
        if args.command == "create":
            apply_database_url(args.database_url)
            return create(args)
        if args.command == "verify":
            print(json.dumps({"ok": True, **summary(check_archive(Path(args.archive)))}))
            return 0
        if args.command == "manifest":
            print(json.dumps(read_manifest(Path(args.archive)), indent=1, sort_keys=True))
            return 0
        rows = [{"archive": p.name, "bytes": p.stat().st_size, "encrypted": p.name.endswith(".enc")} for p in archives(Path(args.out_dir))]
        print(json.dumps(rows, indent=1))
        return 0
    except BackupError as e:
        say("backup.failed", error=str(e))
        print(f"backup failed: {e}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired:
        print("backup failed: a database command did not finish in time", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
