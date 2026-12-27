"""RTSP/MJPEG relay — tries MediaMTX RTSP, falls back to MJPEG HTTP.

每台摄像头一个 RTSPRelay 实例：各自维护自己的 ffmpeg 进程、推流路径
（rtsp://localhost:8554/<path>）和运行模式，互不影响。

可靠性（2026-12 修复）：
- stderr 不再丢弃：后台线程环形保留最近行（URL/token 脱敏），并解析
  frame= 计数更新「最近帧时间」；退出时打印完整命令（脱敏）+ stderr
  前 20 行（输入探测段），方便定性。
- alive() 带无帧看门狗：进程还在但超过阈值没新帧，主动 kill 并返回
  False，监控线程随即重新取流重启——治「token 有效但推流状态没了」。

重要教训（三次修复）：云端直播地址不能被打开两次。上一版为了决定
copy/转码先用 ffprobe 打开同一 FLV 地址探测，ffmpeg 再打开时云端
返回无效数据（Invalid data found when processing input），推流起不来。
旧版从不预探测、命令是已知可用的。所以现在：
- 默认命令以旧版为基（veryfast/crf20/音频 AAC 64k 重编码/不加
  rw_timeout），v1.0.3 起默认到达时间戳 + 恒定 15fps 补帧（云端 PTS
  跳变/压缩会让 NVR 合并录像快放丢段，预览却正常；BRIDGE_WALLCLOCK_TS=0
  / BRIDGE_FFMPEG_FPS=0 可分别关）；看门狗靠 stderr 解析+kill。
- 省 CPU 全部改 opt-in：BRIDGE_FFMPEG_PRESET=ultrafast、
  BRIDGE_FFMPEG_GOP=15（关键帧间隔，默认 30）、
  BRIDGE_FFMPEG_CRF=28 / BRIDGE_FFMPEG_MAXRATE=1200k / BRIDGE_FFMPEG_BUFSIZE=2400k（压码率减包量）、
  BRIDGE_AUDIO=copy/off、BRIDGE_VIDEO_MODE=copy（强制直通，不探测）、
  BRIDGE_FFMPEG_RW_TIMEOUT_US=15000000，逐项开、逐项验证。
  BRIDGE_VIDEO_MODE=auto 等同 transcode（不再自动探测）。
  真要探测必须显式 BRIDGE_PROBE_SOURCE=1（自担地址被占用的风险）。
- 快速无帧退出时逐级回退：先回旧版安全参数（若开了 opt-in 项），
  再加 probesize/analyzeduration 放大输入探测。
"""

import collections
import os
import re
import socket
import subprocess
import threading
import time


def _ffmpeg_bin():
    """ffmpeg 可执行文件（默认用 PATH 里的 ffmpeg，可用 BRIDGE_FFMPEG 覆盖）。"""
    return os.getenv("BRIDGE_FFMPEG") or "ffmpeg"


def _ffprobe_bin():
    return os.getenv("BRIDGE_FFPROBE") or "ffprobe"


def requested_encoder():
    """状态页/环境变量选的编码方式：soft=libx264 软编（默认），
    hard=核显硬编（Windows 走 QSV，Linux/Docker 走 VAAPI）；
    也可直接写 qsv / vaapi 强制指定。每次启动 ffmpeg 时现读环境变量，
    状态页切换后重启推流即生效，不用重启桥接进程。"""
    v = (os.getenv("BRIDGE_ENCODER", "soft") or "soft").strip().lower()
    if v in ("hard", "hw", "hardware", "gpu"):
        return "qsv" if os.name == "nt" else "vaapi"
    if v in ("qsv", "vaapi"):
        return v
    return "soft"


def _env_float(name, default):
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return float(default)


