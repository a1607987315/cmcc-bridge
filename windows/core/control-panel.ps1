param()

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$ErrorActionPreference = "Stop"
$script:coreDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script:appDir = Split-Path -Parent $script:coreDir
$script:runtimeDir = Join-Path $script:appDir "runtime"
$script:stopScript = Join-Path $script:coreDir "stop-cleanup.ps1"
$script:startScript = Join-Path $script:coreDir "start.ps1"
$script:logPath = Join-Path $script:runtimeDir "bridge-console.log"
# 面板启动时跳过历史日志：从当前文件末尾开始读，只显示本次会话新产生的内容，
# 避免把上次运行的旧日志（如"解压完成"）误显示成刚刚发生的。
$script:logOffset = 0
if (Test-Path $script:logPath) { $script:logOffset = (Get-Item $script:logPath).Length }
$script:serviceProc = $null

# 配色
$C_Bg    = [System.Drawing.Color]::FromArgb(245, 246, 248)
$C_Card  = [System.Drawing.Color]::FromArgb(255, 255, 255)
$C_Blue  = [System.Drawing.Color]::FromArgb(37, 99, 235)
$C_Green = [System.Drawing.Color]::FromArgb(22, 163, 74)
$C_Red   = [System.Drawing.Color]::FromArgb(220, 38, 38)
$C_Amber = [System.Drawing.Color]::FromArgb(217, 119, 6)
$C_Gray  = [System.Drawing.Color]::FromArgb(107, 114, 128)
$C_Text  = [System.Drawing.Color]::FromArgb(31, 41, 55)

$script:form = New-Object System.Windows.Forms.Form
$script:form.Text = "CMCC Bridge 控制面板"
$script:form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
$script:form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
$script:form.MaximizeBox = $false
$script:form.ClientSize = New-Object System.Drawing.Size(520, 442)
$script:form.BackColor = $C_Bg
$script:form.Font = New-Object System.Drawing.Font("Microsoft YaHei UI", 9)

function New-Label([int]$x, [int]$y, [int]$w, [int]$h, [string]$text, $font, $color) {
    $l = New-Object System.Windows.Forms.Label
    $l.Location = New-Object System.Drawing.Point($x, $y)
    $l.Size = New-Object System.Drawing.Size($w, $h)
    $l.Text = $text
    $l.Font = $font
    $l.ForeColor = $color
    return $l
}

function New-Button([string]$text, [int]$x, [int]$y, [int]$w, [int]$h, $color) {
    $b = New-Object System.Windows.Forms.Button
    $b.Text = $text
    $b.Location = New-Object System.Drawing.Point($x, $y)
    $b.Size = New-Object System.Drawing.Size($w, $h)
    $b.Font = New-Object System.Drawing.Font("Microsoft YaHei UI", 9)
    $b.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $b.FlatAppearance.BorderSize = 0
    $b.BackColor = $color
    $b.ForeColor = [System.Drawing.Color]::White
    $b.Cursor = [System.Windows.Forms.Cursors]::Hand
    return $b
}

$topBar = New-Object System.Windows.Forms.Panel
$topBar.Location = New-Object System.Drawing.Point(0, 0)
$topBar.Size = New-Object System.Drawing.Size(520, 4)
$topBar.BackColor = $C_Blue

$title = New-Label 16 12 300 28 "CMCC Bridge 控制面板" (New-Object System.Drawing.Font("Microsoft YaHei UI", 14, [System.Drawing.FontStyle]::Bold)) $C_Blue
$subtitle = New-Label 16 40 300 18 "移动摄像头 · RTSP / ONVIF 桥接" (New-Object System.Drawing.Font("Microsoft YaHei UI", 9)) $C_Gray

$card = New-Object System.Windows.Forms.Panel
$card.Location = New-Object System.Drawing.Point(12, 64)
$card.Size = New-Object System.Drawing.Size(496, 72)
$card.BackColor = $C_Card

$script:lblService = New-Label 16 8 472 20 "" (New-Object System.Drawing.Font("Microsoft YaHei UI", 9, [System.Drawing.FontStyle]::Bold)) $C_Text
$script:lblExe     = New-Label 16 32 472 18 "" (New-Object System.Drawing.Font("Microsoft YaHei UI", 9)) $C_Gray
$script:lblZip     = New-Label 16 52 472 18 "" (New-Object System.Drawing.Font("Microsoft YaHei UI", 9)) $C_Gray
[void]$card.Controls.Add($script:lblService)
[void]$card.Controls.Add($script:lblExe)
[void]$card.Controls.Add($script:lblZip)

