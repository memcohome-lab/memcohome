"""发行密钥放在用户主目录，不放进仓库。

曾经进入过 AI 会话的正式密钥不能再自动使用，也不能由打包脚本重新生成。
新的正式密钥只由密钥保管人在自己的电脑上离线生成。本模块不打印口令，也不读取已停用的密钥文件。
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


# 已暴露正式证书的公钥指纹。用来拒绝旧密钥，不是私钥。
EXPOSED_CERT_SHA256 = "f4055a1e91435023a877f867757108a964cf48ad17b6d004567e1feb96333246"


def official_keystore() -> Path:
    return Path.home() / ".memory-symbiosis" / "official" / "release.keystore"


def retired_keystore() -> Path:
    return Path.home() / ".memory-symbiosis" / "release.keystore"


def default_keystore() -> Path:
    return official_keystore()


def default_password_file() -> Path:
    return default_keystore().with_suffix(".pass")


def _normal(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _same(left: Path, right: Path) -> bool:
    return _normal(left) == _normal(right)


def _inside(path: Path, root: Path) -> bool:
    child = _normal(path)
    parent = _normal(root)
    if child == parent:
        return True
    prefix = parent if parent.endswith(os.sep) else parent + os.sep
    return child.startswith(prefix)


def block_release_destination(destination: Path, repo: Path, confirm_formal: bool) -> str:
    """决定向导能不能在这个目录生成密钥。只比较路径，不读取密钥文件。"""
    if _inside(destination, repo):
        return "KEY_INSIDE_REPO"
    official_dir = official_keystore().parent
    home_dir = retired_keystore().parent
    if _same(destination, official_dir):
        return "" if confirm_formal else "NEED_FORMAL_CONFIRM"
    if _same(destination, home_dir) or _same(destination, retired_keystore()) or _inside(destination, home_dir):
        return "REFUSING_RETIRED_KEY"
    return ""


def ensure_keystore(keystore: Path, password_file: Path, keytool: Path) -> Path:
    if _same(keystore, retired_keystore()) or _same(password_file, retired_keystore().with_suffix(".pass")):
        raise RuntimeError("REFUSING_RETIRED_KEY")
    if _same(keystore, official_keystore()) or _same(password_file, official_keystore().with_suffix(".pass")):
        raise RuntimeError("REFUSING_EXPOSED_RELEASE_KEY")
    keystore.parent.mkdir(parents=True, exist_ok=True)
    if keystore.exists() and not password_file.exists():
        raise RuntimeError("SIGNING_PASSWORD_MISSING")
    if keystore.exists():
        return keystore
    from secrets import token_urlsafe
    password = token_urlsafe(24)
    password_file.write_text(password + "\n", encoding="utf-8")
    try:
        subprocess.run(
            [str(keytool), "-genkeypair", "-keystore", str(keystore),
             "-storepass", password, "-keypass", password, "-alias", "release",
             "-dname", "CN=Memory Symbiosis Open Source", "-keyalg", "RSA",
             "-keysize", "2048", "-validity", "10000"],
            check=True, capture_output=True,
        )
    except subprocess.CalledProcessError:
        if keystore.exists():
            keystore.unlink()
        if password_file.exists():
            password_file.unlink()
        raise RuntimeError("KEYTOOL_FAILED") from None
    return keystore


def certificate_sha256(keystore: Path, password_file: Path, keytool: Path) -> str:
    """读取公钥指纹。口令通过文件交给 keytool，调用方不要打印命令输出。"""
    env = os.environ.copy()
    env["JAVA_HOME"] = str(Path(keytool).parents[1])
    result = subprocess.run(
        [str(keytool), "-list", "-v", "-keystore", str(keystore),
         "-alias", "release", "-storepass:file", str(password_file)],
        capture_output=True, env=env,
    )
    if result.returncode != 0:
        raise RuntimeError("KEY_CHECK_FAILED")
    text = result.stdout.decode("utf-8", errors="replace")
    match = re.search(r"SHA256:\s*([0-9A-Fa-f:]+)", text)
    if match is None:
        raise RuntimeError("KEY_CHECK_FAILED")
    return match.group(1).replace(":", "").lower()


def guard_offline_keystore(keystore: Path, password_file: Path, keytool: Path, repo: Path) -> str:
    if _inside(keystore, repo) or _inside(password_file, repo):
        raise RuntimeError("KEY_INSIDE_REPO")
    if _same(keystore, retired_keystore()) or _same(password_file, retired_keystore().with_suffix(".pass")):
        raise RuntimeError("REFUSING_RETIRED_KEY")
    if not keystore.is_file() or not password_file.is_file():
        raise RuntimeError("OFFLINE_KEY_MISSING")
    digest = certificate_sha256(keystore, password_file, keytool)
    if digest == EXPOSED_CERT_SHA256:
        raise RuntimeError("REFUSING_EXPOSED_RELEASE_KEY")
    return digest