# 输入读写超时（微秒）：默认 0=不加（与旧版命令逐字一致；僵死由无帧
# 看门狗 kill 兜底）。想开设 BRIDGE_FFMPEG_RW_TIMEOUT_US=15000000。
RW_TIMEOUT_US = int(_env_float("BRIDGE_FFMPEG_RW_TIMEOUT_US", 0))
# 无帧看门狗：超过这么多秒没有新帧就 kill 重启（启动宽限同此值）
NO_FRAME_SEC = _env_float("BRIDGE_WATCHDOG_NO_FRAME_SEC", 30)


def _check_port(host, port, timeout=1.0):
    """Check if a TCP port is open on the given host."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (socket.timeout, ConnectionRefusedError, OSError):
        return False


def _is_mediamtx(host, port, timeout=1.0):
    """端口开着时进一步确认监听者是不是 MediaMTX：发一个 RTSP OPTIONS，MediaMTX(gortsplib) 的响应带 Server: gortsplib。
    端口被别的程序（其它 RTSP 服务、HTTP 服务等）占用时返回 False，避免把 ffmpeg 推给错误的服务。"""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(("OPTIONS rtsp://%s:%d/ RTSP/1.0\r\nCSeq: 1\r\n\r\n" % (host, int(port))).encode())
            data = b""
            while len(data) < 2048:
                chunk = s.recv(1024)
                if not chunk:
                    break
                data += chunk
                if b"\r\n\r\n" in data:
                    break
        return b"RTSP/1.0 200" in data and b"Server: gortsplib" in data
    except Exception:
        return False


def _port_in_use(port):
    """本机 TCP 端口是否被占用（IPv4 127.0.0.1 与 localhost 都试一下，避免只监听 IPv4 的程序被漏掉）。"""
    return _check_port("127.0.0.1", port) or _check_port("localhost", port)


def _mediamtx_on(port):
    """本机该端口上监听的是不是 MediaMTX。"""
    return _is_mediamtx("127.0.0.1", port) or _is_mediamtx("localhost", port)


_URL_RE = re.compile(r"(?:https?|rtsp)://\S+")
_TOKEN_RE = re.compile(r"(?i)(token|jwtoken|sign|expired|sig)=[^\s&'\"]+")


def redact(line):
    """ffmpeg stderr 里会打印带 token 的云端流地址，落日志/状态页前必须脱敏。"""
    line = _URL_RE.sub("<url>", str(line))
    return _TOKEN_RE.sub(r"\1=<redacted>", line)


def _probe_source(flv_url):
    """ffprobe 探测源流编码/分辨率/音频，返回 dict 或 None。带 rw_timeout 防卡死。"""
    try:
        probe_cmd = [_ffprobe_bin()]
        if RW_TIMEOUT_US > 0:
            probe_cmd += ["-rw_timeout", str(RW_TIMEOUT_US)]
        result = subprocess.run(
            probe_cmd + ["-i", flv_url, "-show_streams",
             "-show_entries", "stream=codec_type,codec_name,width,height",
             "-of", "csv=p=0", "-loglevel", "error"],
            capture_output=True, text=True, timeout=20)
        info = {"video_codec": "", "width": 0, "height": 0, "audio_codec": ""}
        for row in result.stdout.splitlines():
            parts = [p.strip() for p in row.split(",")]
            # csv 列序按 show_entries 顺序：codec_name,codec_type,width,height（音频无宽高）
            if len(parts) >= 2 and parts[1] == "video":
                info["video_codec"] = parts[0]
                if len(parts) >= 4:
                    info["width"] = int(parts[2] or 0)
                    info["height"] = int(parts[3] or 0)
            elif len(parts) >= 2 and parts[1] == "audio":
                info["audio_codec"] = parts[0]
        return info if info["video_codec"] else None
    except Exception:
        return None


class RTSPRelay:
    """一台摄像头的 ffmpeg 转发进程：FLV(云端) -> MediaMTX RTSP 路径。"""

    def __init__(self, rtsp_port=8554, rtsp_path="camera", mjpeg_port=8555):
        self.rtsp_port = int(rtsp_port)
        self.rtsp_path = str(rtsp_path or "camera").strip("/") or "camera"
        self.mjpeg_port = int(mjpeg_port)
        self.push_url = f"rtsp://localhost:{self.rtsp_port}/{self.rtsp_path}"
        self._proc = None
        self._mode = None
        self.port_conflict = False     # True：RTSP 端口被非 MediaMTX 程序占用，才降级成 MJPEG
        self.mjpeg_port_busy = False   # True：MJPEG 降级端口也被占用
        # ── 看门狗 / 诊断状态 ──
        self._lock = threading.Lock()
        self.started_ts = 0.0
        self.last_frame_ts = 0.0       # 最近一次 frame 计数增长的时间
        self._last_frame_count = -1
        self.start_count = 0           # 累计启动次数（含首次）
        self.watchdog_kills = 0        # 被无帧看门狗 kill 的次数
        self.last_exit_info = ""       # 最近一次退出/被 kill 的原因
        self.video_mode_used = ""      # 最近一次实际用的：copy / transcode / mjpeg
        self.source_info = None        # ffprobe 探测结果（缓存）
        self._source_info_ts = 0.0
        self._force_transcode = False  # copy 失败后置 True，下次回退转码
        self._stderr_lines = collections.deque(maxlen=50)
        self._safe_mode = False        # 快速退出后回退旧版参数（关掉 opt-in 优化项）
        self._robust_input = False     # 再失败：放大 probesize/analyzeduration
        self.encoder_used = ""         # 最近一次实际编码器：libx264 / h264_qsv / h264_vaapi / copy
        self._hw_failed = False        # 硬编无帧失败过：本台自动回退软编，直到状态页重新选择
        self.encoder_fallback = ""     # 硬编回退原因（给状态页显示，空=没回退）
        self.last_ffmpeg_error = ""    # 最近一次 ffmpeg 关键错误行（脱敏）
        self._stderr_head = []         # 本次运行 stderr 前 20 行（输入探测段）
        self._last_cmd = ""            # 本次 ffmpeg 完整命令（脱敏）

    @property
    def proc(self):
        return self._proc

    @property
    def restart_count(self):
        return max(0, self.start_count - 1)

    def alive(self):
        """进程在跑且有新帧才算活。僵死（进程在、无新帧超阈值）主动 kill。"""
        p = self._proc
        if p is None:
            return False
        if p.poll() is not None:
            return False
        now = time.time()
        last = self.last_frame_ts or self.started_ts
        if last and now - last > NO_FRAME_SEC:
            with self._lock:
                # 双重检查，避免并发 alive() 重复 kill/计数
                if self._proc is p and p.poll() is None:
                    self.watchdog_kills += 1
                    self.last_exit_info = (
                        f"无帧看门狗：{now - last:.0f}s 无新帧，已 kill 重启"
                        f"（累计 {self.watchdog_kills} 次）")
                    print(f"[relay:{self.rtsp_path}] {self.last_exit_info}")
                    if self.video_mode_used == "copy":
                        self._force_transcode = True
                    if self.encoder_used in ("h264_qsv", "h264_vaapi") and not self.last_frame_ts:
                        self._note_hw_fail("硬编启动后长时间无帧")
                    try:
                        p.kill()
                    except Exception:
                        pass
            return False
        return True

    def get_mode(self):
        """Return current relay mode: 'rtsp' (audio+video) or 'mjpeg' (video only)."""
        return self._mode

    def get_rtsp_url(self, host_ip):
        """本机对外的播放地址（rtsp 模式为 RTSP，mjpeg 降级模式为 HTTP）。"""
        if self._mode == "mjpeg":
            return f"http://{host_ip}:{self.mjpeg_port}/stream"
        return f"rtsp://{host_ip}:{self.rtsp_port}/{self.rtsp_path}"

    def status_info(self):
        now = time.time()
        return {
            "last_frame_ts": self.last_frame_ts,
            "frame_age_sec": (now - self.last_frame_ts) if self.last_frame_ts else None,
            "ffmpeg_start_count": self.start_count,
            "ffmpeg_restart_count": self.restart_count,
            "watchdog_kills": self.watchdog_kills,
            "video_mode": self.video_mode_used,
            "source_codec": (self.source_info or {}).get("video_codec", ""),
            "last_exit_info": self.last_exit_info,
            "ffmpeg_last_line": self._stderr_lines[-1] if self._stderr_lines else "",
            "ffmpeg_error": self.last_ffmpeg_error,
            "ffmpeg_cmd": self._last_cmd,
            "encoder_used": self.encoder_used,
            "encoder_requested": requested_encoder(),
            "encoder_fallback": self.encoder_fallback,
            "safe_mode": self._safe_mode,
            "robust_input": self._robust_input,
        }

    # ── ffmpeg 进程管理 ──────────────────────────────
    def _spawn(self, cmd):
        """启动 ffmpeg，stderr 后台线程解析 frame= 并环形保留（脱敏）。"""
        self._last_frame_count = -1
        self.last_frame_ts = 0.0
        self._stderr_head = []
        self._stderr_lines.clear()
        self._last_cmd = redact(" ".join(str(c) for c in cmd))
        self.started_ts = time.time()
        self.start_count += 1
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        self._proc = proc
        threading.Thread(target=self._stderr_reader, args=(proc,),
                         daemon=True).start()
        time.sleep(2)
        ok = proc.poll() is None
        if not ok:
            self.last_exit_info = f"ffmpeg 启动后立即退出（code={proc.returncode}）"
            if self.video_mode_used == "copy":
                self._force_transcode = True
            if self.encoder_used in ("h264_qsv", "h264_vaapi"):
                self._note_hw_fail(f"硬编 ffmpeg 立即退出（code={proc.returncode}）")
            else:
                self._note_fast_fail()
        return ok

    def _note_hw_fail(self, reason):
        """硬编起不来/无帧：标记回退软编（保留 CFR/时间戳等现行参数，
        不进 safe_mode 旧参数），下次监控重启自动用 libx264。
        状态页重新保存编码选择时会清掉标记，可再次尝试硬编。"""
        if not self._hw_failed:
            print(f"[relay:{self.rtsp_path}] {reason}，自动回退软编 libx264"
                  "（核显/驱动/容器 /dev/dri 透传问题排查后，在状态页重新保存硬编可重试）")
        self._hw_failed = True
        self.encoder_fallback = reason + "，已自动回退软编"

    def reset_encoder_fallback(self):
        self._hw_failed = False
        self.encoder_fallback = ""

    def _note_fast_fail(self):
        """快速无帧退出逐级回退：先关 opt-in 优化回旧版参数，再放大输入探测。"""
        if not self._safe_mode:
            self._safe_mode = True
            print(f"[relay:{self.rtsp_path}] ffmpeg 快速退出，下次回退旧版参数"
                  "（veryfast/音频重编码/不限帧/无 rw_timeout）重试")
        elif not self._robust_input:
            self._robust_input = True
            print(f"[relay:{self.rtsp_path}] 旧版参数仍快速退出，下次放大输入探测"
                  "（probesize/analyzeduration=10M）重试")

    def _stderr_reader(self, proc):
        buf = b""
        try:
            while True:
                chunk = proc.stderr.read1(4096) if proc.stderr else b""
                if not chunk:
                    break
                buf += chunk
                # ffmpeg 状态行用 \r 分隔，普通日志用 \n，两种都切
                parts = re.split(rb"[\r\n]+", buf)
                buf = parts.pop() if parts else b""
                for raw in parts:
                    self._handle_stderr_line(raw)
            if buf:
                self._handle_stderr_line(buf)
        except Exception:
            pass
        # 进程结束：把 stderr 最后几行打进主日志/状态页，不然退出原因永远看不到
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        run_sec = time.time() - self.started_ts if self.started_ts else 0
        tail = [ln for ln in list(self._stderr_lines)[-8:]
                if "frame=" not in ln]
        # 状态页保留首行关键错误（Invalid data/Error/failed...），没有才用尾行
        key = next((ln for ln in list(self._stderr_lines)
                    if re.search(r"Invalid data|Error|error|failed|Forbidden|"
                                 r"timed out|Connection|404|403", ln)), "")
        if key or tail:
            self.last_ffmpeg_error = (key or tail[-1])[:500]
        if proc.returncode not in (0, None) or not self.last_frame_ts:
            self.last_exit_info = (f"ffmpeg 已退出（code={proc.returncode}，"
                                   f"运行 {run_sec:.0f}s，"
                                   f"{'有帧' if self.last_frame_ts else '无帧'}）")
            print(f"[relay:{self.rtsp_path}] {self.last_exit_info}")
            print(f"[relay:{self.rtsp_path}] 命令: {self._last_cmd}")
            print(f"[relay:{self.rtsp_path}] stderr 前 {len(self._stderr_head)} 行：")
            for ln in self._stderr_head:
                print(f"[relay:{self.rtsp_path}]   ffmpeg: {ln}")
            print(f"[relay:{self.rtsp_path}] stderr 最后几行：")
            for ln in tail:
                print(f"[relay:{self.rtsp_path}]   ffmpeg: {ln}")
            if run_sec < 15 and not self.last_frame_ts and self._proc is proc:
                # _proc 已换新进程说明是状态页切换编码主动停的旧进程，不算失败
                if self.encoder_used in ("h264_qsv", "h264_vaapi"):
                    self._note_hw_fail(f"硬编 ffmpeg 快速退出（code={proc.returncode}）")
                else:
                    self._note_fast_fail()
            if self.video_mode_used == "copy":
                self._force_transcode = True

    def _handle_stderr_line(self, raw):
        try:
            line = raw.decode("utf-8", "replace").strip()
        except Exception:
            return
        if not line:
            return
        m = re.search(r"frame=\s*(\d+)", line)
        if m:
            count = int(m.group(1))
            if count != self._last_frame_count:
                self._last_frame_count = count
                self.last_frame_ts = time.time()
            return  # 状态行不进环形日志，免得刷满
        clean = redact(line)[:300]
        if len(self._stderr_head) < 20:
            self._stderr_head.append(clean)
        self._stderr_lines.append(clean)

    def _decide_video_mode(self, flv_url, scale):
        """决定 copy 直通还是转码。默认绝不 ffprobe 预打开云端直播地址：
        地址被探测连接占用后 ffmpeg 再打开会拿到 Invalid data（实测教训）。
        copy 只能显式 BRIDGE_VIDEO_MODE=copy 强制（不探测，源不是 H.264
        或需缩放时下游可能播不了，失败自动回退转码）；auto=transcode。
        显式 BRIDGE_PROBE_SOURCE=1 才恢复旧探测逻辑（自担风险）。"""
        want = (os.getenv("BRIDGE_VIDEO_MODE", "auto") or "auto").strip().lower()
        if want == "copy" and not self._force_transcode:
            return "copy", self.source_info or {}
        if want == "auto" and os.getenv("BRIDGE_PROBE_SOURCE") == "1" \
                and not self._force_transcode:
            if not self.source_info or time.time() - self._source_info_ts > 6 * 3600:
                info = _probe_source(flv_url)
                if info:
                    self.source_info = info
                    self._source_info_ts = time.time()
            info = self.source_info or {}
            if info.get("video_codec") == "h264" and not scale:
                return "copy", info
            return "transcode", info
        return "transcode", self.source_info or {}

    def _start_rtsp_push(self, flv_url):
        """Push live stream to MediaMTX via RTSP，低延迟。源 H.264 时 copy 直通省 CPU。"""
        threads = os.getenv("BRIDGE_FFMPEG_THREADS", "2")
        # 默认 veryfast 与旧版一致；省 CPU 可 opt-in BRIDGE_FFMPEG_PRESET=ultrafast
        preset = os.getenv("BRIDGE_FFMPEG_PRESET", "veryfast")
        # 可选缩放输出。默认 1280:720：源流常见 HEVC 2304x1296，老盒子/浏览器解不了。
        # 想保留源分辨率：BRIDGE_FFMPEG_SCALE=none（源 H.264 时还会走 copy 直通）
        scale = os.getenv("BRIDGE_FFMPEG_SCALE", "1280:720").strip()
        if scale.lower() in ("none", "off", "0", "no"):
            scale = ""
        # 恒定帧率默认 15（v1.0.3）：云端 FLV 时间戳会跳变/压缩、帧会成串
        # 到达或成段缺失，照源 PTS 推流时预览正常，但 NVR 按帧数合并录像
        # 会快放/丢段。fps 滤镜按时间戳补帧填空洞、丢多余帧，输出 CFR，
        # 帧数与真实时长对齐。显式 BRIDGE_FFMPEG_FPS=0 恢复不限帧旧行为。
        # 音频直通 opt-in：BRIDGE_AUDIO=copy/off；auto 等同 aac 重编码。
        fps = _env_float("BRIDGE_FFMPEG_FPS", 15)
        # 关键帧间隔（默认 30，与旧版一致）。老盒子/监控墙接入时等 IDR 出画，
        # 可设 BRIDGE_FFMPEG_GOP=15 让 15fps 下每 1 秒一个关键帧，缩短首帧等待。
        try:
            gop = max(1, int(os.getenv("BRIDGE_FFMPEG_GOP", "30") or "30"))
        except ValueError:
            gop = 30
        # 码率控制（默认 crf 20 / maxrate 6M / bufsize 12M，与旧版一致）。
        # 老盒子 UDP 接收缓冲小，码率包量太大会每秒溢出丢包→丢参考帧只剩关键帧，
        # 可设 BRIDGE_FFMPEG_CRF=28、BRIDGE_FFMPEG_MAXRATE=1200k、BUFSIZE=2400k。
        crf = os.getenv("BRIDGE_FFMPEG_CRF", "20") or "20"
        maxrate = os.getenv("BRIDGE_FFMPEG_MAXRATE", "6M") or "6M"
        bufsize = os.getenv("BRIDGE_FFMPEG_BUFSIZE", "12M") or "12M"
        # 额外 x264 参数（默认空）。-tune zerolatency + 多线程会按线程数切 slice（2 slices/帧），
        # 某些老盒子硬解（全志 cedarc）只解关键帧/1fps，可设 slices=1:sliced-threads=0。
        x264_params = (os.getenv("BRIDGE_FFMPEG_X264_PARAMS", "") or "").strip()
        audio_mode = (os.getenv("BRIDGE_AUDIO", "aac") or "aac").strip().lower()
        if audio_mode == "auto":
            audio_mode = "aac"
        if self._safe_mode:
            # 回退旧版逐字参数：关掉全部 opt-in 优化项
            fps = 0
            gop = 30
            crf, maxrate, bufsize = "20", "6M", "12M"
            x264_params = ""
            audio_mode = "aac"
            preset = "veryfast"

        mode, info = self._decide_video_mode(flv_url, scale)
        self.video_mode_used = mode
        if info.get("video_codec"):
            print(f"[relay:{self.rtsp_path}] 源编码={info.get('video_codec')}"
                  f" {info.get('width') or '?'}x{info.get('height') or '?'}"
                  f" 音频={info.get('audio_codec') or '未知'} -> 视频模式={mode}")
        else:
            print(f"[relay:{self.rtsp_path}] 视频模式={mode}"
                  f"{'（安全参数）' if self._safe_mode else ''}"
                  f"{'（放大输入探测）' if self._robust_input else ''}")

        # 注意：不能加 -fflags nobuffer（HEVC 首个 IDR 参考帧问题，画面灰屏，见旧注释）。
        # rw_timeout 仅 opt-in 且安全模式下强制关。
        # 时间戳改用本机到达时间（v1.0.3，BRIDGE_WALLCLOCK_TS=0 可关，安全
        # 模式回退旧参数时也关）：云端 PTS 被压缩/跳变时，录像时长不再被
        # 压短快放；配合下方 fps 滤镜补帧，停顿段也有帧占位不丢段。
        wallclock = (not self._safe_mode
                     and (os.getenv("BRIDGE_WALLCLOCK_TS", "1") or "1").strip() != "0")
        # 编码方式：soft=libx264；hard 按平台 QSV(Windows)/VAAPI(Linux,Docker)。
        # 硬编走全链路（核显解码 HEVC + 缩放 + 编码），CPU 只剩拉流/音频/调度；
        # 本台硬编失败过（_hw_failed）或回退安全参数时用软编，保证先出画。
        enc = requested_encoder()
        hw = enc if (enc in ("qsv", "vaapi") and mode != "copy"
                     and not self._hw_failed and not self._safe_mode) else ""
        if enc in ("qsv", "vaapi") and mode != "copy" and self._hw_failed:
            print(f"[relay:{self.rtsp_path}] 硬编此前失败，本次用软编 libx264（状态页重新保存硬编可重试）")
        cmd = [_ffmpeg_bin(), "-flags", "low_delay"]
        if hw == "vaapi":
            va_dev = (os.getenv("BRIDGE_VAAPI_DEVICE", "") or "/dev/dri/renderD128").strip()
            cmd += ["-init_hw_device", f"vaapi=va:{va_dev}",
                    "-hwaccel", "vaapi", "-hwaccel_output_format", "vaapi",
                    "-hwaccel_device", "va"]
        elif hw == "qsv":
            cmd += ["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"]
        if wallclock:
            cmd += ["-use_wallclock_as_timestamps", "1"]
        if RW_TIMEOUT_US > 0 and not self._safe_mode:
            cmd += ["-rw_timeout", str(RW_TIMEOUT_US)]
        if self._robust_input:
            cmd += ["-probesize", "10000000", "-analyzeduration", "10000000"]
        cmd += ["-i", flv_url, "-map", "0:v:0"]
        if audio_mode != "off":
            cmd += ["-map", "0:a:0?"]
        self.encoder_used = "copy" if mode == "copy" else (
            f"h264_{hw}" if hw else "libx264")
        if mode == "copy":
            # FLV(AVCC) -> RTSP 直通：生成 PTS、负时间戳归零，避免下游时间戳错乱；
            # 关键帧间隔沿用源流，下游加入时等下一个关键帧出画。
            cmd += ["-c:v", "copy", "-fflags", "+genpts",
                    "-avoid_negative_ts", "make_zero",
                    # 直通不补帧：原样保留到达时间戳，别让 vsync 按猜测帧率
                    # 复制/丢帧把时长改掉（录像合并快放的来源之一）
                    "-fps_mode", "passthrough"]
        elif hw:
            # 核显缩放（scale_qsv/scale_vaapi）；fps 滤镜不支持硬件帧，
            # 恒定帧率靠下方 -r + -fps_mode cfr 在编码前补/丢帧实现。
            w_h = scale.split(":") if scale and ":" in scale else []
            if hw == "qsv":
                vf = f"scale_qsv=w={w_h[0]}:h={w_h[1]}" if len(w_h) == 2 else "scale_qsv=format=nv12"
            else:
                vf = (f"scale_vaapi=w={w_h[0]}:h={w_h[1]}:format=nv12"
                      if len(w_h) == 2 else "scale_vaapi=format=nv12")
            cmd += ["-vf", vf]
            if fps > 0:
                cmd += ["-r", f"{fps:g}", "-fps_mode", "cfr"]
            # 硬编没有 CRF：用码率上限控制（与软编 maxrate/bufsize 同口径，
            # 方便状态页切换对比资源与画质）；GOP/B 帧与软编一致，
            # 每帧单 slice 是硬件编码器默认行为，MiBee 绿屏问题不复现。
            cmd += ["-c:v", f"h264_{hw}",
                    "-b:v", maxrate, "-maxrate", maxrate, "-bufsize", bufsize,
                    "-g", str(gop), "-bf", "0"]
            if hw == "qsv":
                qsv_preset = preset if preset in (
                    "veryfast", "faster", "fast", "medium", "slow") else "veryfast"
                cmd += ["-preset", qsv_preset, "-async_depth", "1",
                        "-forced_idr", "1"]
            else:
                cmd += ["-async_depth", "1", "-idr_interval", "0"]
        else:
            vf = []
            if scale:
                vf.append("scale=" + scale)
            if fps > 0:
                vf.append(f"fps={fps:g}")
            if vf:
                cmd += ["-vf", ",".join(vf)]
            if fps > 0:
                # 输出锁定恒定帧率：与 fps 滤镜一致，SPS/容器帧率写对，
                # NVR 合并录像按此帧率算时长不会快放
                cmd += ["-r", f"{fps:g}", "-fps_mode", "cfr"]
            cmd += ["-c:v", "libx264", "-preset", preset, "-tune", "zerolatency",
                    "-threads", threads,
                    "-crf", crf, "-maxrate", maxrate, "-bufsize", bufsize,
                    "-pix_fmt", "yuv420p",
                    "-g", str(gop), "-keyint_min", str(gop),
                    "-sc_threshold", "0", "-bf", "0"]
            if x264_params:
                cmd += ["-x264-params", x264_params]
        if audio_mode == "off":
            cmd += ["-an"]
        elif audio_mode == "copy":
            cmd += ["-c:a", "copy"]
        else:
            cmd += ["-c:a", "aac", "-b:a", "64k", "-ar", "44100", "-ac", "1"]
        cmd += ["-f", "rtsp", "-rtsp_transport", "tcp", self.push_url]
        return self._spawn(cmd)

    def _start_mjpeg_relay(self, flv_url):
        """Fall back to MJPEG HTTP relay (video only, no audio)."""
        self.mjpeg_port_busy = _port_in_use(self.mjpeg_port)
        self.video_mode_used = "mjpeg"
        self.encoder_used = "mjpeg"
        fps = 0 if self._safe_mode else _env_float("BRIDGE_FFMPEG_FPS", 15)
        cmd = [_ffmpeg_bin(), "-re"]
        if RW_TIMEOUT_US > 0 and not self._safe_mode:
            cmd += ["-rw_timeout", str(RW_TIMEOUT_US)]
        cmd += ["-i", flv_url]
        if fps > 0:
            cmd += ["-vf", f"fps={fps:g}"]
        cmd += ["-c:v", "mjpeg", "-q:v", "5", "-f", "mpjpeg",
                f"http://0.0.0.0:{self.mjpeg_port}/stream"]
        return self._spawn(cmd)

    def start(self, flv_url):
        """Try MediaMTX RTSP; if unavailable (or the port is taken by another program), fall back to MJPEG HTTP relay."""
        self.port_conflict = False
        self.mjpeg_port_busy = False
        # 上一个进程若还挂着先停掉，避免两个 ffmpeg 推同一路径
        if self._proc is not None and self._proc.poll() is None:
            self.stop()
        if _port_in_use(self.rtsp_port):
            if _mediamtx_on(self.rtsp_port):
                self._mode = "rtsp"
                return self._start_rtsp_push(flv_url)
            # 端口开着但不是 MediaMTX（被别的程序占了）：不能往里推流，降级 MJPEG 并标记冲突
            self.port_conflict = True
        self._mode = "mjpeg"
        return self._start_mjpeg_relay(flv_url)

    def stop(self):
        """Terminate this camera's relay process."""
        p = self._proc
        self._proc = None
        if p is not None:
            try:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=3)
                    except Exception:
                        p.kill()
            except Exception:
                pass
