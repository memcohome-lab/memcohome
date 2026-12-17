"""用本机 Android Studio 自带的 JDK、kotlinc 和 build-tools 打包开源版 APK。"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.signing import ensure_keystore, guard_offline_keystore
from tools.toolchain import android_jar, build_tools, executable, jbr, kotlinc_home

ROOT = Path(__file__).resolve().parents[1]


def run(stage: Path, *args: str) -> None:
    home = jbr()
    if home is None:
        raise SystemExit("未配置 Android Studio。可设置 ANDROID_STUDIO_ROOT。")
    env = os.environ.copy()
    env["JAVA_HOME"] = str(home)
    env["PATH"] = str(home / "bin") + os.pathsep + env["PATH"]
    result = subprocess.run(args, cwd=stage, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        text = (result.stdout or "") + (result.stderr or "")
        raise SystemExit(text[-4000:])


def offline_path(flag: str) -> Path:
    if flag not in sys.argv:
        raise SystemExit(f"离线签名缺少 {flag}")
    index = sys.argv.index(flag)
    if index + 1 >= len(sys.argv):
        raise SystemExit(f"离线签名缺少 {flag} 的路径")
    return Path(sys.argv[index + 1])


def offline_message(code: str) -> str:
    return {
        "KEY_INSIDE_REPO": "密钥库和口令文件不能放在仓库里。",
        "REFUSING_RETIRED_KEY": "已停用的旧密钥不能再用来签名。",
        "REFUSING_EXPOSED_RELEASE_KEY": "这把证书是已经暴露过的正式发行密钥，不能再使用。",
        "OFFLINE_KEY_MISSING": "离线签名需要你自己准备好的密钥库和口令文件。这个脚本不会生成私钥。",
        "KEY_CHECK_FAILED": "没能核对证书。没有签名。",
    }.get(code, "离线签名已停下。没有签名。")


def prepare_offline(keytool: Path) -> tuple[Path, Path, Path]:
    keystore = offline_path("--keystore")
    password_file = offline_path("--pass-file")
    out = offline_path("--out")
    dist = ROOT / "dist"
    if _lands_in_dist(out, dist):
        raise SystemExit("不能把新签名的包装进 dist，也不能覆盖现有正式包。请另选输出路径。")
    try:
        guard_offline_keystore(keystore, password_file, keytool, ROOT)
    except RuntimeError as exc:
        raise SystemExit(offline_message(str(exc))) from None
    return keystore, password_file, out


def _lands_in_dist(out: Path, dist: Path) -> bool:
    try:
        return out.resolve().is_relative_to(dist.resolve())
    except OSError:
        return False


def main() -> None:
    review = "--review-sign" in sys.argv
    integrated = "--r11-review" in sys.argv
    candidate = "--r12-candidate" in sys.argv
    qa_home = "--qa-home" in sys.argv
    r17_qa = "--r17-qa" in sys.argv
    offline = "--sign-offline" in sys.argv
    unsigned = "--unsigned-candidate" in sys.argv
    selected = [flag for flag, enabled in (
        ("--review-sign", review),
        ("--r11-review", integrated),
        ("--r12-candidate", candidate),
        ("--qa-home", qa_home),
        ("--r17-qa", r17_qa),
        ("--sign-offline", offline),
        ("--unsigned-candidate", unsigned),
    ) if enabled]
    if len(selected) > 1:
        raise SystemExit("审查打包一次只能选一种包名")
    if (candidate or offline or qa_home or unsigned) and "--fictional-tools" in sys.argv:
        raise SystemExit("发行构建关闭虚构入口")
    if not selected:
        raise SystemExit(
            "默认打包已关闭。不会使用或生成曾经暴露过的正式发行密钥。"
            "审查包请用 --review-sign、--r11-review、--r12-candidate、--qa-home 或 --r17-qa。"
            "待签名候选请用 --unsigned-candidate。它不签名。"
            "正式发行请密钥保管人在自己的电脑上运行 tools\\release_wizard.ps1，"
            "并先导出、确认聊天和同步进度的完整备份。"
        )
    tools = build_tools()
    android = android_jar()
    kotlin = kotlinc_home()
    home = jbr()
    if tools is None or android is None or kotlin is None or home is None:
        raise SystemExit("未配置 Android SDK 或 Android Studio。可设置 ANDROID_SDK_ROOT 和 ANDROID_STUDIO_ROOT。")
    kotlinc = executable(kotlin / "bin", "kotlinc")
    aapt2 = executable(tools, "aapt2")
    d8 = executable(tools, "d8")
    zipalign = executable(tools, "zipalign")
    apksigner = executable(tools, "apksigner")
    keytool = executable(home / "bin", "keytool")
    if not all((kotlinc, aapt2, d8, zipalign, apksigner, keytool)):
        raise SystemExit("Android 工具链不完整。")
    if offline:
        keystore, password_file, out = prepare_offline(keytool)
    stage = ROOT / "build" / "apk"
    if stage.exists():
        shutil.rmtree(stage)
    src = stage / "src"
    src.mkdir(parents=True)
    for path in (ROOT / "android" / "src").rglob("*.kt"):
        target = src / path.name
        target.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    fictional = "--fictional-tools" in sys.argv or review or integrated or r17_qa
    if fictional:
        for extra in (ROOT / "android" / "test-only").rglob("*.kt"):
            (src / extra.name).write_text(extra.read_text(encoding="utf-8"), encoding="utf-8")
        flags = src / "ReleaseFlags.kt"
        text = flags.read_text(encoding="utf-8")
        needle = "const val fictionalTools = false"
        if needle not in text:
            raise SystemExit("测试包找不到虚构开关")
        flags.write_text(text.replace(needle, "const val fictionalTools = true", 1), encoding="utf-8")
    else:
        staged = "\n".join(path.read_text(encoding="utf-8") for path in src.glob("*.kt"))
        if "保存虚构测试" in staged or "object FictionalSource" in staged:
            raise SystemExit("正式构建混入了虚构入口")
    manifest = (ROOT / "android" / "AndroidManifest.xml").read_text(encoding="utf-8")
    if review or integrated or qa_home or r17_qa:
        if r17_qa:
            package_name = "org.memorysymbiosis.r17qa"
        elif qa_home:
            package_name = "org.memorysymbiosis.qahome"
        elif integrated:
            package_name = "org.memorysymbiosis.r10review"
        else:
            package_name = "org.memorysymbiosis.uiexporttest"
        manifest = manifest.replace('package="org.memorysymbiosis.app"', f'package="{package_name}"', 1)
        if not qa_home and not r17_qa:
            manifest = manifest.replace('android:label="记忆共生 开源版"', 'android:label="记忆共生 开源版 内测"', 1)
        manifest = manifest.replace('android:name=".MainActivity"', 'android:name="org.memorysymbiosis.app.MainActivity"', 1)
        manifest = manifest.replace('android:name=".MemoryActivity"', 'android:name="org.memorysymbiosis.app.MemoryActivity"', 1)
    (stage / "manifest.xml").write_text(manifest, encoding="utf-8")
    run(stage, str(kotlinc), "-J-Xmx512m", "-jvm-target", "17",
        "-classpath", str(android), "-d", "app.jar", "src")
    run(stage, str(aapt2), "compile", "--dir", str(ROOT / "android" / "res"), "-o", "res.zip")
    run(stage, str(aapt2), "link", "res.zip", "--manifest", "manifest.xml",
        "-A", str(ROOT / "android" / "assets"), "-I", str(android), "-o", "base.apk")
    (stage / "dex").mkdir()
    run(stage, str(d8), "--min-api", "33", "--lib", str(android), "--output", "dex",
        "app.jar", str(kotlin / "lib/kotlin-stdlib.jar"))
    shutil.copyfile(stage / "base.apk", stage / "unsigned.apk")
    with zipfile.ZipFile(stage / "unsigned.apk", "a") as archive:
        archive.write(stage / "dex" / "classes.dex", "classes.dex")
    aligned = stage / "aligned.apk"
    run(stage, str(zipalign), "-f", "4", "unsigned.apk", str(aligned))
    if candidate:
        keystore = ROOT / "build" / "r12-candidate" / "qa.keystore"
        password_file = keystore.with_suffix(".pass")
        ensure_keystore(keystore, password_file, keytool)
        name = "memory-symbiosis-0.2.1-qa-candidate.apk"
        out = ROOT / "build" / "r12-candidate" / name
    elif integrated:
        keystore = ROOT / "build" / "r11-review" / "review.keystore"
        password_file = keystore.with_suffix(".pass")
        ensure_keystore(keystore, password_file, keytool)
        name = "memory-symbiosis-r10review.apk"
        out = ROOT / "build" / "r11-review" / name
    elif qa_home:
        keystore = ROOT / "build" / "qa-home" / "qa.keystore"
        password_file = keystore.with_suffix(".pass")
        ensure_keystore(keystore, password_file, keytool)
        name = "memory-symbiosis-0.2.1-qa-home.apk"
        out = ROOT / "build" / "qa-home" / name
    elif r17_qa:
        keystore = ROOT / "build" / "r17-qa" / "qa.keystore"
        password_file = keystore.with_suffix(".pass")
        ensure_keystore(keystore, password_file, keytool)
        name = "memory-symbiosis-0.2.1-r17qa.apk"
        out = ROOT / "build" / "r17-qa" / name
    elif review:
        keystore = ROOT / "build" / "ui-export-review" / "review.keystore"
        password_file = keystore.with_suffix(".pass")
        ensure_keystore(keystore, password_file, keytool)
        name = "memory-symbiosis-ui-export-test.apk"
        out = ROOT / "build" / "ui-export-review" / name
    elif unsigned:
        out = ROOT / "build" / "r25-public-beta" / "memory-symbiosis-0.2.1-unsigned.apk"
        if _lands_in_dist(out, ROOT / "dist"):
            raise SystemExit("待签名候选不能写进 dist。")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(aligned, out)
        print(out)
        return
    elif not offline:
        raise SystemExit("默认打包已关闭。不会使用或生成曾经暴露过的正式发行密钥。")
    out.parent.mkdir(parents=True, exist_ok=True)
    run(stage, str(apksigner), "sign", "--ks", str(keystore),
        "--ks-key-alias", "release", "--ks-pass", f"file:{password_file}",
        "--out", str(out), str(aligned))
    print(out)


if __name__ == "__main__":
    main()
