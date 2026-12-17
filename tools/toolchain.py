"""Android 工具位置。先读环境变量，再读用户主目录里不入库的本机配置。"""

from __future__ import annotations

import json
import os
from pathlib import Path


def _from_env(names: tuple[str, ...]) -> Path | None:
    for name in names:
        raw = os.environ.get(name)
        if not raw:
            continue
        path = Path(raw)
        if path.is_dir():
            return path
    return None


def _from_local_config(key: str) -> Path | None:
    file = Path.home() / ".memory-symbiosis" / "toolchain.json"
    if not file.is_file():
        return None
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    raw = data.get(key) if isinstance(data, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    path = Path(raw)
    return path if path.is_dir() else None


def sdk_root() -> Path | None:
    return _from_env(("ANDROID_SDK_ROOT", "ANDROID_HOME")) or _from_local_config("sdk")


def studio_root() -> Path | None:
    return _from_env(("ANDROID_STUDIO_ROOT", "ANDROID_STUDIO")) or _from_local_config("studio")


def executable(directory: Path, name: str) -> Path | None:
    suffixes = (".bat", ".exe", "") if os.name == "nt" else ("",)
    for suffix in suffixes:
        candidate = directory / f"{name}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def build_tools() -> Path | None:
    root = sdk_root()
    if root is None:
        return None
    preferred = root / "build-tools" / "35.0.0"
    if preferred.is_dir():
        return preferred
    base = root / "build-tools"
    if not base.is_dir():
        return None
    found = sorted(path for path in base.iterdir() if path.is_dir())
    return found[-1] if found else None


def android_jar() -> Path | None:
    root = sdk_root()
    if root is None:
        return None
    preferred = root / "platforms" / "android-35" / "android.jar"
    if preferred.is_file():
        return preferred
    platforms = root / "platforms"
    if not platforms.is_dir():
        return None
    found = sorted(platforms.glob("android-*/android.jar"))
    return found[-1] if found else None


def adb_path() -> Path | None:
    root = sdk_root()
    if root is None:
        return None
    return executable(root / "platform-tools", "adb")


def jbr() -> Path | None:
    studio = studio_root()
    if studio is None:
        return None
    path = studio / "jbr"
    return path if path.is_dir() else None


def keytool_path() -> Path | None:
    home = jbr()
    if home is None:
        return None
    return executable(home / "bin", "keytool")


def java_path() -> Path | None:
    home = jbr()
    if home is None:
        return None
    return executable(home / "bin", "java")


def kotlinc_home() -> Path | None:
    studio = studio_root()
    if studio is None:
        return None
    path = studio / "plugins" / "Kotlin" / "kotlinc"
    return path if path.is_dir() else None
