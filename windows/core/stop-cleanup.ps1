param([switch]$KeepExe)

$ErrorActionPreference = "Stop"

$coreDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$windowsRoot = Split-Path -Parent $coreDir
$projectRoot = Split-Path -Parent $windowsRoot
$runtimeDir = Join-Path $windowsRoot "runtime"
$sharedRoot = Join-Path $projectRoot "shared"
$bridgePy = Join-Path $sharedRoot "bridge.py"
$bridgeExe = Join-Path $runtimeDir "bridge.exe"
$mediamtxExe = Join-Path $runtimeDir "mediamtx.exe"
$ffmpegExe = Join-Path $runtimeDir "ffmpeg.exe"

function Get-BridgeProcesses {
    $result = @()
    $bridgePyPattern = ($bridgePy -replace '/', '\')
    Get-CimInstance Win32_Process | ForEach-Object {
        $p = $_
        $hit = $false

        if ($p.ExecutablePath) {
            try {
                $full = [System.IO.Path]::GetFullPath($p.ExecutablePath)
                if ($full -eq $mediamtxExe -or $full -eq $ffmpegExe -or $full -eq $bridgeExe) {
                    $hit = $true
                }
            } catch { }
        }

        if ($p.CommandLine -and $p.CommandLine -like "*bridge.py*") {
            $cmd = ($p.CommandLine -replace '/', '\')
            if ($cmd -like "*$bridgePyPattern*") {
                $hit = $true
            }
        }

        if ($hit -and [int]$p.ProcessId -ne [int]$PID) {
            $result += $p
        }
    }
    return $result
}

function Wait-FileFree([string]$path) {
    for ($i = 0; $i -lt 20; $i++) {
        try {
            $fs = [System.IO.File]::Open(
                $path,
                [System.IO.FileMode]::Open,
                [System.IO.FileAccess]::ReadWrite,
                [System.IO.FileShare]::None
            )
            $fs.Dispose()
            return $true
        } catch {
            Start-Sleep -Milliseconds 250
        }
    }
    return $false
}

$targets = @(Get-BridgeProcesses)
if ($targets.Count -eq 0) {
    Write-Host "No bridge-related process found." -ForegroundColor Yellow
} else {
    foreach ($t in $targets) {
        Write-Host ("Stopping PID {0}: {1}" -f $t.ProcessId, $t.Name) -ForegroundColor Cyan
        try {
            $proc = Get-Process -Id $t.ProcessId -ErrorAction Stop
            $proc.CloseMainWindow() | Out-Null
        } catch { }
    }

    Start-Sleep -Seconds 1

    foreach ($t in $targets) {
        $still = Get-Process -Id $t.ProcessId -ErrorAction SilentlyContinue
        if ($still) {
            try {
                Stop-Process -Id $t.ProcessId -Force -ErrorAction Stop
                Write-Host ("Force stopped PID {0}" -f $t.ProcessId) -ForegroundColor Yellow
            } catch {
                Write-Host ("Could not stop PID {0}: {1}" -f $t.ProcessId, $_.Exception.Message) -ForegroundColor Red
            }
        }
    }
}

if ($KeepExe) {
    Write-Host "KeepExe specified: extracted exe files are kept." -ForegroundColor Cyan
    exit 0
}

foreach ($exe in @($ffmpegExe, $mediamtxExe)) {
    if (-not (Test-Path -LiteralPath $exe)) {
        continue
    }

    if (-not (Wait-FileFree $exe)) {
        Write-Host ("Still locked, skip delete: {0}" -f $exe) -ForegroundColor Red
        continue
    }

    try {
        Remove-Item -LiteralPath $exe -Force -ErrorAction Stop
        Write-Host ("Deleted: {0}" -f $exe) -ForegroundColor Green
    } catch {
        Write-Host ("Delete failed: {0} ({1})" -f $exe, $_.Exception.Message) -ForegroundColor Red
    }
}

Write-Host "windows-bin.zip is kept. Next run will extract the tools again if needed." -ForegroundColor Green
