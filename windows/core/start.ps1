param(
    [string]$Phone = "",
    [string]$Password = "",
    [string]$ProjectDir = "",
    [string]$MediaMtxExe = "",
    [string[]]$CamIndex = @("all"),
    [string]$HostIp = "",
    [int]$WebPort = 0,
    [int]$OnvifPort = 0,
    [int]$RtspPort = 0,
    [int]$HlsPort = 0,
    [int]$WebrtcPort = 0,
    [switch]$CleanOnExit
)

$ErrorActionPreference = "Stop"

# 状态页登录密码（admin 账号）固定方法：
# 把下一行开头的 # 去掉，把 your-password 改成你自己的密码，保存后重启桥接生效。
# 例：$env:BRIDGE_WEB_PASSWORD = "123456"
# 不改（保持注释）则首次启动自动生成随机密码，保存在 windows\runtime\web_password.txt
# $env:BRIDGE_WEB_PASSWORD = "your-password"

# 让 PowerShell 用 UTF-8 解码外部程序（Python/bridge.py）的输出。
# 否则 bridge.py 的中文 print 会以 UTF-8 字节输出、被按系统 GBK 解码成乱码（如"鍚姩妗ユ帴"）。
# 面板用 *>&1 | Out-File 捕获输出时尤其需要这一行。
try {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $OutputEncoding = [Console]::OutputEncoding
} catch { }

$coreDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$windowsRoot = Split-Path -Parent $coreDir
$projectRoot = Split-Path -Parent $windowsRoot
$runtimeDir = Join-Path $windowsRoot "runtime"
if (-not (Test-Path $runtimeDir)) { New-Item -ItemType Directory -Path $runtimeDir | Out-Null }
$sharedRoot = Join-Path $projectRoot "shared"
$bridgeExe = Join-Path $runtimeDir "bridge.exe"
# 默认跑 shared\bridge.py 源码（与 Docker 同一份修复版代码）。
# 旧版 bridge.exe 是打包的旧代码，会绕过 shared 的全部修复，只有显式设
# 环境变量 BRIDGE_USE_EXE=1 时才用它；更新后建议删掉 runtime\bridge.exe。
$useExe = ($env:BRIDGE_USE_EXE -eq "1") -and (Test-Path $bridgeExe)
if ((Test-Path $bridgeExe) -and -not $useExe) {
    Write-Host "检测到旧版 runtime\bridge.exe：已忽略，改跑 shared 源码（修复版）。确认无误后可删除该 exe。" -ForegroundColor Yellow
}

# ── 按需解压内置工具（ffmpeg.exe / mediamtx.exe）──
# 为给项目瘦身，这两个大文件放在 windows-bin.zip 里，首次运行时自动解压；
# 已解压过（文件存在）就跳过，不重复解压。解压失败不致命，脚本会按降级路径继续。
$binZip = Join-Path $runtimeDir "windows-bin.zip"
$needExtract = @()
foreach ($bin in @("ffmpeg.exe", "mediamtx.exe")) {
    if (-not (Test-Path (Join-Path $runtimeDir $bin))) { $needExtract += $bin }
}
if ($needExtract.Count -gt 0) {
    if (Test-Path $binZip) {
        Write-Host ("首次运行：解压内置工具 ({0}) ..." -f ($needExtract -join ", ")) -ForegroundColor Cyan
        # 解压到临时目录再逐个移到 runtime：避免目标文件被占用 / 同名目录冲突导致静默失败
        $tmpExtract = Join-Path $runtimeDir "_extract_tmp"
        try {
            if (Test-Path $tmpExtract) { Remove-Item $tmpExtract -Recurse -Force }
            Expand-Archive -LiteralPath $binZip -DestinationPath $tmpExtract -Force
            foreach ($bin in $needExtract) {
                $src = Join-Path $tmpExtract $bin
                $dst = Join-Path $runtimeDir $bin
                if (Test-Path $src) {
                    Copy-Item -LiteralPath $src -Destination $dst -Force
                }
            }
        } catch {
            Write-Host ("解压失败：{0}" -f $_.Exception.Message) -ForegroundColor Yellow
        } finally {
            if (Test-Path $tmpExtract) { Remove-Item $tmpExtract -Recurse -Force -ErrorAction SilentlyContinue }
        }

        # 解压后逐个确认文件大小 > 0，缺一个就明确报警
        $missingAfter = @()
        foreach ($bin in $needExtract) {
            $binPath = Join-Path $runtimeDir $bin
            if (-not (Test-Path $binPath) -or (Get-Item $binPath).Length -le 0) {
                $missingAfter += $bin
            }
        }
        if ($missingAfter.Count -gt 0) {
            Write-Host ("解压后仍缺少或为空：{0}" -f ($missingAfter -join ", ")) -ForegroundColor Yellow
            Write-Host ("  请手动把 windows-bin.zip 里的 ffmpeg.exe / mediamtx.exe 解压到：{0}" -f $runtimeDir) -ForegroundColor Yellow
        } else {
            Write-Host "解压完成。" -ForegroundColor Green
        }
    } else {
        Write-Host ("缺少内置工具包：{0}" -f $binZip) -ForegroundColor Yellow
    }
}