$btnStart      = New-Button "启动服务"         12  148 150 38 $C_Blue
$btnStopKeep   = New-Button "停止（保留 exe）" 170 148 170 38 $C_Amber
$btnStopDelete = New-Button "停止并删除 exe"   348 148 160 38 $C_Red
$btnOpen       = New-Button "打开状态页"       12  194 240 38 $C_Blue
$btnRefresh    = New-Button "刷新状态"         260 194 120 38 $C_Gray
$btnExit       = New-Button "退出"             388 194 120 38 $C_Gray

$logTitle = New-Label 14 244 120 18 "运行日志" (New-Object System.Drawing.Font("Microsoft YaHei UI", 9, [System.Drawing.FontStyle]::Bold)) $C_Gray

$script:txtLog = New-Object System.Windows.Forms.TextBox
$script:txtLog.Location = New-Object System.Drawing.Point(12, 264)
$script:txtLog.Size = New-Object System.Drawing.Size(496, 166)
$script:txtLog.Multiline = $true
$script:txtLog.ReadOnly = $true
$script:txtLog.ScrollBars = [System.Windows.Forms.ScrollBars]::Vertical
$script:txtLog.BackColor = [System.Drawing.Color]::FromArgb(30, 30, 30)
$script:txtLog.ForeColor = [System.Drawing.Color]::FromArgb(220, 220, 220)
$script:txtLog.Font = New-Object System.Drawing.Font("Consolas", 9)
$script:txtLog.BorderStyle = [System.Windows.Forms.BorderStyle]::None

foreach ($c in @($topBar, $title, $subtitle, $card,
                 $btnStart, $btnStopKeep, $btnStopDelete,
                 $btnOpen, $btnRefresh, $btnExit, $logTitle, $script:txtLog)) {
    [void]$script:form.Controls.Add($c)
}

function Add-Log([string]$text) {
    if (-not $text) { return }
    $clean = ($text -replace "`r", "" -replace "`n", "`r`n")
    $script:txtLog.AppendText("[" + (Get-Date -Format "HH:mm:ss") + "] " + $clean + "`r`n")
    $script:txtLog.SelectionStart = $script:txtLog.TextLength
    $script:txtLog.ScrollToCaret()
}

function State-Text([bool]$value) {
    if ($value) { return "● 运行中" }
    return "○ 未运行"
}

function File-Text([string]$path) {
    if (Test-Path $path) { return "存在" }
    return "未解压"
}

function Test-PathInAppDir([string]$path) {
    if (-not $path) { return $false }
    $root = $script:runtimeDir.TrimEnd('\') + '\'
    return $path.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)
}

function Refresh-Status {
    $bridgeRunning = $false
    $mtxRunning = $false
    $ffmpegRunning = $false

    try {
        $procs = Get-CimInstance Win32_Process
        foreach ($p in $procs) {
            $name = ""; $cmd = ""; $exePath = ""
            if ($p.Name) { $name = $p.Name }
            if ($p.CommandLine) { $cmd = $p.CommandLine }
            if ($p.ExecutablePath) { $exePath = $p.ExecutablePath }

            if ($name -eq "mediamtx.exe" -and (Test-PathInAppDir $exePath)) { $mtxRunning = $true }
            if ($name -eq "ffmpeg.exe" -and (Test-PathInAppDir $exePath)) { $ffmpegRunning = $true }
            if (($name -eq "python.exe" -or $name -eq "pythonw.exe") -and $cmd -like "*bridge.py*") { $bridgeRunning = $true }
            if ($name -eq "bridge.exe" -and (Test-PathInAppDir $exePath)) { $bridgeRunning = $true }
        }
    } catch {
        Add-Log ("[状态读取失败] " + $_.Exception.Message)
    }

    $script:lblService.Text = "服务状态：桥接 " + (State-Text $bridgeRunning) +
                              "   MediaMTX " + (State-Text $mtxRunning) +
                              "   ffmpeg " + (State-Text $ffmpegRunning)
    if ($bridgeRunning) { $script:lblService.ForeColor = $C_Green } else { $script:lblService.ForeColor = $C_Gray }

    $script:lblExe.Text = "解压文件：ffmpeg.exe=" + (File-Text (Join-Path $script:runtimeDir "ffmpeg.exe")) +
                          "  mediamtx.exe=" + (File-Text (Join-Path $script:runtimeDir "mediamtx.exe"))
    $zip = Join-Path $script:runtimeDir "windows-bin.zip"
    $zipOk = Test-Path $zip
    $zipText = "缺失"
    if ($zipOk) { $zipText = "正常" }
    $script:lblZip.Text = "工具包：windows-bin.zip=" + $zipText
    if ($zipOk) { $script:lblZip.ForeColor = $C_Green } else { $script:lblZip.ForeColor = $C_Red }
}

