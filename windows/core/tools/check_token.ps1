$ErrorActionPreference = "Stop"
$toolsDir = Split-Path -Parent $PSScriptRoot
$windowsRoot = Split-Path -Parent $toolsDir
$projectRoot = Split-Path -Parent $windowsRoot
$runtimeDir = Join-Path $windowsRoot "runtime"
$credPath = Join-Path $runtimeDir "cred.dat"
$tokenPath = Join-Path $runtimeDir "token_cache.json"
$diagPath = Join-Path (Join-Path $projectRoot "shared\tools") "diag_token.py"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  本地 token 缓存（只读，不联网）" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
if (Test-Path $tokenPath) {
    try {
        $tk = Get-Content $tokenPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $vt = [string]$tk.video_token
        $saved = [double]$tk.saved_at
        $savedText = "(无)"
        if ($saved -gt 0) {
            $savedText = [DateTimeOffset]::FromUnixTimeSeconds([long]$saved).ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss")
        }
        Write-Host ("  保存时间  : {0}" -f $savedText)
        Write-Host ("  账号      : {0}" -f $tk.phone)
        Write-Host ("  video_tok : len={0}" -f $vt.Length)
        $tkCams = @()
        if ($null -ne $tk.cameras) {
            $tkCams = @($tk.cameras)
            Write-Host ("  摄像头数  : {0} 台（v2 多摄像头缓存）" -f $tkCams.Count)
        } elseif ($tk.jwtoken -or $tk.mac_id) {
            $tkCams = @($tk)
            Write-Host "  摄像头数  : 1 台（旧版单摄像头缓存）"
        } else {
            Write-Host "  摄像头数  : 0 台"
        }
        $okCount = 0
        for ($i = 0; $i -lt $tkCams.Count; $i++) {
            $c = $tkCams[$i]
            $jwt = [string]$c.jwtoken
            $ok = ($jwt.Length -gt 0) -and [bool]$c.base_url
            if ($ok) { $okCount++ }
            $state = "无效"
            if ($ok) { $state = "有效" }
            Write-Host ("  [{0}] {1}  {2}" -f $i, $c.mac_name, $c.mac_id)
            Write-Host ("      区域      : {0}" -f $c.base_url)
            Write-Host ("      jwtoken   : len={0} -> {1}" -f $jwt.Length, $state)
        }
        if ($okCount -gt 0) {
            Write-Host ("  结论      : 缓存完整（{0}/{1} 台 jwtoken 非空，可直接启动）" -f $okCount, $tkCams.Count) -ForegroundColor Green
        } else {
            Write-Host "  结论      : 缓存无效/不完整，需要重新登录" -ForegroundColor Yellow
        }
    } catch {
        Write-Host "  读取 token_cache.json 失败: $_" -ForegroundColor Yellow
    }
} else {
    Write-Host "  未找到 token_cache.json：首次运行请在状态页登录（或先双击 设置账号.bat）" -ForegroundColor Yellow
}

Write-Host ""
if (-not (Test-Path $credPath)) {
    Write-Host "未找到 cred.dat（网页登录方式不会生成它），跳过云端诊断。" -ForegroundColor Yellow
    Write-Host "如需检查云端是否下发 jwtoken：先双击 设置账号.bat 保存账号，再运行本脚本。"
    exit 0
}
$lines = Get-Content $credPath
if ($lines.Count -lt 2) {
    Write-Host "cred.dat 内容不完整，请重新双击 设置账号.bat" -ForegroundColor Yellow
    exit 1
}
$phone = [System.Net.NetworkCredential]::new("", (ConvertTo-SecureString $lines[0])).Password
$pass  = [System.Net.NetworkCredential]::new("", (ConvertTo-SecureString $lines[1])).Password

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  云端 jwtoken 诊断（会登录一次，可能顶掉手机 App）" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

$diagExe = Join-Path $runtimeDir "diag_token.exe"
if (Test-Path $diagExe) {
    & $diagExe $phone $pass
} else {
    $venvPython = Join-Path $runtimeDir ".venv\Scripts\python.exe"
    if (Test-Path $venvPython) {
        & $venvPython $diagPath $phone $pass
    } else {
        & python $diagPath $phone $pass
    }
}
