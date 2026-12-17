# 由密钥保管人在自己的电脑上离线执行。
# 只有加上确认参数才会生成新的正式发行密钥。不打印口令，不上传，不把密钥写进仓库。
param(
    [string]$Destination = "",
    [string]$Keystore = "",
    [string]$PasswordFile = "",
    [string]$OutApk = "",
    [switch]$ConfirmBackup,
    [switch]$ConfirmNewKey,
    [switch]$ConfirmFormalHome,
    [switch]$Sign
)
$ErrorActionPreference = "Stop"
if (-not $ConfirmBackup) {
    Write-Error "新签名不能直接覆盖旧安装包。请先在旧版导出完整备份，确认聊天和同步进度都在备份里，再加上 -ConfirmBackup。"
}
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
if ($ConfirmNewKey) {
    if (-not $Destination) {
        Write-Error "请用 -Destination 指定仓库外的目录。"
    }
    $dest = [System.IO.Path]::GetFullPath($Destination)
    $env:MS_DEST = $dest
    $env:MS_REPO = [System.IO.Path]::GetFullPath($root)
    if ($ConfirmFormalHome) { $env:MS_FORMAL = "1" } else { $env:MS_FORMAL = "0" }
    $decision = & python -c "import os; from pathlib import Path; from tools.signing import block_release_destination; print(block_release_destination(Path(os.environ['MS_DEST']), Path(os.environ['MS_REPO']), os.environ.get('MS_FORMAL') == '1'))"
    Remove-Item Env:MS_DEST, Env:MS_REPO, Env:MS_FORMAL -ErrorAction SilentlyContinue
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    switch ("$decision".Trim()) {
        "" { }
        "KEY_INSIDE_REPO" { Write-Error "密钥不能放在仓库里。" }
        "NEED_FORMAL_CONFIRM" { Write-Error "正式保管目录需要你再加 -ConfirmFormalHome。请先把旧密钥移走。向导不会读取或覆盖已有文件。" }
        "REFUSING_RETIRED_KEY" { Write-Error "这个位置会碰到已经停用的旧密钥。请换一个仓库外的目录。" }
        default { Write-Error "这个目录不能用来生成发行密钥。" }
    }
    $keyPath = Join-Path $dest "release.keystore"
    $passPath = Join-Path $dest "release.pass"
    if ([System.IO.File]::Exists($keyPath) -or [System.IO.File]::Exists($passPath)) {
        Write-Error "目标里已经有密钥或口令文件。向导不会覆盖，也不会读取它们。"
    }
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $rng = New-Object System.Security.Cryptography.RNGCryptoServiceProvider
    $bytes = New-Object byte[] 32
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $password = ([Convert]::ToBase64String($bytes)).TrimEnd("=").Replace("+", "-").Replace("/", "_")
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($passPath, $password + "`n", $utf8)
    $password = $null
    $keytool = (& python -c "from tools.toolchain import keytool_path; p = keytool_path(); print('' if p is None else p)").Trim()
    if (-not $keytool) {
        Remove-Item -LiteralPath $passPath -Force -ErrorAction SilentlyContinue
        Write-Error "未配置 Android Studio。"
    }
    $log = Join-Path $env:TEMP ("ms-wizard-" + [guid]::NewGuid().ToString("n") + ".txt")
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $keytool -genkeypair -keystore $keyPath -storepass:file $passPath -keypass:file $passPath -alias release -dname "CN=Memory Symbiosis Open Source" -keyalg RSA -keysize 2048 -validity 10000 > $log 2>&1
    $code = $LASTEXITCODE
    $ErrorActionPreference = $saved
    Remove-Item -LiteralPath $log -Force -ErrorAction SilentlyContinue
    if ($code -ne 0) {
        Remove-Item -LiteralPath $keyPath, $passPath -Force -ErrorAction SilentlyContinue
        Write-Error "生成失败。没有留下密钥。不要把工具输出发给别人。"
    }
    if (-not $Keystore) { $Keystore = $keyPath }
    if (-not $PasswordFile) { $PasswordFile = $passPath }
    Write-Output "新的发行密钥已写在你指定的目录。口令在同目录的 release.pass，没有显示出来。"
    Write-Output "不要把这两个文件放进仓库、压缩包或聊天。"
    Write-Output "新签名不能直接覆盖旧签名的安装包。安装前请确认聊天和同步进度的完整备份还能打开。"
}
if ($Sign) {
    if (-not $Keystore -or -not $PasswordFile -or -not $OutApk) {
        Write-Error "签名需要密钥库、口令文件和 -OutApk。"
    }
    & powershell -NoProfile -File (Join-Path $root "tools\prepare_offline_release.ps1") -Keystore $Keystore -PasswordFile $PasswordFile -OutApk $OutApk -ConfirmBackup
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} elseif (-not $ConfirmNewKey) {
    Write-Error "请加上 -ConfirmNewKey 生成新密钥，或加上 -Sign 用已有密钥签名。"
}
