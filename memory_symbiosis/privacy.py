"""把存档目录、口令和数据库收成只有当前用户能读写。

Linux 上 umask 022 会把新建文件留成 0644。这里新建时直接用 0600，
并在打开已有档案后收紧权限，不改文件内容。Windows 上 chmod 只动只读位，
所以改用 DACL：停掉继承，只留给当前用户读写。
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path

FILE_MODE = 0o600
DIR_MODE = 0o700

# 所有者读写、删除、进入目录。不含修改他人权限的 WRITE_DAC。
_OWNER_RW = (
    0x00010000  # DELETE
    | 0x00020000  # READ_CONTROL
    | 0x00100000  # SYNCHRONIZE
    | 0x0001
    | 0x0002
    | 0x0004
    | 0x0008
    | 0x0010
    | 0x0020
    | 0x0040
    | 0x0080
    | 0x0100
)

_OBJECT_INHERIT = 0x1
_CONTAINER_INHERIT = 0x2
_seen: dict[str, tuple[int, int]] = {}
_seen_lock = threading.Lock()


def mode_after_umask(requested: int, umask: int) -> int:
    """新建文件的实际权限。0600 在 umask 022 下仍是 0600；0666 会变成 0644。"""
    return requested & ~umask


def ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, mode=DIR_MODE, exist_ok=True)
    restrict_owner(path, directory=True)


def write_private_text(path: Path, text: str) -> None:
    write_private_bytes(path, text.encode("utf-8"))


def write_private_bytes(path: Path, payload: bytes) -> None:
    ensure_private_dir(path.parent)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, FILE_MODE)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    restrict_owner(path, directory=False)


def protect_private_data(data_dir: Path, db_name: str = "archive.sqlite") -> None:
    """收紧目录、口令、数据库、sidecar 和迁移备份。文件不存在就跳过，不改内容。"""
    ensure_private_dir(data_dir)
    database = data_dir / db_name
    for path in (
        data_dir / "token.txt",
        database,
        Path(str(database) + "-wal"),
        Path(str(database) + "-shm"),
        Path(str(database) + "-journal"),
        database.with_suffix(".sqlite.before-migrate"),
    ):
        if path.is_symlink() or not path.exists():
            continue
        restrict_owner(path, directory=False)


def tighten_sqlite_sidecars(database: Path) -> None:
    parent = database.parent
    if parent.exists() and not parent.is_symlink():
        restrict_owner(parent, directory=True)
    for suffix in ("-wal", "-shm", "-journal"):
        path = Path(str(database) + suffix)
        if path.is_symlink() or not path.exists():
            continue
        restrict_owner(path, directory=False)
    if database.exists() and not database.is_symlink():
        restrict_owner(database, directory=False)


def restrict_owner(path: Path, *, directory: bool) -> None:
    if path.is_symlink():
        return
    st = path.stat()
    key = str(path.absolute())
    sig = (st.st_dev, st.st_ino)
    with _seen_lock:
        if _seen.get(key) == sig:
            return
    if os.name == "nt":
        _win_dacl(path, directory=directory)
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    else:
        os.chmod(path, DIR_MODE if directory else FILE_MODE)
    with _seen_lock:
        _seen[key] = sig


def _win_dacl(path: Path, *, directory: bool) -> None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi32.GetLengthSid.restype = wintypes.DWORD
    advapi32.CopySid.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    advapi32.CopySid.restype = wintypes.BOOL
    advapi32.InitializeAcl.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD]
    advapi32.InitializeAcl.restype = wintypes.BOOL
    advapi32.AddAccessAllowedAceEx.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    ]
    advapi32.AddAccessAllowedAceEx.restype = wintypes.BOOL
    advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ]
    advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class TokenUser(ctypes.Structure):
        _fields_ = [("User", SidAndAttributes)]

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise OSError(ctypes.get_last_error(), "OpenProcessToken")
    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(token, 1, buf, needed, ctypes.byref(needed)):
            raise OSError(ctypes.get_last_error(), "GetTokenInformation")
        user = ctypes.cast(buf, ctypes.POINTER(TokenUser)).contents
        length = advapi32.GetLengthSid(user.User.Sid)
        sid = ctypes.create_string_buffer(length)
        if not advapi32.CopySid(length, sid, user.User.Sid):
            raise OSError(ctypes.get_last_error(), "CopySid")
    finally:
        kernel32.CloseHandle(token)

    acl = ctypes.create_string_buffer(256)
    if not advapi32.InitializeAcl(acl, 256, 2):
        raise OSError(ctypes.get_last_error(), "InitializeAcl")
    flags = (_OBJECT_INHERIT | _CONTAINER_INHERIT) if directory else 0
    if not advapi32.AddAccessAllowedAceEx(acl, 2, flags, _OWNER_RW, sid):
        raise OSError(ctypes.get_last_error(), "AddAccessAllowedAceEx")
    status = advapi32.SetNamedSecurityInfoW(
        str(path), 1, 0x4 | 0x80000000, None, None, acl, None,
    )
    if status != 0:
        raise OSError(status, "SetNamedSecurityInfoW", str(path))