# 显式指定内置 ffmpeg，避免依赖 PATH 或当前目录
$ffmpegExe = Join-Path $runtimeDir "ffmpeg.exe"
if (Test-Path $ffmpegExe) {
    $env:BRIDGE_FFMPEG = $ffmpegExe
}

$credPath = Join-Path $runtimeDir "cred.dat"
$tokenPath = Join-Path $runtimeDir "token_cache.json"

# ── 第一步：检测本地 token 缓存是否有效 ──
$tokenValid = $false
$tokenPhone = ""
$tokenCamCount = 0
if (Test-Path $tokenPath) {
    try {
        $tk = Get-Content $tokenPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($tk.saved_at) {
            # 注意：PS 5.1 的 Get-Date -UFormat %s 返回本地时间戳（差一个时区），不能用
            $nowSec = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
            $ageH = ($nowSec - [double]$tk.saved_at) / 3600
        } else {
            $ageH = 999
        }
        # v2 缓存：cameras 数组（多摄像头）；旧版缓存：顶层 jwtoken/base_url（单摄像头）
        $tkCams = @()
        if ($null -ne $tk.cameras) {
            $tkCams = @($tk.cameras | Where-Object { $_.jwtoken -and $_.base_url })
        } elseif ($tk.jwtoken -and $tk.base_url) {
            $tkCams = @($tk)
        }
        if ($tkCams.Count -gt 0 -and $ageH -lt 72) {
            $tokenValid = $true
            $tokenPhone = $tk.phone
            $tokenCamCount = $tkCams.Count
            if ($ageH -lt 1) {
                $ageText = "{0:N0} 分钟前" -f ($ageH * 60)
            } else {
                $ageText = "{0:N1} 小时前" -f $ageH
            }
            Write-Host ("检测到本地有效 token（{0}保存，{1} 台摄像头），直接启动，跳过登录" -f $ageText, $tokenCamCount) -ForegroundColor Green
        } else {
            Write-Host ("本地 token 已过期或无效（{0:N1} 小时前），将重新登录" -f $ageH) -ForegroundColor Yellow
        }
    } catch {
        Write-Host "读取 token 缓存失败，将重新登录" -ForegroundColor Yellow
    }
}

# ── 第二步：读已保存的账号密码（cred.dat）──
if (Test-Path $credPath) {
    $credLines = Get-Content $credPath
    if (-not $Phone -and $credLines.Count -ge 1) {
        try {
            $Phone = [System.Net.NetworkCredential]::new("", (ConvertTo-SecureString $credLines[0])).Password
        } catch { Write-Host "读取保存的手机号失败，请重新设置账号" -ForegroundColor Yellow }
    }
    if (-not $Password -and $credLines.Count -ge 2) {
        try {
            $Password = [System.Net.NetworkCredential]::new("", (ConvertTo-SecureString $credLines[1])).Password
        } catch { Write-Host "读取保存的密码失败，请重新设置账号" -ForegroundColor Yellow }
    }
}

