"""一致性冷快照。

不结束来源进程，不写入来源目录。快照前后文件身份必须一致。
主库与 WAL、SHM、JOURNAL 一起复制，任一步失败则整次作废。
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path


SIDECARS = ("", "-wal", "-shm", "-journal")


class SnapshotError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class CapturedDatabase:
    directory: Path
    db_name: str
    digest: str

    @property
    def db_path(self) -> Path:
        return self.directory / self.db_name


def _identity(path: Path) -> str:
    if not path.exists():
        return "missing"
    if path.is_symlink() or not path.is_file():
        raise SnapshotError("SOURCE_FILE_INVALID")
    stat = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return f"{stat.st_size}:{digest}"


def _identities(db: Path) -> list[str]:
    return [_identity(Path(str(db) + suffix)) for suffix in SIDECARS]


def assemble_cold_frame(stream, directory: Path, max_bytes: int = 512 * 1024 * 1024) -> str:
    """把冷快照字节流按块写到临时目录，不把整库读进一个字节数组。"""
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    try:
        header = _read_line(stream, 240)
        if not header.startswith("OSS_COLD_V1 "):
            raise SnapshotError("SNAPSHOT_HEADER")
        parts = header.removeprefix("OSS_COLD_V1 ").split(" ")
        if len(parts) < 6 or not parts[5].isdigit():
            raise SnapshotError("SNAPSHOT_HEADER")
        lengths = []
        for item in parts[:4]:
            if not item.isdigit():
                raise SnapshotError("SNAPSHOT_HEADER")
            lengths.append(int(item))
        total = sum(lengths)
        if lengths[0] < 512 or total > max_bytes:
            raise SnapshotError("SOURCE_SIZE_OUT_OF_RANGE")
        name = "snapshot.sqlite"
        for suffix, length in zip(SIDECARS, lengths):
            target = directory / f"{name}{suffix}"
            if length:
                _copy_exact(stream, target, length)
                written.append(target)
        trailer = _read_trailer(stream)
        if b"OSS_COLD_CONFIRMED" not in trailer:
            raise SnapshotError("SNAPSHOT_TRAILER")
        return parts[5]
    except Exception:
        for path in written:
            if path.exists():
                path.unlink()
        raise


def _read_trailer(stream, limit: int = 256) -> bytes:
    """结束标记可能被拆进多次短读。读到标记、读尽或到达上限再判断。"""
    marker = b"OSS_COLD_CONFIRMED"
    raw = bytearray()
    while marker not in raw and len(raw) < limit:
        piece = stream.read(min(80, limit - len(raw)))
        if not piece:
            break
        raw.extend(piece)
    return bytes(raw)


def _read_line(stream, limit: int) -> str:
    raw = bytearray()
    while len(raw) <= limit:
        piece = stream.read(1)
        if not piece:
            break
        if piece == b"\n":
            return raw.decode("ascii", errors="strict")
        raw.extend(piece)
    raise SnapshotError("SNAPSHOT_HEADER")


def _copy_exact(stream, target: Path, length: int) -> None:
    remaining = length
    with target.open("wb") as handle:
        while remaining:
            chunk = stream.read(min(256 * 1024, remaining))
            if not chunk:
                raise SnapshotError("SNAPSHOT_SHORT")
            handle.write(chunk)
            remaining -= len(chunk)


def _cleanup_snapshot(directory: Path) -> None:
    if not directory.exists():
        return
    for suffix in SIDECARS:
        path = directory / f"snapshot.sqlite{suffix}"
        if path.exists() and path.is_file():
            path.unlink()


def capture_child_streams(process, directory: Path, max_bytes: int, timeout: float) -> str:
    """超时覆盖读取和进程退出。读管道被堵住时，先结束子进程，读操作才会返回。"""
    finished = threading.Event()
    timed_out = threading.Event()
    started = time.monotonic()

    def drain() -> None:
        try:
            process.stderr.read()
        except Exception:
            return

    def watchdog() -> None:
        if not finished.wait(timeout):
            timed_out.set()
            try:
                process.kill()
            except Exception:
                return

    threading.Thread(target=drain, daemon=True).start()
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        account = assemble_cold_frame(process.stdout, directory, max_bytes)
    except Exception as exc:
        finished.set()
        try:
            process.kill()
        except Exception:
            pass
        try:
            process.wait(timeout=5)
        except Exception:
            pass
        _cleanup_snapshot(directory)
        if timed_out.is_set():
            raise SnapshotError("CAPTURE_TIMEOUT") from exc
        raise
    remaining = timeout - (time.monotonic() - started)
    try:
        process.wait(timeout=max(0.2, remaining))
    except subprocess.TimeoutExpired as exc:
        timed_out.set()
        try:
            process.kill()
        except Exception:
            pass
        try:
            process.wait(timeout=5)
        except Exception:
            pass
        finished.set()
        _cleanup_snapshot(directory)
        raise SnapshotError("CAPTURE_TIMEOUT") from exc
    finished.set()
    if timed_out.is_set():
        _cleanup_snapshot(directory)
        raise SnapshotError("CAPTURE_TIMEOUT")
    return account


def capture_sqlite(
    db: Path,
    destination: Path,
    *,
    process_running: bool,
    mutate_before_confirm: bool = False,
) -> CapturedDatabase:
    """Copy a closed SQLite database into destination without touching the source."""
    if process_running:
        raise SnapshotError("SOURCE_STILL_OPEN")
    db = db.resolve()
    if not db.is_file() or db.is_symlink():
        raise SnapshotError("SOURCE_FILE_INVALID")
    before = _identities(db)
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.resolve() == parent for parent in db.parents) or destination.resolve() == db.parent:
        raise SnapshotError("REFUSING_TO_WRITE_SOURCE_TREE")
    name = db.name
    for suffix in SIDECARS:
        source = Path(str(db) + suffix)
        target = destination / f"{name}{suffix}"
        if source.exists():
            if source.is_symlink() or not source.is_file():
                raise SnapshotError("SOURCE_FILE_INVALID")
            shutil.copyfile(source, target)
    if mutate_before_confirm:
        with db.open("ab") as handle:
            handle.write(b" ")
    after = _identities(db)
    if before != after:
        for suffix in SIDECARS:
            target = destination / f"{name}{suffix}"
            if target.exists():
                target.unlink()
        raise SnapshotError("SOURCE_CHANGED")
    digest = hashlib.sha256("|".join(before).encode("utf-8")).hexdigest()
    return CapturedDatabase(destination, name, digest)
