"""手机本机档案。表和批次规则与自建服务器相同，不监听端口。"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import zipfile
from pathlib import Path

from memory_symbiosis import PRODUCT_VERSION
from memory_symbiosis.server import apply_batch, open_archive

BACKUP_KIND = "memory-symbiosis-backup"
SCHEMA = 3
MEMBERS = ("manifest.json", "archive.sqlite", "sync-progress.json")
REQUIRED_TABLES = ("meta", "messages", "revisions", "media", "sync_log", "sync_receipts")
MESSAGE_COLUMNS = {
    "app_id", "account_id", "role_id", "role_name", "message_id", "sender", "sent_at",
    "text", "fingerprint", "image_status", "image_sha",
}


def connect(path: Path) -> sqlite3.Connection:
    connection = open_archive(path)
    connection.row_factory = sqlite3.Row
    return connection


def save_batch(path: Path, body: dict) -> dict:
    connection = connect(path)
    try:
        return apply_batch(connection, body)
    finally:
        connection.close()


def lanes(path: Path) -> list[dict]:
    connection = connect(path)
    try:
        rows = connection.execute(
            """SELECT app_id, account_id, role_id, role_name, COUNT(*) AS total
               FROM messages GROUP BY app_id, account_id, role_id ORDER BY role_name"""
        ).fetchall()
        return [
            {
                "app_id": row["app_id"],
                "account_id": row["account_id"],
                "role_id": row["role_id"],
                "role_name": row["role_name"],
                "total": row["total"],
            }
            for row in rows
        ]
    finally:
        connection.close()


def timeline(path: Path, app_id: str, account_id: str, role_id: str, limit: int = 50) -> list[dict]:
    connection = connect(path)
    try:
        rows = connection.execute(
            """SELECT * FROM messages
               WHERE app_id=? AND account_id=? AND role_id=?
               ORDER BY sent_at DESC, message_id DESC LIMIT ?""",
            (app_id, account_id, role_id, limit),
        ).fetchall()
        shown = []
        for row in reversed(rows):
            image = "none"
            if row["image_status"] == "missing":
                image = "missing"
            elif row["image_status"] == "present":
                blob = connection.execute(
                    "SELECT bytes FROM media WHERE sha=?", (row["image_sha"],)
                ).fetchone()
                image = "shown" if blob is not None and blob["bytes"] else "missing"
            revised = connection.execute(
                """SELECT 1 FROM revisions
                   WHERE app_id=? AND account_id=? AND role_id=? AND message_id=? LIMIT 1""",
                (app_id, account_id, role_id, row["message_id"]),
            ).fetchone()
            shown.append({
                "message_id": row["message_id"],
                "sender": row["sender"],
                "sent_at": row["sent_at"],
                "text": row["text"],
                "image": image,
                "revised": revised is not None,
            })
        return shown
    finally:
        connection.close()


def export_backup(archive: Path, progress: Path, dest: Path) -> None:
    if not archive.is_file():
        raise FileNotFoundError("archive")
    live = connect(archive)
    snapshot = dest.with_suffix(".sqlite-part")
    try:
        if snapshot.exists():
            snapshot.unlink()
        copied = sqlite3.connect(snapshot)
        try:
            live.backup(copied)
        finally:
            copied.close()
    finally:
        live.close()
    progress_bytes = progress.read_bytes() if progress.is_file() else b'{"version":2,"legacy":{"lanes":{},"anomalies":{}},"servers":{}}'
    manifest = {
        "kind": BACKUP_KIND,
        "schema": SCHEMA,
        "product_version": PRODUCT_VERSION,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as archive_zip:
        archive_zip.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        archive_zip.write(snapshot, "archive.sqlite")
        archive_zip.writestr("sync-progress.json", progress_bytes)
    snapshot.unlink(missing_ok=True)


def inspect_archive(path: Path) -> str:
    """只读检查备份里的档案。不建表，也不生成新的档案身份。"""
    if not path.is_file() or path.stat().st_size < 512:
        raise ValueError("BACKUP_SHAPE")
    uri = path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.row_factory = sqlite3.Row
        checked = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        if checked != ["ok"]:
            raise ValueError("BACKUP_SHAPE")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(REQUIRED_TABLES).issubset(tables):
            raise ValueError("BACKUP_SHAPE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(messages)")}
        if not MESSAGE_COLUMNS.issubset(columns):
            raise ValueError("BACKUP_SHAPE")
        version = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        identity = connection.execute("SELECT value FROM meta WHERE key='archive_id'").fetchone()
        if version is None or identity is None or str(version["value"]) != str(SCHEMA):
            raise ValueError("BACKUP_SHAPE")
        found = str(identity["value"])
        if not _hex64(found):
            raise ValueError("BACKUP_SHAPE")
        return found
    finally:
        connection.close()


def inspect_progress(raw: bytes) -> None:
    try:
        book = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("BACKUP_SHAPE") from error
    if not isinstance(book, dict):
        raise ValueError("BACKUP_SHAPE")
    if book.get("version") == 2:
        legacy = book.get("legacy")
        servers = book.get("servers")
        if not isinstance(legacy, dict) or not isinstance(servers, dict):
            raise ValueError("BACKUP_SHAPE")
        _string_maps(legacy.get("lanes"))
        _string_maps(legacy.get("anomalies"))
        for destination in servers.values():
            if not isinstance(destination, dict) or not isinstance(destination.get("origin"), str):
                raise ValueError("BACKUP_SHAPE")
            claimed = destination.get("archive_id", "")
            if not isinstance(claimed, str) or (claimed and not _hex64(claimed)):
                raise ValueError("BACKUP_SHAPE")
            _string_maps(destination.get("lanes"))
            _string_maps(destination.get("anomalies"))
            receipts = destination.get("receipts", [])
            if not isinstance(receipts, list):
                raise ValueError("BACKUP_SHAPE")
            for item in receipts:
                if not isinstance(item, dict) or not _hex64(str(item.get("id", ""))):
                    raise ValueError("BACKUP_SHAPE")
                if not isinstance(item.get("lane"), str):
                    raise ValueError("BACKUP_SHAPE")
                pairs = item.get("items")
                if not isinstance(pairs, dict) or any(
                    not isinstance(key, str) or not isinstance(value, str) for key, value in pairs.items()
                ):
                    raise ValueError("BACKUP_SHAPE")
        return
    lanes = book.get("lanes")
    if isinstance(book.get("product_version"), str) and isinstance(lanes, dict):
        for value in lanes.values():
            fingerprints = value.get("fingerprints") if isinstance(value, dict) else None
            if not isinstance(fingerprints, dict) or any(
                not isinstance(key, str) or not isinstance(item, str) for key, item in fingerprints.items()
            ):
                raise ValueError("BACKUP_SHAPE")
        return
    if isinstance(lanes, dict) and "version" not in book:
        _string_maps(lanes)
        _string_maps(book.get("anomalies") or {})
        return
    raise ValueError("BACKUP_SHAPE")


def replace_file(src: Path, dest: Path) -> None:
    os.replace(src, dest)


def restore_backup(package: Path, archive: Path, progress: Path) -> str:
    with zipfile.ZipFile(package) as archive_zip:
        names = archive_zip.namelist()
        if set(names) != set(MEMBERS) or any(name.startswith("/") or ".." in Path(name).parts for name in names):
            raise ValueError("BACKUP_SHAPE")
        try:
            manifest = json.loads(archive_zip.read("manifest.json").decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ValueError("BACKUP_SHAPE") from error
        if not isinstance(manifest, dict) or manifest.get("kind") != BACKUP_KIND or manifest.get("schema") != SCHEMA:
            raise ValueError("BACKUP_SHAPE")
        database_bytes = archive_zip.read("archive.sqlite")
        progress_bytes = archive_zip.read("sync-progress.json")
    if len(database_bytes) > 512 * 1024 * 1024 or len(progress_bytes) > 32 * 1024 * 1024:
        raise ValueError("BACKUP_TOO_LARGE")
    folder = archive.parent
    folder.mkdir(parents=True, exist_ok=True)
    temporary = archive.with_suffix(".sqlite.incoming")
    progress_tmp = progress.with_suffix(".json.incoming")
    temporary.write_bytes(database_bytes)
    try:
        found = inspect_archive(temporary)
        inspect_progress(progress_bytes)
        progress_tmp.write_bytes(progress_bytes)
        _commit_pair(archive, progress, temporary, progress_tmp)
    except Exception:
        temporary.unlink(missing_ok=True)
        progress_tmp.unlink(missing_ok=True)
        raise
    return found


def _commit_pair(archive: Path, progress: Path, temp_db: Path, temp_progress: Path) -> None:
    """两份都就位之后才换上。中途失败时把原文件放回去。"""
    archive_keep = Path(str(archive) + ".keeping")
    progress_keep = Path(str(progress) + ".keeping")
    had_archive = archive.exists()
    had_progress = progress.exists()
    sidecar_keeps: list[tuple[Path, Path]] = []
    if had_archive:
        shutil.copy2(archive, archive_keep)
    if had_progress:
        shutil.copy2(progress, progress_keep)
    for suffix in ("-wal", "-shm", "-journal"):
        live = Path(str(archive) + suffix)
        if live.exists():
            kept = Path(str(live) + ".keeping")
            shutil.copy2(live, kept)
            sidecar_keeps.append((live, kept))
    swapped_archive = False
    swapped_progress = False
    try:
        replace_file(temp_db, archive)
        swapped_archive = True
        for live, _kept in sidecar_keeps:
            live.unlink()
        replace_file(temp_progress, progress)
        swapped_progress = True
    except Exception:
        if swapped_archive:
            if had_archive:
                replace_file(archive_keep, archive)
            elif archive.exists():
                archive.unlink()
            for live, kept in sidecar_keeps:
                shutil.copy2(kept, live)
        if swapped_progress:
            if had_progress:
                replace_file(progress_keep, progress)
            elif progress.exists():
                progress.unlink()
        raise
    finally:
        archive_keep.unlink(missing_ok=True)
        progress_keep.unlink(missing_ok=True)
        for _live, kept in sidecar_keeps:
            kept.unlink(missing_ok=True)
        temp_db.unlink(missing_ok=True)
        temp_progress.unlink(missing_ok=True)


def _hex64(value: str) -> bool:
    return len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _string_maps(value: object) -> None:
    if not isinstance(value, dict):
        raise ValueError("BACKUP_SHAPE")
    for item in value.values():
        if not isinstance(item, dict) or any(
            not isinstance(key, str) or not isinstance(inner, str) for key, inner in item.items()
        ):
            raise ValueError("BACKUP_SHAPE")