# ── 第三步：token 有效则跳过输入；否则需要账号密码 ──
if ($tokenValid) {
    # 有有效 token：直接用缓存，账号密码不是必需的
    # 但若缓存账号与传入账号不一致，以传入账号为准（换号场景）
    if ($Phone -and $tokenPhone -and $Phone -ne $tokenPhone) {
        $tokenValid = $false
        Write-Host "账号已更换，旧 token 作废，需要重新登录" -ForegroundColor Yellow
    }
}

if (-not $tokenValid) {
    # 不再在命令行强制输入账号密码，和 Docker 版保持一致：
    #   - 如果 cred.dat 已保存账号，或命令行传了 -Phone/-Password：走自动登录（需要时可用 设置账号.bat 保存）；
    #   - 否则启动后打开状态页 http://本机IP:9080/ ，在页面上输入手机号和密码登录一次，
    #     登录成功后 token 会自动保存到 windows\token_cache.json，下次启动直接读缓存、不再登录。
    if ($Phone -and $Password) {
        Write-Host "使用已保存的账号自动登录..." -ForegroundColor Cyan
    } else {
        $Phone = ""
        $Password = ""
        Write-Host "本地没有可用的 token：启动后请用浏览器打开状态页（见下方“状态页:”地址）" -ForegroundColor Yellow
        Write-Host "在页面上输入和家亲手机号和密码登录一次，token 会自动保存到本地，下次不用再登录。" -ForegroundColor Yellow
    }
}

if (-not $useExe) {
    if (-not $ProjectDir) {
        $ProjectDir = Join-Path $sharedRoot "cmcc-onvif-adapter-master"
    }
    $ProjectDir = (Resolve-Path $ProjectDir -ErrorAction Stop).Path
    if (-not (Test-Path (Join-Path $ProjectDir "auth.py"))) {
        throw "项目目录不对：$ProjectDir 下找不到 auth.py"
    }

    $venvDir = Join-Path $runtimeDir ".venv"
    if (-not (Test-Path (Join-Path $venvDir "Scripts\python.exe"))) {
        Write-Host "首次运行，正在创建虚拟环境并安装依赖..." -ForegroundColor Yellow
        python -m venv $venvDir
        if ($LASTEXITCODE -ne 0) { throw "创建虚拟环境失败，请确认已安装 Python 3.11+" }
    }
    $pythonExe = Join-Path $venvDir "Scripts\python.exe"
    $venvActivate = Join-Path $venvDir "Scripts\Activate.ps1"

    $marker = Join-Path $venvDir "deps_installed"
    if (-not (Test-Path $marker)) {
        Write-Host "安装 Python 依赖..." -ForegroundColor Yellow
        & $pythonExe -m pip install --upgrade pip | Out-Null
        & $pythonExe -m pip install "requests>=2.28"
        if ($LASTEXITCODE -ne 0) { throw "依赖安装失败" }
        New-Item -ItemType File $marker -Force | Out-Null
    }

    if (Test-Path $venvActivate) {
        Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
        . $venvActivate
    }
}

if (-not $MediaMtxExe) {
    $candidates = @(
        (Join-Path $runtimeDir "mediamtx.exe")
    )
    if (-not $useExe) {
        $candidates += (Join-Path $ProjectDir "mediamtx.exe")
    }
    $MediaMtxExe = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}

$proc = Get-Process mediamtx -ErrorAction SilentlyContinue
if ($proc) {
    Write-Host "检测到旧 MediaMTX 进程，正在清理..." -ForegroundColor Yellow
    $proc | Stop-Process -Force
    Start-Sleep -Seconds 1
}
# 端口设置：命令行参数优先，其次环境变量，默认 RTSP 8554 / HLS 8888 / WebRTC 8889（与 mediamtx.yml 一致）
$effRtsp = 8554
if ($env:BRIDGE_RTSP_PORT) { $effRtsp = [int]$env:BRIDGE_RTSP_PORT }
if ($RtspPort -gt 0) { $effRtsp = $RtspPort }
$effHls = 8888
if ($env:BRIDGE_HLS_PORT) { $effHls = [int]$env:BRIDGE_HLS_PORT }
if ($HlsPort -gt 0) { $effHls = $HlsPort }
$effWebrtc = 8889
if ($env:BRIDGE_WEBRTC_PORT) { $effWebrtc = [int]$env:BRIDGE_WEBRTC_PORT }
if ($WebrtcPort -gt 0) { $effWebrtc = $WebrtcPort }
$effMjpeg = $effRtsp + 1
if ($env:BRIDGE_MJPEG_PORT) { $effMjpeg = [int]$env:BRIDGE_MJPEG_PORT }

