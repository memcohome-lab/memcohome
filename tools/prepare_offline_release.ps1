# 由密钥保管人在自己的电脑上离线执行。
# 这个脚本不生成私钥，不打印口令，不上传文件。
param(
    [Parameter(Mandatory = $true)][string]$Keystore,
    [Parameter(Mandatory = $true)][string]$PasswordFile,
    [Parameter(Mandatory = $true)][string]$OutApk,
    [switch]$ConfirmBackup
)
$ErrorActionPreference = "Stop"

function Test-InsideDir([string]$child, [string]$parent) {
    $left = [System.IO.Path]::GetFullPath($child)
    $right = [System.IO.Path]::GetFullPath($parent)
    if ($left.Equals($right, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    if (-not $right.EndsWith("\")) { $right = $right + "\" }
    return $left.StartsWith($right, [System.StringComparison]::OrdinalIgnoreCase)
}

if (-not $ConfirmBackup) {
    Write-Error "新签名不能直接覆盖旧安装包。请先在旧版导出完整备份，确认聊天和同步进度都在备份里，再加上 -ConfirmBackup。"
}
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not (Test-Path -LiteralPath $Keystore) -or -not (Test-Path -LiteralPath $PasswordFile)) {
    Write-Error "离线签名需要你自己准备好的密钥库和口令文件。这个脚本不会生成私钥。"
}
$key = (Resolve-Path -LiteralPath $Keystore).Path
$pass = (Resolve-Path -LiteralPath $PasswordFile).Path
$out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutApk)
if ((Test-InsideDir $key $root) -or (Test-InsideDir $pass $root)) {
    Write-Error "密钥库和口令文件不能放在仓库里。"
}
$retiredKey = Join-Path $env:USERPROFILE ".memory-symbiosis\release.keystore"
$retiredPass = Join-Path $env:USERPROFILE ".memory-symbiosis\release.pass"
if ($key.Equals([System.IO.Path]::GetFullPath($retiredKey), [System.StringComparison]::OrdinalIgnoreCase) -or
    $pass.Equals([System.IO.Path]::GetFullPath($retiredPass), [System.StringComparison]::OrdinalIgnoreCase)) {
    Write-Error "已停用的旧密钥不能再用来签名。"
}
if (Test-InsideDir $out (Join-Path $root "dist")) {
    Write-Error "不能把新签名的包装进 dist，也不能覆盖现有正式包。请另选 -OutApk。"
}
Write-Output "开始离线签名。输出不会覆盖现有正式包。请不要把命令输出发给别人。"
& python (Join-Path $root "tools\build_apk.py") --sign-offline --keystore $key --pass-file $pass --out $out
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