# 日志用文件轮询：PowerShell 的 Write-Host 在输出重定向时不进 stdout 管道，
# 直接捕获进程输出收不到日志。改成 start.ps1 把日志写文件，这里定时读取显示。
$logTimer = New-Object System.Windows.Forms.Timer
$logTimer.Interval = 400
$logTimer.Add_Tick({
    if (-not (Test-Path $script:logPath)) { return }
    try {
        $fs = [System.IO.File]::Open($script:logPath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        try {
            if ($fs.Length -gt $script:logOffset) {
                $fs.Position = $script:logOffset
                $sr = New-Object System.IO.StreamReader($fs, (New-Object System.Text.UTF8Encoding($false)))
                $rest = $sr.ReadToEnd()
                $script:logOffset = $fs.Length
                foreach ($line in ($rest -split "`r?`n")) {
                    if ($line.Trim()) { Add-Log $line }
                }
            }
        } finally { $fs.Close() }
    } catch { }
})
$logTimer.Start()

function Run-Stop([string]$extraArgs, [string]$title) {
    if (-not (Test-Path $script:stopScript)) {
        Add-Log "[错误] 找不到 stop-cleanup.ps1"
        return
    }

    Add-Log $title
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "powershell.exe"
    $argLine = '-NoProfile -ExecutionPolicy Bypass -File "' + $script:stopScript + '"'
    if ($extraArgs) { $argLine += " " + $extraArgs }
    $psi.Arguments = $argLine
    $psi.WorkingDirectory = $script:appDir
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true

    try {
        $p = [System.Diagnostics.Process]::Start($psi)
        $out = $p.StandardOutput.ReadToEnd()
        $err = $p.StandardError.ReadToEnd()
        $p.WaitForExit()
        Add-Log $out
        if ($err) { Add-Log ("[错误输出] " + $err) }
        Add-Log ("完成，退出码：" + $p.ExitCode)
    } catch {
        Add-Log ("[执行失败] " + $_.Exception.Message)
    }
    $script:serviceProc = $null
    Refresh-Status
}

$btnStart.Add_Click({
    if ($script:serviceProc -and -not $script:serviceProc.HasExited) {
        Add-Log "服务已在运行，无需重复启动。"
        Refresh-Status
        return
    }
    if (-not (Test-Path $script:startScript)) {
        Add-Log "[错误] 找不到 core\start.ps1"
        return
    }
    Add-Log "正在启动服务（日志显示在本窗口，不再弹出黑色控制台）..."
    try {
        # 日志读位置归零
        [System.IO.File]::WriteAllText($script:logPath, "", (New-Object System.Text.UTF8Encoding($false)))
        $script:logOffset = 0

        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = "powershell.exe"
        $escScript = $script:startScript.Replace("'", "''")
        $escLog = $script:logPath.Replace("'", "''")
        # 关键：用 -Command 把 start.ps1 所有输出流（含 Write-Host 的 Information 流）
        # 合并写入日志文件，面板再定时读取显示。
        $psi.Arguments = "-NoProfile -ExecutionPolicy Bypass -Command `"& '$escScript' *>&1 | Out-File -FilePath '$escLog' -Encoding utf8 -Append`""
        $psi.WorkingDirectory = $script:appDir
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8"
        $psi.EnvironmentVariables["PYTHONUTF8"] = "1"
        $psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1"

        $p = New-Object System.Diagnostics.Process
        $p.StartInfo = $psi
        $script:serviceProc = $p
        $p.Start()
        Start-Sleep -Milliseconds 1200
        Refresh-Status
    } catch {
        Add-Log ("[启动失败] " + $_.Exception.Message)
    }
})

$btnStopKeep.Add_Click({
    Run-Stop "-KeepExe" "正在停止服务（保留 exe）..."
})

$btnStopDelete.Add_Click({
    $r = [System.Windows.Forms.MessageBox]::Show(
        "将停止桥接 / MediaMTX / ffmpeg，并删除解压出的 exe。`r`n" +
        "windows-bin.zip 会保留，下次启动会自动重新解压。`r`n`r`n继续吗？",
        "停止并删除",
        [System.Windows.Forms.MessageBoxButtons]::YesNo,
        [System.Windows.Forms.MessageBoxIcon]::Question)
    if ($r -eq [System.Windows.Forms.DialogResult]::Yes) {
        Run-Stop "" "正在停止服务并删除 exe..."
    }
})

$btnOpen.Add_Click({
    try {
        [void][System.Diagnostics.Process]::Start("http://localhost:9080/")
        Add-Log "已打开状态页：http://localhost:9080/"
    } catch {
        Add-Log ("[打开失败] " + $_.Exception.Message)
    }
})

$btnRefresh.Add_Click({
    Refresh-Status
    Add-Log "状态已刷新。"
})

$btnExit.Add_Click({
    $logTimer.Stop()
    $script:form.Close()
})

Refresh-Status
Add-Log "控制面板已就绪。"
Add-Log "日志现在显示在本窗口（不再弹黑色控制台）。"

[void][System.Windows.Forms.Application]::Run($script:form)