if ($MediaMtxExe) {
    $configPath = Join-Path $sharedRoot "mediamtx.yml"
    if (-not (Test-Path $configPath)) {
        $configPath = Join-Path $runtimeDir "mediamtx.yml"
    }
    $mtxDir = Split-Path -Parent $MediaMtxExe
    $useConfig = $configPath
    if (Test-Path $configPath) {
        # 确定对外 IP（WebRTC ICE + 桥接全局地址）：命令行 -HostIp > 状态页保存的选择
        # （runtime\host_ip.txt）> 环境变量 BRIDGE_HOST_IP > 自动识别。
        # 自动识别枚举网卡并排除代理 TUN 的 198.18.0.0/15、回环、链路本地，
        # 优先真实局域网（192.168 > 10 > 172.16/12）；代理劫持默认路由时
        # UDP 出口探测会拿到 198.18.0.1，不能用。
        $advIp = $HostIp
        if (-not $advIp) {
            $savedIpFile = Join-Path $runtimeDir "host_ip.txt"
            if (Test-Path $savedIpFile) {
                try { $advIp = (Get-Content $savedIpFile -TotalCount 1 -Encoding UTF8).Trim() } catch { $advIp = "" }
            }
        }
        if (-not $advIp) { $advIp = $env:BRIDGE_HOST_IP }
        if ($advIp -match '^(198\.(18|19)\.|127\.|169\.254\.|0\.)') {
            Write-Host ("对外 IP {0} 是代理 TUN/回环等不可用地址，已忽略，改自动识别真实网卡" -f $advIp) -ForegroundColor Yellow
            $advIp = ""
        }
        if (-not $advIp) {
            try {
                $probeIp = ""
                try {
                    $u = New-Object System.Net.Sockets.UdpClient
                    $u.Connect("223.5.5.5", 80)
                    $probeIp = $u.Client.LocalEndPoint.Address.ToString()
                    $u.Close()
                } catch { }
                $cands = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
                    Where-Object { $_.IPAddress -notmatch '^(198\.(18|19)\.|127\.|169\.254\.|0\.)' } |
                    ForEach-Object { $_.IPAddress } | Select-Object -Unique)
                $advIp = $cands | Sort-Object -Property @{Expression = {
                    $p = $_.Split('.') | ForEach-Object { [int]$_ }
                    $score = 50
                    if ($p[0] -eq 192 -and $p[1] -eq 168) { $score = 100 }
                    elseif ($p[0] -eq 10) { $score = 90 }
                    elseif ($p[0] -eq 172 -and $p[1] -ge 16 -and $p[1] -le 31) { $score = 80 }
                    elseif ($p[0] -eq 100 -and $p[1] -ge 64 -and $p[1] -le 127) { $score = 40 }
                    if ($_ -eq $probeIp) { $score += 10 }
                    -$score
                }} | Select-Object -First 1
            } catch { $advIp = "" }
        }
        if ($advIp) { $env:BRIDGE_HOST_IP = $advIp }
        # 始终生成临时配置：基础 mediamtx.yml 里 webrtcIPsFromInterfaces=true（独立启动也能用），
        # 这里按需替换端口，并在探测到真实 IP 时改成 false + [IP]，只发布该 IP 避免 ICE 选错网卡灰屏。
        # 探测不到 IP 时保留 true（自动收集），保证两项不会同时为空，不改动原文件。
        $cfgText = Get-Content $configPath -Raw -Encoding UTF8
        if ($advIp) {
            $cfgText = $cfgText -replace 'webrtcAdditionalHosts:\s*\[[^\]]*\]', "webrtcAdditionalHosts: [$advIp]"
            # 有真实 IP：关掉自动收集，只发布该 IP，避免虚拟网卡地址让浏览器 ICE 选错灰屏
            $cfgText = $cfgText -replace 'webrtcIPsFromInterfaces:\s*(true|false)', "webrtcIPsFromInterfaces: false"
            Write-Host ("WebRTC ICE 只发布地址: {0}" -f $advIp) -ForegroundColor Cyan
        } else {
            # 探测不到 IP：保持基础配置的 webrtcIPsFromInterfaces:true（自动收集），
            # 保证至少一项非空、mediamtx 能正常启动（只是可能含虚拟网卡地址）
        }
        $cfgText = $cfgText -replace 'rtspAddress:\s*:\d+', "rtspAddress: :$effRtsp"
        $cfgText = $cfgText -replace 'hlsAddress:\s*:\d+', "hlsAddress: :$effHls"
        $cfgText = $cfgText -replace 'webrtcAddress:\s*:\d+', "webrtcAddress: :$effWebrtc"
        $runtimeCfg = Join-Path $sharedRoot "mediamtx.runtime.yml"
        [System.IO.File]::WriteAllText($runtimeCfg, $cfgText, (New-Object System.Text.UTF8Encoding($false)))
        $useConfig = $runtimeCfg
        Start-Process -FilePath $MediaMtxExe -ArgumentList "`"$useConfig`"" -WorkingDirectory $mtxDir -WindowStyle Hidden -RedirectStandardError (Join-Path $runtimeDir "mediamtx.log")
    } else {
        Start-Process -FilePath $MediaMtxExe -WorkingDirectory $mtxDir -WindowStyle Hidden -RedirectStandardError (Join-Path $runtimeDir "mediamtx.log")
    }
    # 轮询等 RTSP 端口真正就绪（最多 15 秒），慢机器上固定 sleep 2 不够，会让 bridge 误判降级
    $mtxReady = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $client = New-Object System.Net.Sockets.TcpClient
            $handle = $client.BeginConnect("127.0.0.1", $effRtsp, $null, $null)
            if ($handle.AsyncWaitHandle.WaitOne(300, $false)) {
                $client.EndConnect($handle)
                $mtxReady = $true
                $client.Close()
                break
            }
            $client.Close()
        } catch { }
    }
    if ($mtxReady) {
        Write-Host ("MediaMTX 已就绪：RTSP 端口 {0} 正在监听" -f $effRtsp) -ForegroundColor Green
    } else {
        Write-Host ("⚠ MediaMTX 启动后 RTSP 端口 {0} 仍未监听，将降级为 MJPEG 模式" -f $effRtsp) -ForegroundColor Yellow
        Write-Host ("  请查看 MediaMTX 日志排查：{0}" -f (Join-Path $runtimeDir "mediamtx.log")) -ForegroundColor Yellow
        Write-Host "  常见原因：8554/8888/8889/8000 端口被占；mediamtx.exe 损坏或版本不兼容" -ForegroundColor Yellow
    }
} else {
    Write-Host ("未找到 mediamtx.exe，将降级到 MJPEG 模式（端口 {0} 起，每台 +1）" -f $effMjpeg) -ForegroundColor Yellow
    Write-Host "建议下载 https://github.com/bluenviron/mediamtx/releases 的 windows_amd64 版放到 windows 目录" -ForegroundColor Yellow
}

# 未缓冲的 Python 输出：从控制面板重定向日志时能看到实时进度（不受管道缓冲影响）
$env:PYTHONUNBUFFERED = "1"

$env:CMCC_PHONE = $Phone
$env:CMCC_PASSWORD = $Password
if (-not $useExe) { $env:CMCC_PROJECT = $ProjectDir }
$env:CMCC_CAM_INDEX = ($CamIndex -join ",")
$env:CMCC_RUN_DIR = $runtimeDir
# 对外 IP：-HostIp 显式指定最高优先；否则用上方确定的（保存选择/env/自动识别），
# 桥接与 MediaMTX ICE 共用同一个。没走 MediaMTX 分支时桥接自己读保存文件/自动识别。
if ($HostIp) { $env:BRIDGE_HOST_IP = $HostIp } elseif ($advIp) { $env:BRIDGE_HOST_IP = $advIp }
if ($WebPort -gt 0) { $env:BRIDGE_WEB_PORT = "$WebPort" }
if ($OnvifPort -gt 0) { $env:BRIDGE_ONVIF_PORT = "$OnvifPort" }
if ($RtspPort -gt 0) { $env:BRIDGE_RTSP_PORT = "$RtspPort" }
if ($HlsPort -gt 0) { $env:BRIDGE_HLS_PORT = "$HlsPort" }
if ($WebrtcPort -gt 0) { $env:BRIDGE_WEBRTC_PORT = "$WebrtcPort" }

# 用独立进程启动 bridge：
# 面板是用 -Command "& start.ps1 *>&1 | Out-File" 捕获输出的，若这里用 & 前台调用 bridge，
# bridge 作为管道下游的子进程，在启动多个 daemon 线程后会异常退出（实测状态页 9080 无法监听）。
# 改成 Start-Process 独立进程，bridge 通过 BRIDGE_LOG_FILE 自己把日志写文件，面板定时读该文件显示。
# 省 CPU 默认值（与 Docker 一致；已在环境变量里设过的不覆盖）
if (-not $env:BRIDGE_VIDEO_MODE) { $env:BRIDGE_VIDEO_MODE = "transcode" }
# 编码方式默认软编 libx264；状态页可切硬编（核显 QSV，解码+缩放+编码全走核显，
# CPU 大幅下降，保存后重启不丢、优先于这里）；硬编起不来自动回退软编。
# 也可预设 $env:BRIDGE_ENCODER = "hard" 让首次启动就用硬编。
if (-not $env:BRIDGE_ENCODER) { $env:BRIDGE_ENCODER = "soft" }
if (-not $env:BRIDGE_FFMPEG_PRESET) { $env:BRIDGE_FFMPEG_PRESET = "veryfast" }
if (-not $env:BRIDGE_FFMPEG_FPS) { $env:BRIDGE_FFMPEG_FPS = "15" }
if (-not $env:BRIDGE_AUDIO) { $env:BRIDGE_AUDIO = "aac" }
# 关键帧间隔默认 15（15fps 下每 1 秒一个 IDR）：源流抖动断连后，NVR 重连最多等 1 秒就能
# 继续出画/录像，减少录像时间轴上的几秒空洞；想更省码率可设 BRIDGE_FFMPEG_GOP=30
if (-not $env:BRIDGE_FFMPEG_GOP) { $env:BRIDGE_FFMPEG_GOP = "15" }
# -tune zerolatency + 多线程默认会把每帧切成 2 个 slice；MiBee NVR 等纯 Go MP4 封装录像机
# 对多 slice 敏感，回放/下载会出现半屏绿块+马赛克。默认关闭 slice 多线程，兼容优先。
if (-not $env:BRIDGE_FFMPEG_X264_PARAMS) { $env:BRIDGE_FFMPEG_X264_PARAMS = "slices=1:sliced-threads=0" }
if (-not $env:BRIDGE_WATCHDOG_NO_FRAME_SEC) { $env:BRIDGE_WATCHDOG_NO_FRAME_SEC = "30" }
# 状态页访问登录：可用 BRIDGE_WEB_USER / BRIDGE_WEB_PASSWORD 覆盖；
# 密码留空时首次启动自动生成并保存到 windows\runtime\web_password.txt
if (-not $env:BRIDGE_WEB_PASSWORD_FILE) { $env:BRIDGE_WEB_PASSWORD_FILE = Join-Path $runtimeDir "web_password.txt" }
$env:BRIDGE_LOG_FILE = Join-Path $runtimeDir "bridge-console.log"
$bridgeScript = Join-Path $sharedRoot "bridge.py"

if ($useExe) {
    $bridgeProc = Start-Process -FilePath $bridgeExe -PassThru -WindowStyle Hidden
} else {
    $bridgeProc = Start-Process -FilePath $pythonExe -ArgumentList "`"$bridgeScript`"" -PassThru -WindowStyle Hidden
}
Write-Host ("桥接进程已启动 (PID={0})" -f $bridgeProc.Id) -ForegroundColor Green
try {
    $bridgeProc.WaitForExit()
} finally {
    if ($CleanOnExit) {
        Write-Host "服务已退出，正在停止残留进程并清理解压出的 exe ..." -ForegroundColor Cyan
        & (Join-Path $coreDir "stop-cleanup.ps1")
    }
}
