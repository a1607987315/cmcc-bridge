$ErrorActionPreference = "Stop"
$coreDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$windowsRoot = Split-Path -Parent $coreDir
$runtimeDir = Join-Path $windowsRoot "runtime"
if (-not (Test-Path $runtimeDir)) { New-Item -ItemType Directory -Path $runtimeDir | Out-Null }
$credPath = Join-Path $runtimeDir "cred.dat"

Write-Host "=== 保存和家亲账号到本地 ===" -ForegroundColor Cyan
$Phone = Read-Host "和家亲手机号"
$securePass = Read-Host "和家亲密码" -AsSecureString
$Password = [System.Net.NetworkCredential]::new("", $securePass).Password

$encPhone = ConvertFrom-SecureString (ConvertTo-SecureString $Phone -AsPlainText -Force)
$encPass = ConvertFrom-SecureString (ConvertTo-SecureString $Password -AsPlainText -Force)

@($encPhone, $encPass) | Set-Content -Path $credPath -Encoding UTF8

Write-Host "账号已加密保存到 cred.dat" -ForegroundColor Green
Write-Host "该凭据仅在本机、当前 Windows 账户下可用。" -ForegroundColor Green
Write-Host "以后双击 run.bat 将自动登录，无需再输入。" -ForegroundColor Green
