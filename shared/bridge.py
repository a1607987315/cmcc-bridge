#!/usr/bin/env python3
"""CMCC-V31S 一键桥接（多摄像头版）：
一次登录管理账号下所有摄像头：
  - 每台独立取流 + ffmpeg 转推，RTSP 路径 /camera、/camera2、/camera3 ...
  - 每台独立 ONVIF 端口（8089、8090、8091 ...）和独立云台
  - Token 过期自动重登；本地缓存优先；无 token 时在状态页网页登录
"""
import os
import sys
import time
import socket
import threading
import collections
import hashlib
import hmac
import base64
import struct
import ipaddress

# 强制 UTF-8 输出，避免中文在 GBK 终端乱码
if hasattr(sys.stdout, "reconfigure"):
    # line_buffering：打包成二进制后 docker logs 也能及时看到 print 日志
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

# Windows 面板启动时可指定 BRIDGE_LOG_FILE，让本进程自己把输出写到日志文件。
# 这样面板无需用管道捕获 stdout（管道会让多 daemon 线程的 bridge 异常退出），
# 只需 Start-Process 独立启动 + 定时读这个文件显示日志。
_BRIDGE_LOG_FILE = os.getenv("BRIDGE_LOG_FILE", "")
if _BRIDGE_LOG_FILE:
    try:
        class _Tee:
            def __init__(self, stream, fh):
                self.stream = stream
                self.fh = fh
            def write(self, s):
                self.stream.write(s)
                try:
                    self.fh.write(s)
                    self.fh.flush()
                except Exception:
                    pass
            def flush(self):
                try:
                    self.stream.flush()
                except Exception:
                    pass
                try:
                    self.fh.flush()
                except Exception:
                    pass
        _lfh = open(_BRIDGE_LOG_FILE, "a", encoding="utf-8", errors="replace")
        sys.stdout = _Tee(sys.stdout, _lfh)
        sys.stderr = _Tee(sys.stderr, _lfh)
    except Exception as _e:
        print(f"[警告] 日志文件重定向失败（不影响运行）: {_e}")

# 收集最近日志给状态网页显示（同时照常输出到控制台 / docker logs）
LOG_LINES = collections.deque(maxlen=1000)
_log_lock = threading.Lock()
_AUTH_NOTICE_TAG = "[状态页登录]"   # 管理页账号/密码提示只进控制台与本地日志，不进网页日志


class _LogTee:
    def __init__(self, orig):
        self._orig = orig
        self._buf = ""

    def write(self, s):
        try:
            with _log_lock:
                self._buf += s
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    line = line.rstrip("\r")
                    # 状态页日志每行加时间戳，方便排查；已自带 yyyy-mm-dd 的行（onvif 等）不重复加
                    has_date = len(line) > 10 and line[:4].isdigit() and line[4] == "-" and line[7] == "-"
                    if line.startswith(_AUTH_NOTICE_TAG):
                        continue
                    if line and not has_date:
                        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}"
                    LOG_LINES.append(line)
        except Exception:
            pass
        return self._orig.write(s)

    def flush(self):
        try:
            self._orig.flush()
        except Exception:
            pass

    def __getattr__(self, name):
        return getattr(self._orig, name)


if not isinstance(sys.stdout, _LogTee):
    sys.stdout = _LogTee(sys.stdout)
if not isinstance(sys.stderr, _LogTee):
    sys.stderr = _LogTee(sys.stderr)

BRIDGE_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))  # PyInstaller 单 exe 时以 exe 所在目录为准   # shared/：代码与模块目录
# 运行目录：token_cache.json、ffmpeg.exe 等（Windows 为 windows/，Docker 为 /app）
RUN_DIR = os.getenv("CMCC_RUN_DIR") or BRIDGE_DIR
# 让项目模块能用裸命令调用 ffmpeg.exe / ffprobe
for _p in (RUN_DIR, BRIDGE_DIR, getattr(sys, "_MEIPASS", BRIDGE_DIR)):
    if _p not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = _p + os.pathsep + os.environ.get("PATH", "")

PHONE = os.getenv("CMCC_PHONE") or ""
PASSWORD = os.getenv("CMCC_PASSWORD") or ""
PROJECT = os.getenv(
    "CMCC_PROJECT",
    os.path.join(BRIDGE_DIR, "cmcc-onvif-adapter-master"),
)

RTSP_PORT = int(os.getenv("BRIDGE_RTSP_PORT", "8554"))        # MediaMTX RTSP 端口（与 mediamtx 配置联动）
HLS_PORT = int(os.getenv("BRIDGE_HLS_PORT", "8888"))          # MediaMTX HLS 预览端口
WEBRTC_PORT = int(os.getenv("BRIDGE_WEBRTC_PORT", "8889"))    # MediaMTX WebRTC 预览端口
MJPEG_BASE_PORT = int(os.getenv("BRIDGE_MJPEG_PORT", str(RTSP_PORT + 1)))  # 无 MediaMTX 时降级 MJPEG 的起始端口
ONVIF_BASE_PORT = int(os.getenv("BRIDGE_ONVIF_PORT", "8089"))
DISCOVERY_ENABLED = os.getenv("BRIDGE_DISCOVERY", "1") != "0"

# 源码运行时把模块目录加入路径；打包成 exe/二进制后模块已内置，目录不存在也没关系
if os.path.isdir(PROJECT):
    sys.path.insert(0, PROJECT)
    os.chdir(PROJECT)

from auth import HJQAuth, CameraInfo
import stream as stream_mod
import json
from stream import keep_alive
from reliability import backoff_delay, classify_keepalive, is_region_error
from ptz import PTZController
import onvif
import onvif.rtsp_relay as relay_mod
from webui import start_web_server_thread
from webauth import WebAuth


# ── 本机对外 IP（状态页可选择，保存后全局使用）────────────
# 代理 TUN（如 FlClash）会劫持默认路由，UDP 探测出口会拿到 198.18.0.1
# 这类基准测试网段地址，EasyNVR/盒子根本连不上。所以自动识别时排除
# 198.18.0.0/15、回环、链路本地，优先真实局域网网卡；状态页还可手动
# 选择/填写并保存到 host_ip.txt（token 缓存同目录，重启不丢，
# Docker/Windows 启动脚本也会读它给 MediaMTX 的 WebRTC ICE 用）。
# 优先级：状态页保存的选择 > BRIDGE_HOST_IP 环境变量 > 自动识别。
_HOST_IP_FILE = os.getenv("BRIDGE_HOST_IP_FILE") or os.path.join(
    os.path.dirname(os.path.abspath(os.getenv("CMCC_TOKEN_CACHE") or ""))
    if os.getenv("CMCC_TOKEN_CACHE") else RUN_DIR,
    "host_ip.txt",
)
_EXCLUDED_NETS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16",
    "198.18.0.0/15",   # 代理 TUN 常用网段（FlClash 等），不是真实局域网
    "224.0.0.0/4", "240.0.0.0/4",
))


def _valid_host_ip(ip):
    """可作为对外地址的 IPv4：格式对，且不是回环/链路本地/代理 TUN 网段。"""
    try:
        addr = ipaddress.IPv4Address(str(ip or "").strip())
    except Exception:
        return False
    return not any(addr in net for net in _EXCLUDED_NETS)


def _ip_score(ip, probe_ip=""):
    addr = ipaddress.IPv4Address(ip)
    if addr in ipaddress.ip_network("192.168.0.0/16"):
        score = 100
    elif addr in ipaddress.ip_network("10.0.0.0/8"):
        score = 90
    elif addr in ipaddress.ip_network("172.16.0.0/12"):
        score = 80
    elif addr in ipaddress.ip_network("100.64.0.0/10"):
        score = 40    # CGNAT / Tailscale，能用但局域网优先
    else:
        score = 50    # 公网地址（VPS 等场景）
    if ip == probe_ip:
        score += 10   # 默认出口网卡加分（代理 TUN 地址已被排除，不会加到它头上）
    return score


def _probe_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("223.5.5.5", 80))
        return s.getsockname()[0]
    except Exception:
        return ""
    finally:
        s.close()


def host_ip_candidates():
    """枚举本机所有可用 IPv4（已排除代理 TUN/回环/链路本地），按推荐顺序排。"""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except Exception:
        pass
    if os.name != "nt":
        # Linux：逐个网卡 ioctl 取地址（getaddrinfo 在容器里常只给回环）
        try:
            import fcntl
            for _idx, name in socket.if_nameindex():
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    packed = fcntl.ioctl(
                        s.fileno(), 0x8915,  # SIOCGIFADDR
                        struct.pack("256s", name[:15].encode()),
                    )
                    found.add(socket.inet_ntoa(packed[20:24]))
                except Exception:
                    pass
                finally:
                    s.close()
        except Exception:
            pass
    probe = _probe_ip()
    if probe:
        found.add(probe)
    cands = [ip for ip in found if _valid_host_ip(ip)]
    cands.sort(key=lambda ip: (-_ip_score(ip, probe), ip))
    return cands


def local_ip():
    cands = host_ip_candidates()
    return cands[0] if cands else "127.0.0.1"


def _load_saved_host_ip():
    try:
        with open(_HOST_IP_FILE, "r", encoding="utf-8") as f:
            ip = f.read().strip()
        return ip if _valid_host_ip(ip) else ""
    except Exception:
        return ""


def _resolve_host_ip():
    """返回 (IP, 来源)：saved=状态页保存，env=环境变量，auto=自动识别。"""
    saved = _load_saved_host_ip()
    if saved:
        return saved, "saved"
    env_ip = (os.getenv("BRIDGE_HOST_IP") or "").strip()
    if env_ip and _valid_host_ip(env_ip):
        return env_ip, "env"
    if env_ip:
        print(f"⚠ BRIDGE_HOST_IP={env_ip} 是代理 TUN/回环等不可用地址，已忽略，改自动识别真实网卡")
    return local_ip(), "auto"


HOST_IP, HOST_IP_SOURCE = _resolve_host_ip()
_host_ip_lock = threading.Lock()


def _apply_host_ip(ip, source):
    """全局切换对外 IP：状态页/RTSP/ONVIF/HLS/WebRTC 地址立即按新 IP 生成，
    已启动的 ONVIF 服务同步更新（WS-Discovery 每次应答时读全局值）。
    MediaMTX 的 WebRTC ICE 候选是启动脚本生成的，需重启桥接才跟上。"""
    global HOST_IP, HOST_IP_SOURCE
    with _host_ip_lock:
        HOST_IP = ip
        HOST_IP_SOURCE = source
        os.environ["BRIDGE_HOST_IP"] = ip
        for w in list(globals().get("workers") or []):
            try:
                w.onvif.host_ip = ip
            except Exception:
                pass
    print(f"本机 IP 已切换为 {ip}（来源: {source}）：RTSP/ONVIF/HLS/WebRTC 地址已按新 IP 生成；"
          "WebRTC ICE 候选需重启桥接后由启动脚本按保存的选择生成")


def _web_set_host_ip(raw):
    """状态页保存本机 IP 选择。空/auto = 清除保存、恢复自动识别。"""
    ip = str(raw or "").strip()
    if ip.lower() in ("", "auto"):
        try:
            if os.path.exists(_HOST_IP_FILE):
                os.remove(_HOST_IP_FILE)
        except Exception as e:
            return {"ok": False, "message": f"清除保存的 IP 失败: {e}"}
        # 环境变量可能已被 _apply_host_ip 改写成上次的选择，清掉后重新自动识别，
        # 避免「恢复自动」又选回刚清除的那个 IP（重启后仍按 env/自动的原优先级）
        os.environ.pop("BRIDGE_HOST_IP", None)
        new_ip, source = local_ip(), "auto"
        _apply_host_ip(new_ip, source)
        return {"ok": True, "host_ip": new_ip,
                "message": f"已恢复自动识别，本机 IP: {new_ip}（已排除代理 198.18 网段）"}
    if not _valid_host_ip(ip):
        return {"ok": False,
                "message": "IP 不可用：请填真实局域网 IPv4（198.18/198.19 代理网段、127.x、169.254.x 不能选）"}
    try:
        os.makedirs(os.path.dirname(os.path.abspath(_HOST_IP_FILE)), exist_ok=True)
        tmp = _HOST_IP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(ip + "\n")
        os.replace(tmp, _HOST_IP_FILE)
    except Exception as e:
        return {"ok": False, "message": f"保存 IP 失败（目录不可写？）: {e}"}
    _apply_host_ip(ip, "saved")
    return {"ok": True, "host_ip": ip,
            "message": f"已保存，本机 IP 改为 {ip}：状态页与 RTSP/ONVIF/HLS/WebRTC 地址立即生效，"
                       "重启后仍用这个 IP（WebRTC ICE 候选重启桥接后跟上）"}


# ── 编码方式（状态页可选择软编/硬编，保存后重启推流生效）──────
# soft=libx264 软编（默认，CPU 转码）；hard=核显硬编全链路
# （Windows 走 QSV，Linux/Docker 走 VAAPI，Docker 需透传 /dev/dri）。
# 选择保存到 encoder.txt（token 缓存同目录，重启不丢）；
# 优先级：状态页保存的选择 > BRIDGE_ENCODER 环境变量 > soft。
# 硬编起不来时每台自动回退软编（见 rtsp_relay._note_hw_fail），
# 状态页重新保存一次编码选择会清掉回退标记、重新尝试。
_ENCODER_FILE = os.getenv("BRIDGE_ENCODER_FILE") or os.path.join(
    os.path.dirname(_HOST_IP_FILE), "encoder.txt")
_ENCODER_ALIASES = {"soft": "soft", "cpu": "soft", "libx264": "soft",
                    "hard": "hard", "hw": "hard", "hardware": "hard",
                    "gpu": "hard", "qsv": "hard", "vaapi": "hard"}


def _resolve_encoder():
    try:
        with open(_ENCODER_FILE, "r", encoding="utf-8") as f:
            saved = _ENCODER_ALIASES.get(f.read().strip().lower())
        if saved:
            return saved, "saved"
    except Exception:
        pass
    env = _ENCODER_ALIASES.get((os.getenv("BRIDGE_ENCODER", "") or "").strip().lower())
    if env:
        return env, "env"
    return "soft", "default"


ENCODER, ENCODER_SOURCE = _resolve_encoder()
os.environ["BRIDGE_ENCODER"] = ENCODER   # relay 每次启动 ffmpeg 时现读
ENCODER_HW_LABEL = "QSV" if os.name == "nt" else "VAAPI"


def _web_set_encoder(raw):
    """状态页保存编码方式：落盘 + 改环境变量 + 清硬编回退标记 + 重启全部推流。"""
    global ENCODER, ENCODER_SOURCE
    enc = _ENCODER_ALIASES.get(str(raw or "").strip().lower())
    if not enc:
        return {"ok": False, "message": "编码方式只能选 soft（软编）或 hard（硬编）"}
    try:
        os.makedirs(os.path.dirname(os.path.abspath(_ENCODER_FILE)), exist_ok=True)
        tmp = _ENCODER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(enc + "\n")
        os.replace(tmp, _ENCODER_FILE)
    except Exception as e:
        return {"ok": False, "message": f"保存编码方式失败（目录不可写？）: {e}"}
    ENCODER, ENCODER_SOURCE = enc, "saved"
    os.environ["BRIDGE_ENCODER"] = enc
    label = "软编 libx264（CPU）" if enc == "soft" else f"硬编 {ENCODER_HW_LABEL}（核显）"
    print(f"编码方式已切换为 {label}，重启全部推流生效")
    def _restart_all():
        for w in list(workers):
            try:
                w.relay.reset_encoder_fallback()
                w.relay.stop()
                w._next_retry_ts = 0.0
                if logged_in:
                    w.ensure_stream()
            except Exception as e:
                print(f"[{w.label}] 切换编码重启推流失败: {e}")
    threading.Thread(target=_restart_all, daemon=True).start()
    hint = ""
    if enc == "hard" and os.name != "nt" and not os.path.exists(
            os.getenv("BRIDGE_VAAPI_DEVICE", "") or "/dev/dri/renderD128"):
        hint = "；注意：容器内没看到 /dev/dri/renderD128，Docker 需在 compose 里透传 /dev/dri 并重建容器，否则会自动回退软编"
    return {"ok": True, "encoder": enc,
            "message": f"已保存编码方式：{label}，正在重启推流（约几秒中断）{hint}"}


def _warn_port_conflicts():
    """启动时检查 RTSP 端口：被别的程序占用 / MediaMTX 没监听，都打印明确提示（之后会自动降级 MJPEG，不会退出）。"""
    try:
        if relay_mod._port_in_use(RTSP_PORT):
            if not relay_mod._mediamtx_on(RTSP_PORT):
                print(f"⚠ 本机 RTSP 端口 {RTSP_PORT} 已被其它程序占用（不是 MediaMTX）：将自动降级为 MJPEG 模式（仅视频、无音频）。")
                print(f"   处理办法：关闭占用 {RTSP_PORT} 端口的程序；或换端口重启"
                      f"（Windows: run.bat -RtspPort 9554；Docker: docker/.env 设 BRIDGE_RTSP_PORT=9554 后 docker compose up -d --force-recreate）")
        else:
            print(f"⚠ 本机没有检测到 MediaMTX 在监听 RTSP 端口 {RTSP_PORT}：将降级为 MJPEG 模式（仅视频、无音频）。")
            print(f"   可能原因：没装 mediamtx；或 MediaMTX 没启动/启动失败（它还会占用 8888、8889、8892、8000/udp 等端口，被占也会起不来）；"
                  f"或设置了 BRIDGE_RTSP_PORT 但 MediaMTX 配置没跟着改")
    except Exception:
        pass

# ── 全局状态（重登录时会更新）────────────────────────
auth = None
cameras: list = []          # 账号下所有摄像头（queryList 顺序），可能是缓存或刚登录的
workers: list = []          # 本次启用的摄像头运行时（CameraWorker）
login_lock = threading.Lock()
started_at = time.time()
logged_in = False           # 是否已有可用登录态（本地缓存或登录成功）
last_login_error = ""       # 最近一次登录失败原因（给状态页显示）
_last_web_login_ts = 0.0    # 网页登录节流（秒）
_stream_lock = threading.Lock()
_discovery_started = False  # WS-Discovery 线程只起一次（每次 Probe 动态读当前摄像头列表）
_keepalive_started = False  # 保活线程只起一次
_legacy_cache = False       # 当前登录态是否来自旧版单摄像头缓存（只有 1 台）
_logged_out = False         # 用户在状态页点了“退出登录”：清空 token 后不自动重登，等网页重新登录
_no_token_streak = 0        # 连续登录但云端全部下发空 jwtoken 的次数（熔断：避免无限重登空转）
_token_starved = False      # 熔断标志：云端持续不给 token（多为设备离线/分享设备），暂停自动重登
_token_starved_since = 0.0  # 熔断开始时间；到期自动解除并重试一次，不再永久卡死等手动处理
# 熔断自恢复间隔（秒，默认 30 分钟）：设备恢复在线后最迟半小时自动重试；
# 设 BRIDGE_TOKEN_STARVED_RETRY_SEC=0 可关闭自恢复（保持旧行为，手动重新登录才恢复）
try:
    TOKEN_STARVED_RETRY_SEC = max(0, int(os.getenv("BRIDGE_TOKEN_STARVED_RETRY_SEC", "1800")))
except ValueError:
    TOKEN_STARVED_RETRY_SEC = 1800
_cache_lock = threading.Lock()   # token_cache.json 写入/清空互斥
_port_by_mac = {}           # mac_id -> 实际绑定成功的 ONVIF 端口（重登后尽量沿用，地址不变）

# ── token 本地缓存（拿到有效 jwtoken 就落盘，避免反复登录触发风控）──
def _resolve_token_cache():
    """token 缓存文件路径。Docker 单文件挂载时宿主文件不存在会被建成目录
    （Errno 21 Is a directory），此时自动改用运行目录下的备用文件，
    保证缓存能落盘、重启不丢登录态。可用 CMCC_TOKEN_CACHE 指定路径。"""
    path = os.getenv("CMCC_TOKEN_CACHE") or os.path.join(RUN_DIR, "token_cache.json")
    if os.path.isdir(path):
        alt = os.path.join(os.path.dirname(os.path.abspath(path)) or RUN_DIR,
                           "token_cache.local.json")
        print(f"⚠ token 缓存路径 {path} 是目录（Docker 单文件挂载经典坑："
              f"宿主文件不存在时被建成目录），改用 {alt}。"
              "建议删掉宿主上的 token_cache.json 目录后重启容器")
        return alt
    return path


TOKEN_CACHE = _resolve_token_cache()
LOGIN_COOLDOWN = 60          # 两次完整登录之间的最小间隔（秒）

# ── 网页登录凭据加密保存（token 过期/重启后自动重登）──
# 状态页登录成功后，把账号密码加密存到 token 缓存同目录的 cred_web.enc，
# 种子 cred_web.seed 同目录生成（均 0600）。明文不落盘；但种子与密文同目录，
# 这只防随手查看/误传单个文件，不是强安全（与 token_cache.json 同级保护）。
# 退出登录会同时删除这两个文件。设 BRIDGE_SAVE_WEB_CREDS=0 可关闭保存。
SAVE_WEB_CREDS = os.getenv("BRIDGE_SAVE_WEB_CREDS", "1") != "0"
_CRED_DIR = os.path.dirname(os.path.abspath(TOKEN_CACHE)) or RUN_DIR
WEB_CRED_FILE = os.getenv("BRIDGE_WEB_CRED_FILE") or os.path.join(_CRED_DIR, "cred_web.enc")
WEB_CRED_SEED = os.getenv("BRIDGE_WEB_CRED_SEED") or os.path.join(_CRED_DIR, "cred_web.seed")


def _cred_keystream(key, nonce, length):
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hmac.new(key, nonce + struct.pack(">Q", counter), hashlib.sha256).digest())
        counter += 1
    return bytes(out[:length])


def _cred_encrypt(plain, seed, iterations=200000):
    """与 cred_tool.py 相同格式（PBKDF2 + HMAC 流加密 + encrypt-then-MAC）。"""
    salt, nonce = os.urandom(16), os.urandom(16)
    key = hashlib.pbkdf2_hmac("sha256", seed, salt, iterations, dklen=32)
    ct = bytes(a ^ b for a, b in zip(plain, _cred_keystream(key, nonce, len(plain))))
    tag = hmac.new(key, b"TAG" + nonce + ct, hashlib.sha256).digest()
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    return {"v": 1, "iter": iterations, "salt": b64(salt), "nonce": b64(nonce),
            "ct": b64(ct), "tag": b64(tag)}


def _cred_decrypt(obj, seed):
    if obj.get("v") != 1:
        raise ValueError("不支持的凭据格式版本")
    salt = base64.b64decode(obj["salt"])
    nonce = base64.b64decode(obj["nonce"])
    ct = base64.b64decode(obj["ct"])
    tag = base64.b64decode(obj["tag"])
    key = hashlib.pbkdf2_hmac("sha256", seed, salt, int(obj.get("iter", 200000)), dklen=32)
    expect = hmac.new(key, b"TAG" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expect):
        raise ValueError("凭据校验失败")
    return bytes(a ^ b for a, b in zip(ct, _cred_keystream(key, nonce, len(ct))))


def save_web_creds(phone, password):
    """网页登录成功后加密保存账号密码，供 token 过期/重启后自动重登。失败不影响运行。"""
    if not SAVE_WEB_CREDS or not phone or not password:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(WEB_CRED_FILE)), exist_ok=True)
        if os.path.exists(WEB_CRED_SEED):
            with open(WEB_CRED_SEED, "rb") as f:
                seed = f.read()
            if len(seed) < 16:
                seed = os.urandom(32)
                with open(WEB_CRED_SEED, "wb") as f:
                    f.write(seed)
        else:
            seed = os.urandom(32)
            with open(WEB_CRED_SEED, "wb") as f:
                f.write(seed)
        plain = json.dumps({"phone": phone, "password": password},
                           ensure_ascii=False).encode("utf-8")
        tmp = WEB_CRED_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_cred_encrypt(plain, seed), f, ensure_ascii=False, indent=2)
        os.replace(tmp, WEB_CRED_FILE)   # 原子替换，写一半断电不损坏旧文件
        for p in (WEB_CRED_SEED, WEB_CRED_FILE):
            try:
                os.chmod(p, 0o600)
            except Exception:
                pass
        print("账号密码已加密保存到本地（token 过期/重启后可自动重登；退出登录会删除）")
    except Exception as e:
        print(f"加密保存账号密码失败（不影响本次运行，token 过期后需手动重登）: {e}")


def load_web_creds():
    """读取加密保存的网页登录凭据，返回 (phone, password)；无/损坏返回 ("", "")。"""
    try:
        if not (os.path.exists(WEB_CRED_FILE) and os.path.exists(WEB_CRED_SEED)):
            return "", ""
        with open(WEB_CRED_SEED, "rb") as f:
            seed = f.read()
        with open(WEB_CRED_FILE, "r", encoding="utf-8") as f:
            obj = json.load(f)
        c = json.loads(_cred_decrypt(obj, seed).decode("utf-8"))
        return str(c.get("phone") or ""), str(c.get("password") or "")
    except Exception as e:
        print(f"读取加密保存的账号密码失败（忽略，可在状态页重新登录）: {e}")
        return "", ""


def clear_web_creds():
    """退出登录时删除加密保存的凭据，避免之后又自动重登。"""
    for p in (WEB_CRED_FILE, WEB_CRED_SEED):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception as e:
            print(f"删除保存的凭据文件失败 {p}: {e}")


def _maybe_recover_starved():
    """熔断到期自恢复：解除熔断并允许重试一次。返回是否刚解除。
    streak 预置为 2：若本次重试云端仍不下发 token，一次就重新熔断并重新计时，
    不会变成每 20 秒重登一次的空转。手动网页登录不受此影响（perform_login 清零）。"""
    global _token_starved, _token_starved_since, _no_token_streak
    if not _token_starved or TOKEN_STARVED_RETRY_SEC <= 0:
        return False
    if time.time() - _token_starved_since < TOKEN_STARVED_RETRY_SEC:
        return False
    _token_starved = False
    _token_starved_since = 0.0
    _no_token_streak = 2
    print(f"熔断已满 {TOKEN_STARVED_RETRY_SEC // 60} 分钟，自动解除并重试取流/重登一次"
          "（设备恢复在线后可自愈；仍无 token 会重新熔断）")
    return True
RELOGIN_ON_FAIL = 2          # 连续取流失败达到这个次数才考虑重登
fail_streak = 0
last_login_ts = 0.0

TOKEN_ERRORS = (
    "JWT_TOKEN_AUTH_EXPIRE", "JWT_TOKEN_AUTH_ERROR",
    "TOKEN_EXPIRE", "AUTH_EXPIRE", "AUTH_ERROR",
    "5200004", "5200003", "520000", "TOKEN", "未登录",
)


# ── 摄像头选择 ───────────────────────────────────────
def _parse_cam_select(raw):
    """CMCC_CAM_INDEX：空/all/* => 全部；'0' 或 '0,2' => 指定索引（按 queryList 顺序，从 0 开始）。"""
    raw = (raw or "").strip().lower()
    if raw in ("", "all", "*"):
        return None
    idxs = []
    for part in raw.replace(",", " ").split():
        part = part.strip()
        if not part:
            continue
        try:
            idxs.append(int(part))
        except ValueError:
            print(f"⚠ CMCC_CAM_INDEX 里的 '{part}' 不是数字，已忽略")
    return idxs or None


CAM_SELECT = _parse_cam_select(os.getenv("CMCC_CAM_INDEX", "all"))


def select_cameras(cams):
    """按 CMCC_CAM_INDEX 选出要启用的摄像头，返回 [(原索引, CameraInfo), ...]。"""
    if not cams:
        return []
    if CAM_SELECT is None:
        return list(enumerate(cams))
    picked, seen = [], set()
    for i in CAM_SELECT:
        if 0 <= i < len(cams):
            if i not in seen:
                seen.add(i)
                picked.append((i, cams[i]))
        else:
            print(f"⚠ CMCC_CAM_INDEX={i} 超出范围（账号下共 {len(cams)} 台，有效索引 0-{len(cams) - 1}），已忽略")
    if not picked:
        print(f"⚠ CMCC_CAM_INDEX 没有有效索引，已启用全部 {len(cams)} 台摄像头")
        return list(enumerate(cams))
    return picked


def _cam_rtsp_path(index):
    """第 1 台保持 /camera（兼容旧配置），第 2 台起 /camera2、/camera3 ..."""
    return "camera" if index == 0 else f"camera{index + 1}"


def _stable_sort_cameras(cams):
    """固定摄像头顺序，保证 RTSP 路径 / ONVIF 端口与设备的对应关系不随
    云端 queryList 返回顺序变化而错位（Windows 与 Docker 上顺序一致，
    且与 Windows 现有 EasyNVR 通道映射保持相同）。"""
    return sorted(
        cams,
        key=lambda c: (str(getattr(c, "mac_name", "") or ""), str(getattr(c, "mac_id", "") or "")),
        reverse=True,
    )


# ── token 缓存读写（v2：多摄像头；兼容旧版单摄像头缓存）──
def _cache_cameras(d):
    """从缓存 dict 里取出摄像头列表，兼容 v1（顶层单摄像头字段）与 v2（cameras 数组）。"""
    if isinstance(d.get("cameras"), list):
        return [c for c in d["cameras"] if isinstance(c, dict)]
    if d.get("jwtoken") or d.get("mac_id"):
        return [d]
    return []


def save_token_cache():
    """把当前鉴权状态（含全部摄像头的 jwtoken）写入本地文件，重启后可直接复用，避免再次登录。"""
    with _cache_lock:
        _save_token_cache_locked()


def _save_token_cache_locked():
    if not auth or not cameras:
        return
    try:
        old = {}
        if os.path.exists(TOKEN_CACHE):
            try:
                with open(TOKEN_CACHE, "r", encoding="utf-8") as f:
                    old = json.load(f)
            except Exception:
                old = {}
        # 仅 token 模式下 PHONE 为空，用 auth 里的账号兜底；仍为空则沿用旧缓存里的 phone，避免把账号洗掉
        phone_val = PHONE or getattr(auth, "phone", "") or old.get("phone", "") or ""
        data = {
            "version": 2,
            "saved_at": time.time(),
            "phone": phone_val,
            "hjq_token": auth.hjq_token,
            "pass_id": auth.pass_id,
            "video_token": auth.video_token,
            "cameras": [
                {
                    "mac_id": c.mac_id,
                    "mac_name": c.mac_name,
                    "base_url": c.base_url,
                    "jwtoken": c.jwtoken,
                }
                for c in cameras
            ],
        }
        # token 没变就不重复写盘、不刷屏
        if old:
            old_sig = sorted(
                (str(c.get("mac_id") or ""), str(c.get("jwtoken") or ""), str(c.get("base_url") or ""))
                for c in _cache_cameras(old)
            )
            new_sig = sorted(
                (str(c["mac_id"] or ""), str(c["jwtoken"] or ""), str(c["base_url"] or ""))
                for c in data["cameras"]
            )
            if (old.get("hjq_token") == data["hjq_token"]
                    and old.get("video_token") == data["video_token"]
                    and old.get("phone") == data["phone"]
                    and old_sig == new_sig):
                return
        with open(TOKEN_CACHE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"有效 token 已缓存到本地（{len(data['cameras'])} 台摄像头）")
    except Exception as e:
        print(f"token 缓存写入失败（不影响运行）: {e}")


def _clear_token_cache():
    """把本地 token 缓存清空成空对象 {}（保留文件本身：Docker 是单文件挂载，删掉文件会导致容器重启失败）。"""
    try:
        with _cache_lock:
            with open(TOKEN_CACHE, "w", encoding="utf-8") as f:
                f.write("{}\n")
    except Exception as e:
        print(f"清空 token 缓存失败（不影响退出登录）: {e}")


def load_token_cache():
    """读取本地缓存的鉴权状态，返回 (HJQAuth, [CameraInfo, ...])；无效返回 None。"""
    global _legacy_cache
    try:
        if not os.path.exists(TOKEN_CACHE):
            return None
        with open(TOKEN_CACHE, "r", encoding="utf-8") as f:
            d = json.load(f)
        cached_phone = d.get("phone", "")
        # 只有明确提供了账号且与缓存不一致时才作废；账号为空（仅token模式）则沿用缓存账号
        if PHONE and cached_phone != PHONE:
            return None  # 换账号了，缓存作废
        a = HJQAuth(PHONE, PASSWORD)
        a.hjq_token = d.get("hjq_token")
        a.pass_id = d.get("pass_id")
        a.video_token = d.get("video_token")
        is_v2 = isinstance(d.get("cameras"), list)
        cams = [
            CameraInfo(
                mac_id=c.get("mac_id", ""), mac_name=c.get("mac_name", ""),
                base_url=c.get("base_url", ""), jwtoken=c.get("jwtoken", ""),
            )
            for c in _cache_cameras(d)
        ]
        # jwtoken 或 base_url 为空的摄像头视为无效
        cams = [c for c in cams if c.jwtoken and c.base_url]
        if not cams:
            return None
        cams = _stable_sort_cameras(cams)
        age_sec = max(0.0, time.time() - d.get("saved_at", 0))
        if age_sec < 3600:
            age_text = f"{int(age_sec // 60)} 分钟前"
        else:
            age_text = f"{age_sec / 3600:.1f} 小时前"
        print(f"从本地加载缓存 token（{age_text}保存，{len(cams)} 台摄像头）")
        _legacy_cache = not is_v2
        return a, cams
    except Exception:
        return None


# ── 单台摄像头运行时 ────────────────────────────────
class CameraWorker:
    """一台摄像头的全部运行时资源：取流地址、ffmpeg 转发、ONVIF 服务、云台、快照。"""

    def __init__(self, index, cam, ptz, preferred_port=None):
        self.index = index                       # queryList 中的索引（0 开始）
        self.cam = cam
        self.rtsp_path = _cam_rtsp_path(index)
        self.mjpeg_port = MJPEG_BASE_PORT + index
        self.preferred_onvif_port = int(preferred_port or (ONVIF_BASE_PORT + index))
        self.relay = relay_mod.RTSPRelay(RTSP_PORT, self.rtsp_path, self.mjpeg_port)
        self.ptz = ptz
        self.url = None
        self.last_live_ok_ts = 0.0
        self.last_error = ""
        self.onvif = onvif.ONVIFService(
            host_ip=HOST_IP,
            onvif_port=self.preferred_onvif_port,
            rtsp_port=RTSP_PORT,
            rtsp_path=self.rtsp_path,
            snapshot_url=self.snapshot_source,
            ptz_controller=ptz,
            device_id=cam.mac_id,
            device_name=cam.mac_name,
        )
        self.keepalive_fail_streak = 0    # 保活连续失败次数
        self.last_keepalive_code = ""     # 最近一次保活返回码
        self.last_keepalive_ts = 0.0
        self._last_keepalive_log_ts = 0.0  # 保活 OK 汇总日志节流
        self._retry_delay = 5.0           # 监控重启退避（秒，失败翻倍封顶 120）
        self._next_retry_ts = 0.0
        self._monitor_started = False
        self._monitor_lock = threading.Lock()
        self._op_lock = threading.RLock()  # 保证同一台不并发启动多个 ffmpeg（RLock：monitor 持锁调 ensure_stream 不自死锁）
        self._start_lock = threading.Lock()  # 与 stop() 互斥，避免退出登录后又被启动 ffmpeg
        self._stopped = False              # 退出登录 / 程序退出后置 True，监控线程和取流逻辑都退出

    @property
    def label(self):
        name = (self.cam.mac_name if self.cam else "") or "摄像头"
        return f"{name}#{self.index + 1}"

    def stop(self):
        """停止本台转发进程和 ONVIF 服务，并让监控线程退出（退出登录 / 程序退出时使用）。"""
        self._stopped = True
        with self._start_lock:
            try:
                self.relay.stop()
            except Exception:
                pass
        try:
            self.onvif.stop()
        except Exception:
            pass

    def set_cam(self, cam):
        """重新登录后把新的 jwtoken / PTZController 换进来（正在运行的转发不用动）。"""
        self.cam = cam
        self.ptz = PTZController(auth, cam)
        self.onvif.ptz_controller = self.ptz

    def start_relay(self, url):
        with self._start_lock:
            if self._stopped or _logged_out:
                return
            self.url = url
            try:
                self.relay.start(url)
            except Exception as e:
                self.last_error = f"启动转发失败: {e}"[:200]
                print(f"[{self.label}] 启动转发失败: {e}")

    def snapshot_source(self):
        """ONVIF 快照的输入地址：转发正常时用本机 RTSP（每台自己的路径），避免每次抓快照都请求云端取流地址。"""
        try:
            if self.relay.get_mode() == "rtsp" and self.relay.alive():
                return f"rtsp://127.0.0.1:{RTSP_PORT}/{self.rtsp_path}"
        except Exception:
            pass
        return get_live_url_safe(self)

    def ensure_stream(self):
        """确保本台转发在跑：没跑就取流并启动（同一台同一时刻只允许一个线程操作）。"""
        with self._op_lock:
            if self._stopped:
                return False
            if self.relay.alive():
                return True
            if self.url is None:
                print(f"[{self.label}] 尝试建立首次推流...")
            else:
                print(f"[{self.label}] 转发进程退出，重新获取流...")
            new = get_live_url_safe(self)
            if not new or self._stopped:
                return False
            self.start_relay(new)
            if self._stopped:
                return False
            mode = self.relay.get_mode()
            if mode == "rtsp":
                print(f"[{self.label}] RTSP: rtsp://{HOST_IP}:{RTSP_PORT}/{self.rtsp_path}")
            elif self.relay.port_conflict:
                print(f"[{self.label}] ⚠ RTSP 端口 {RTSP_PORT} 被其它程序占用（不是 MediaMTX），已自动降级为 MJPEG 模式: http://{HOST_IP}:{self.mjpeg_port}/stream")
                print(f"[{self.label}]   处理办法：关闭占用 {RTSP_PORT} 端口的程序；或换端口重启（Windows: run.bat -RtspPort 9554，Docker: docker/.env 设 BRIDGE_RTSP_PORT=9554 后 docker compose up -d --force-recreate）")
            else:
                print(f"[{self.label}] MJPEG 模式（未检测到 MediaMTX）: http://{HOST_IP}:{self.mjpeg_port}/stream")
            if mode == "mjpeg" and self.relay.mjpeg_port_busy:
                print(f"[{self.label}] ⚠ MJPEG 端口 {self.mjpeg_port} 也被占用，降级推流可能失败；可设环境变量 BRIDGE_MJPEG_PORT 换一个起始端口")
            print(f"[{self.label}] 转发已启动/重启")
            return self.relay.alive()

    def monitor_loop(self):
        """监控本台推流进程，退出或从未启动时重新取流（含 token 刷新）。"""
        while not self._stopped:
            time.sleep(5)
            if self._stopped:
                return
            try:
                # 本地没有账号密码且 token 已失效：等用户在状态页重新登录，别刷屏重试
                if not logged_in and not (PHONE and PASSWORD):
                    continue
                if self.relay.alive():
                    self._retry_delay = 5.0
                    continue
                if time.time() < self._next_retry_ts:
                    continue  # 退避中，避免云端抖动时高频取流触发风控
                if not self._op_lock.acquire(blocking=False):
                    continue  # 另一个线程正在给这台取流/启动
                try:
                    if not self.relay.alive() and (logged_in or (PHONE and PASSWORD)):
                        if self.relay.last_exit_info:
                            print(f"[{self.label}] 推流中断：{self.relay.last_exit_info}，重新取流")
                        if self.ensure_stream():
                            self._retry_delay = 5.0
                        else:
                            self._next_retry_ts = time.time() + self._retry_delay
                            print(f"[{self.label}] 重启未成功，{self._retry_delay:.0f}s 后再试")
                            self._retry_delay = min(120.0, self._retry_delay * 2)
                finally:
                    self._op_lock.release()
            except Exception as e:
                print(f"[{self.label}] 监控异常: {e}")

    def status(self):
        alive = self.relay.alive()
        mode = self.relay.get_mode()
        ok = bool(logged_in and self.url and alive)
        cam = self.cam
        return {
            "index": self.index,
            "name": getattr(cam, "mac_name", "") or "",
            "mac_id": getattr(cam, "mac_id", "") or "",
            "base_url": getattr(cam, "base_url", "") or "",
            "path": self.rtsp_path,
            "rtsp_port": RTSP_PORT,
            "mjpeg_port": self.mjpeg_port,
            "rtsp_url": f"rtsp://{HOST_IP}:{RTSP_PORT}/{self.rtsp_path}",
            "onvif_port": self.onvif.port,
            "onvif_port_requested": int(getattr(self.onvif, "requested_port", self.preferred_onvif_port)),
            "onvif_port_shifted": bool(getattr(self.onvif, "port_shifted", False)),
            "onvif_url": f"http://{HOST_IP}:{self.onvif.port}/onvif/device_service",
            "webrtc_url": f"http://{HOST_IP}:{WEBRTC_PORT}/{self.rtsp_path}",
            "hls_url": f"http://{HOST_IP}:{HLS_PORT}/{self.rtsp_path}",
            "stream_ok": ok,
            "relay_mode": mode or "",
            "relay_alive": alive,
            "rtsp_port_conflict": bool(getattr(self.relay, "port_conflict", False)),
            "mjpeg_port_busy": bool(getattr(self.relay, "mjpeg_port_busy", False)),
            "last_live_ok_ts": self.last_live_ok_ts,
            "last_error": self.last_error,
            **self.relay.status_info(),
            "last_keepalive_code": str(self.last_keepalive_code),
            "keepalive_fail_streak": self.keepalive_fail_streak,
            "last_keepalive_ts": self.last_keepalive_ts,
            "ptz_dir": self.onvif.ptz_dir,
        }


def _sync_workers():
    """重新登录后，让 workers 与最新摄像头列表完全一致。

    旧版只按 mac_id 更新 jwtoken，已不在账号下 / 设备被替换的旧 worker 会一直留着，
    新设备又按新索引补启，结果出现「账号只有 3 台却跑 4 个 worker」、两个 worker
    抢同一个 RTSP 路径（互相顶掉 ffmpeg、code=224）的问题。这里改为：
      - mac_id 仍在、索引未变：只换 cam 对象（保留 RTSP 路径/ONVIF 端口，地址不变）；
      - 已不在账号下 或 索引变了：停掉旧 worker 并移除，交给 _start_streaming 按新列表重建；
        索引变了必须重建，因为 RTSP 路径和 ONVIF 端口是按 index 分配的。
    """
    if not cameras:
        return
    selected = select_cameras(cameras)
    by_mac = {cam.mac_id: (idx, cam) for idx, cam in selected if cam.mac_id}
    stale = []
    for w in list(workers):
        hit = by_mac.get(w.cam.mac_id)
        if hit is None:
            stale.append(w)
            print(f"⚠ 摄像头 {w.cam.mac_name} ({w.cam.mac_id}) 已不在账号下，停止旧 worker")
        elif hit[0] != w.index:
            stale.append(w)
            print(f"⚠ 摄像头 {w.cam.mac_name} ({w.cam.mac_id}) 索引 {w.index}→{hit[0]}，"
                  f"重建以更新 RTSP 路径 / ONVIF 端口")
        else:
            w.set_cam(hit[1])
    if stale:
        with _stream_lock:
            for w in stale:
                if w in workers:
                    workers.remove(w)
        for w in stale:
            w.stop()
        # 立即按最新列表补启新设备（含索引变化被重建的），避免新摄像头一直空着
        threading.Thread(target=_start_streaming, daemon=True).start()


def do_login(record=True):
    """完整登录一次，刷新所有 token 和摄像头列表。返回是否成功。"""
    global auth, cameras, last_login_ts, fail_streak, logged_in, last_login_error, _legacy_cache, _logged_out
    global _no_token_streak, _token_starved, _token_starved_since
    last_login_error = ""
    if record:
        # 尝试开始就占冷却：失败也记，避免密码错误/云端异常时高频重试触发风控
        last_login_ts = time.time()
    new_auth = HJQAuth(PHONE, PASSWORD)
    if not new_auth.login():
        last_login_error = "登录失败：手机号或密码不对"
        print("登录失败：检查手机号和密码")
        return False
    if not new_auth.get_video_auth():
        last_login_error = "视频鉴权失败"
        print("视频鉴权失败")
        return False
    cams = new_auth.get_cameras()
    if not cams:
        last_login_error = "账号下没找到摄像头"
        print("账号下没找到摄像头")
        return False
    new_cameras = _stable_sort_cameras(cams)
    if not any(c.jwtoken for c in new_cameras) and auth is not None \
            and any(getattr(c, "jwtoken", "") for c in cameras):
        # 强制/自动重登时云端没下发 token，但旧 token 还在手里：保留旧登录态继续推流，
        # 不要用空 token 覆盖掉正在工作的状态（计数熔断逻辑走下面统一处理）
        print("⚠ 本次重登云端未下发 jwtoken，保留旧 token 继续推流")
        _no_token_streak += 1
        if _no_token_streak >= 3 and not _token_starved:
            _token_starved = True
            _token_starved_since = time.time()
            last_login_error = ("云端连续多次未下发取流 token：请检查摄像头是否在线、"
                                "是否为分享设备（需用设备主人账号），或在状态页强制重新登录")
            print(f"⛔ 云端持续不下发 token，已暂停自动重登，"
                  f"{TOKEN_STARVED_RETRY_SEC // 60} 分钟后自动重试（也可状态页强制重新登录）")
        return False
    auth = new_auth
    cameras = new_cameras
    fail_streak = 0
    logged_in = True
    _logged_out = False
    _legacy_cache = False
    _sync_workers()
    if any(c.jwtoken for c in cameras):
        save_token_cache()
        # 拿到有效 token：清掉熔断状态，恢复正常自动重登
        if _no_token_streak or _token_starved:
            print("已拿到有效 jwtoken，恢复自动重登")
        _no_token_streak = 0
        _token_starved = False
        _token_starved_since = 0.0
    else:
        # 账号密码正确、设备列表也有，但云端一台 jwtoken 都不下发。
        # 这通常是设备离线 / 分享设备 / 云端不下发取流权限，重登改变不了结果，
        # 继续重登只会空转刷屏并反复顶掉手机 App —— 达到阈值后熔断。
        _no_token_streak += 1
        print(f"⚠ 云端下发的 jwtoken 为空，本次登录取不到流（连续第 {_no_token_streak} 次）")
        if _no_token_streak >= 3 and not _token_starved:
            _token_starved = True
            _token_starved_since = time.time()
            last_login_error = ("云端连续多次未下发取流 token：请检查摄像头是否在线、"
                                "是否为分享设备（需用设备主人账号），或在状态页强制重新登录")
            print("⛔ 云端持续不下发 token，已暂停自动重登（避免空转和频繁顶掉手机 App）。"
                  f"请检查设备在线状态 / 是否分享设备；{TOKEN_STARVED_RETRY_SEC // 60} 分钟后"
                  "会自动重试，也可点状态页强制重新登录立即恢复。")
    return True


def is_token_error(resp_text):
    """判断云端返回是否是 token 过期类错误。"""
    if not resp_text:
        return False
    text = str(resp_text)
    return any(e in text for e in TOKEN_ERRORS)


def _raw_live_request(cam):
    """底层取流请求，返回 (url, 错误文本)。不打印，交由上层判断。"""
    api_url = cam.base_url + "/dcs/device/getLiveAddress"
    params = auth.camera_signed_params(cam, api_url, requestTime=str(int(time.time() * 1000)))
    try:
        r = stream_mod.requests.get(api_url, params=params, headers=auth.camera_headers(cam), timeout=15)
        data = r.json()
        if "data" in data and "flv" in data["data"]:
            return data["data"]["flv"], None
        return None, r.text
    except Exception as e:
        return None, str(e)


def get_live_url_safe(worker, max_retry=6):
    """取某台摄像头的流地址。仅在确认 token 错误、且距上次登录超过冷却时间时才重登，避免高频登录触发风控。"""
    global fail_streak, last_login_ts, logged_in, last_login_error, _no_token_streak
    # 云端持续不下发 token 时不再重登空转；熔断到期则自动解除重试一次（设备恢复可自愈）
    if _token_starved and not _maybe_recover_starved():
        worker.last_error = "云端未下发取流 token（设备离线/分享设备？），已暂停自动重登"
        return None
    for attempt in range(1, max_retry + 1):
        if worker._stopped or _logged_out:
            return None  # 已退出登录 / 这台已停用，别再取流重试
        cam = worker.cam  # 重登后 worker.cam 会换成新的，每次重新取
        result, err = _raw_live_request(cam)
        if result:
            fail_streak = 0
            _no_token_streak = 0   # 取流成功说明 token 有效，清掉熔断计数
            worker.last_live_ok_ts = time.time()
            worker.last_error = ""
            save_token_cache()  # 取流成功说明这套 token 有效，刷新缓存
            return result
        worker.last_error = str(err)[:200]
        print(f"[{worker.label}] 取流失败(第{attempt}/{max_retry}次): {str(err)[:100]}")
        fail_streak += 1

        region_err = is_region_error(err)
        if not is_token_error(err) and not region_err:
            # 非 token/区域类错误（网络/云端临时抖动），指数退避重试，不重登
            time.sleep(backoff_delay(attempt))
            continue
        if region_err:
            # 5100006：设备不在当前区域/base_url 失效。旧缓存重试永远好不了，
            # 必须重新登录刷新设备列表与 base_url（走下面与 token 错误相同的重登路径，
            # 同样受失败阈值+冷却约束，防风控）。
            print(f"[{worker.label}] 区域错误 5100006：需重新登录刷新设备区域地址")

        # 没有账号密码（例如只在网页登录过、拿到的是 token 缓存）时无法自动重登：提示去状态页重新登录
        if not (PHONE and PASSWORD):
            logged_in = False
            last_login_error = ("设备区域地址失效（5100006），请在状态页重新登录刷新"
                                if region_err else "Token 已失效，请在状态页重新输入账号密码登录")
            print("本地没有账号密码无法自动重登：请在状态页重新登录")
            return None

        # 熔断：本轮重登后云端仍不下发 token，停止继续重登
        if _token_starved:
            worker.last_error = "云端未下发取流 token（设备离线/分享设备？），已暂停自动重登"
            print(f"[{worker.label}] 云端持续无 token，停止重登空转")
            return None

        # token 类错误：达到失败阈值 + 过了冷却期，才重登一次
        if fail_streak < RELOGIN_ON_FAIL:
            print(f"token/区域错误，累计 {fail_streak} 次，暂不重登（避免高频登录）")
            time.sleep(backoff_delay(attempt, base=5))
            continue
        elapsed = time.time() - last_login_ts
        if elapsed < LOGIN_COOLDOWN:
            print(f"登录冷却中，距上次登录仅 {elapsed:.0f}s（需 {LOGIN_COOLDOWN}s），等待...")
            time.sleep(min(LOGIN_COOLDOWN - elapsed + 2, 30))
            continue

        with login_lock:
            # 双重检查，避免并发线程重复登录
            if time.time() - last_login_ts < LOGIN_COOLDOWN:
                time.sleep(2)
                continue
            print("冷却结束，重新登录以刷新 Token...")
            if do_login():
                print("重新登录成功，已刷新 Token")
                # 账号下可能新增了摄像头：后台补启新增的，已有摄像头继续跑
                threading.Thread(target=_start_streaming, daemon=True).start()
            else:
                print("重新登录失败")
        time.sleep(backoff_delay(attempt, base=5))
    return None


def perform_login(phone, password, record=True, save=False):
    """用指定账号密码登录（启动流程与状态网页登录共用）；失败时恢复原账号。
    save=True（状态页登录）时成功后加密保存凭据，token 过期/重启后可自动重登；
    成功后 PHONE/PASSWORD 保留在内存，取流/保活发现 token 过期会直接自动重登。"""
    global PHONE, PASSWORD, _no_token_streak, _token_starved, _token_starved_since
    old_phone, old_pass = PHONE, PASSWORD
    PHONE, PASSWORD = phone, password
    # 用户主动（网页）登录：清掉熔断，给一次全新机会；若本次云端仍不给 token，do_login 会重新计数
    _no_token_streak = 0
    _token_starved = False
    _token_starved_since = 0.0
    if do_login(record=record):
        if save:
            save_web_creds(phone, password)
        return True
    PHONE, PASSWORD = old_phone, old_pass
    return False


def keepalive_loop():
    """保活：依次给每台摄像头续期。按返回码分类：成功清零失败计数（OK 日志
    5 分钟汇总一条，不刷满日志）；失败记录+计数，连续 3 次或 token 类错误
    才触发重登（受登录冷却约束）。请求本身带超时，不会卡死本线程。"""
    global logged_in, last_login_error
    while True:
        time.sleep(20)
        if _token_starved:
            if not _maybe_recover_starved():
                continue
            # 熔断到期：有保存的账号密码就自动重登一次；没有就亮出登录卡等手动强制重登
            if PHONE and PASSWORD and not _logged_out:
                if time.time() - last_login_ts >= LOGIN_COOLDOWN:
                    print("熔断到期，自动重新登录...")
                    with login_lock:
                        if do_login() and not _token_starved:
                            print("熔断自恢复：重新登录成功")
                            threading.Thread(target=_start_streaming, daemon=True).start()
                        else:
                            print("熔断自恢复：重新登录未拿到 token，等待下次自动重试或手动强制重登")
                continue
            if not (PHONE and PASSWORD):
                logged_in = False
                last_login_error = "云端此前未下发取流 token 且本地没有保存账号密码，请在状态页强制重新登录"
            continue
        try:
            if not logged_in and not (PHONE and PASSWORD):
                continue
            if auth is None or not workers:
                continue
            need_relogin = False
            for w in list(workers):
                cam = w.cam
                resp = keep_alive(auth, cam)
                ok, code, msg = classify_keepalive(resp)
                w.last_keepalive_code = code
                w.last_keepalive_ts = time.time()
                if ok:
                    w.keepalive_fail_streak = 0
                    if time.time() - w._last_keepalive_log_ts >= 300:
                        w._last_keepalive_log_ts = time.time()
                        print(f"[{w.label}] 保活 OK（5 分钟汇总，返回码 {code}）")
                    continue
                w.keepalive_fail_streak += 1
                print(f"[{w.label}] 保活失败（连续 {w.keepalive_fail_streak} 次，"
                      f"返回码 {code} {msg}）")
                if is_token_error(str(resp)) or is_region_error(str(resp)):
                    need_relogin = True
                    break
                if w.keepalive_fail_streak >= 3:
                    print(f"[{w.label}] 保活连续失败 3 次，触发重新登录刷新")
                    need_relogin = True
                    break
            if not need_relogin:
                continue
            if not (PHONE and PASSWORD):
                logged_in = False
                last_login_error = "Token/区域地址已失效，请在状态页重新输入账号密码登录"
                print("保活发现登录态失效：本地没有账号密码，请在状态页重新登录")
            elif time.time() - last_login_ts < LOGIN_COOLDOWN:
                print(f"保活需重登但在登录冷却中（距上次 {time.time() - last_login_ts:.0f}s），稍后再试")
            else:
                print("保活触发重新登录...")
                with login_lock:
                    if time.time() - last_login_ts >= LOGIN_COOLDOWN and do_login():
                        print("重新登录成功")
                        for w in list(workers):
                            w.keepalive_fail_streak = 0
                        threading.Thread(target=_start_streaming, daemon=True).start()
        except Exception as e:
            print(f"保活异常: {e}")


def _start_streaming():
    """登录态就绪后启动所有已选摄像头（取流/转发/ONVIF/后台线程）。
    可重复调用（例如旧版缓存升级后重新登录、账号下新增摄像头、退出登录后重新登录）：只补启还没启动的摄像头。"""
    global _discovery_started, _keepalive_started
    with _stream_lock:
        if _logged_out or not logged_in or auth is None:
            print("尚未登录，跳过启动摄像头")
            return
        selected = select_cameras(cameras)
        if not selected:
            print("没有可用的摄像头")
            return
        have = {w.cam.mac_id for w in workers}
        new_workers = []
        for idx, c in selected:
            if c.mac_id in have:
                continue
            # 同一台摄像头重登后尽量沿用上次的 ONVIF 端口，保证 EasyNVR 里配置的地址不变
            w = CameraWorker(idx, c, PTZController(auth, c), preferred_port=_port_by_mac.get(c.mac_id))
            workers.append(w)
            new_workers.append(w)
            have.add(c.mac_id)
        start_discovery = DISCOVERY_ENABLED and not _discovery_started
        if start_discovery:
            _discovery_started = True
        start_keepalive = not _keepalive_started
        if start_keepalive:
            _keepalive_started = True
        if not new_workers and not start_discovery and not start_keepalive:
            return

    if new_workers:
        print(f"共启用 {len(workers)} 台摄像头: " +
              ", ".join(f"[{w.index}] {w.cam.mac_name} ({w.cam.mac_id})" for w in workers))

        # 1) ONVIF：每台一个端口，先全部发起绑定，再逐个等就绪（绑定很快，端口按顺序分配互不冲突）
        for w in new_workers:
            threading.Thread(target=w.onvif.start_onvif_server, daemon=True).start()
        for w in new_workers:
            w.onvif.ready.wait(timeout=5)
            if w.onvif.bind_error:
                print(f"[{w.label}] ONVIF 启动失败: {w.onvif.bind_error}")
            else:
                _port_by_mac[w.cam.mac_id] = w.onvif.port
                if w.onvif.port_shifted:
                    print(f"⚠ [{w.label}] ONVIF 端口 {w.onvif.requested_port} 被其它程序占用，已自动改用 {w.onvif.port}"
                          f"（EasyNVR 里请按状态页卡片显示的新端口填写；想换起始端口可设环境变量 BRIDGE_ONVIF_PORT=9090）")
                print(f"[{w.label}] ONVIF: http://{HOST_IP}:{w.onvif.port}/onvif/device_service")

        # 2) 每台各自一个线程去取流并启动转发（并行，某台慢/失败不拖住其它摄像头）
        for w in new_workers:
            threading.Thread(target=w.ensure_stream, daemon=True).start()

        # 3) 每台一个监控线程
        for w in new_workers:
            with w._monitor_lock:
                if not w._monitor_started:
                    w._monitor_started = True
                    threading.Thread(target=w.monitor_loop, daemon=True).start()

    # WS-Discovery：一个发现线程同时应答所有摄像头（每次 Probe 时动态读取当前列表，后续补启的摄像头也能被发现）
    if start_discovery:
        try:
            def _devices():
                return [
                    {"uuid": w.onvif.urn, "scopes": w.onvif.scopes, "host": HOST_IP, "port": w.onvif.port}
                    for w in list(workers) if not w.onvif.bind_error
                ]
            # 等第一台绑定完成后再起发现线程会拖慢启动日志，这里直接起，Probe 到来时端口已就绪
            threading.Thread(
                target=onvif.discovery_run_multi, args=(_devices,), daemon=True
            ).start()
        except Exception as e:
            print(f"ONVIF 发现服务启动失败（不影响 RTSP）: {e}")
    if start_keepalive:
        threading.Thread(target=keepalive_loop, daemon=True).start()


print("启动桥接...")
print(f"本机 IP: {HOST_IP}")
_warn_port_conflicts()
if not (PHONE and PASSWORD):
    # 环境变量没给账号密码时，读状态页登录时加密保存的凭据：
    # token 缓存有效就先用缓存（不登录防风控），过期后靠这份凭据自动重登
    _saved_phone, _saved_pass = load_web_creds()
    if _saved_phone and _saved_pass:
        PHONE, PASSWORD = _saved_phone, _saved_pass
        print("已读取本地加密保存的账号密码（token 过期时可自动重登）")
_cached = load_token_cache()
if _cached:
    # 直接用缓存的 token，不登录、不触发风控
    auth, cameras = _cached
    logged_in = True
    # 不更新 last_login_ts：缓存有效则直接取流；若缓存失效可立即重登，不必干等冷却
    _sel = select_cameras(cameras)
    print("已选摄像头: " + ", ".join(f"[{i}] {c.mac_name} ({c.mac_id})" for i, c in _sel))
    if _legacy_cache and CAM_SELECT is None:
        # 旧版缓存只含 1 台摄像头：先照常启动这一台；想启用账号下全部摄像头需要重新登录一次
        if PHONE and PASSWORD:
            print("检测到旧版单摄像头缓存：用账号密码重新登录一次，以获取账号下全部摄像头...")
            if perform_login(PHONE, PASSWORD):
                _sel = select_cameras(cameras)
                print("已选摄像头: " + ", ".join(f"[{i}] {c.mac_name} ({c.mac_id})" for i, c in _sel))
            else:
                print(f"重新登录失败：{last_login_error}（仍使用旧缓存的第 1 台，可在状态页重新登录）")
        else:
            print("检测到旧版单摄像头缓存（只有 1 台）：先启动这 1 台；"
                  "要启用账号下全部摄像头，请打开状态页重新登录一次")
elif PHONE and PASSWORD:
    print("登录和家亲...")
    if perform_login(PHONE, PASSWORD):
        _sel = select_cameras(cameras)
        print("已选摄像头: " + ", ".join(f"[{i}] {c.mac_name} ({c.mac_id})" for i, c in _sel))
    else:
        print(f"自动登录失败：{last_login_error}（可打开状态页手动登录）")
else:
    print("本地没有可用的 token 缓存，也未提供账号密码：等待在状态页登录")


# ── 状态网页（http://<本机IP>:9080/）──────────────────
WEB_PORT = int(os.getenv("BRIDGE_WEB_PORT", "9080"))
WEB_ENABLED = os.getenv("BRIDGE_WEB_DISABLE") != "1"


def _mask_phone(p):
    p = str(p or "")
    if len(p) >= 7:
        return p[:3] + "****" + p[-4:]
    return p or "-"


def _token_info():
    info = {"valid": False, "phone": "-", "saved_at": 0, "saved_time": "-",
            "age_text": "-", "video_token_len": 0, "camera_count": 0, "cameras": []}
    # 内存里有登录态时以内存为准：缓存文件写失败（目录坑）不代表 token 无效，
    # 以前只读文件会误报「缓存无效/缺失、video_token 空」
    if logged_in and auth is not None and cameras:
        cam_list = [{
            "name": getattr(c, "mac_name", "") or "-",
            "mac_id": getattr(c, "mac_id", "") or "",
            "jwtoken_len": len(getattr(c, "jwtoken", "") or ""),
            "jwtoken_head": "",
            "valid": bool(getattr(c, "jwtoken", "")) and bool(getattr(c, "base_url", "")),
        } for c in cameras]
        info.update({
            "valid": any(c["valid"] for c in cam_list),
            "phone": _mask_phone(PHONE or getattr(auth, "phone", "")),
            "video_token_len": len(getattr(auth, "video_token", "") or ""),
            "camera_count": len(cam_list),
            "cameras": cam_list,
            "cache_file": TOKEN_CACHE,
            "cache_writable": os.access(os.path.dirname(TOKEN_CACHE) or ".", os.W_OK),
        })
        return info
    try:
        if not os.path.exists(TOKEN_CACHE) or os.path.isdir(TOKEN_CACHE):
            return info
        with open(TOKEN_CACHE, "r", encoding="utf-8") as f:
            d = json.load(f)
        saved = float(d.get("saved_at") or 0)
        age = max(0.0, time.time() - saved) if saved else 0
        vt = str(d.get("video_token") or "")
        cam_list = []
        for c in _cache_cameras(d):
            jwt = str(c.get("jwtoken") or "")
            cam_list.append({
                "name": c.get("mac_name") or "-",
                "mac_id": c.get("mac_id") or "-",
                "jwtoken_len": len(jwt),
                "jwtoken_head": (jwt[:8] + "...") if jwt else "",
                "valid": bool(jwt) and bool(c.get("base_url")),
            })
        info.update({
            "valid": any(c["valid"] for c in cam_list),
            "phone": _mask_phone(d.get("phone")),
            "saved_at": saved,
            "saved_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(saved)) if saved else "-",
            "age_text": (f"{int(age // 60)} 分钟前" if age < 3600 else f"{age / 3600:.1f} 小时前") if saved else "-",
            "video_token_len": len(vt),
            "camera_count": len(cam_list),
            "cameras": cam_list,
        })
    except Exception as e:
        info["error"] = str(e)
    return info


def _needs_upgrade_login():
    """旧版单摄像头缓存且想启用全部摄像头：需要重新登录一次才能拿到账号下全部摄像头。"""
    return bool(_legacy_cache and logged_in and CAM_SELECT is None)


def _web_state():
    if logged_in and cameras and not workers: print("状态检查发现已登录但无 worker，补启动推流"); threading.Thread(target=_start_streaming, daemon=True).start()
    cams = [w.status() for w in workers]
    ready = bool(logged_in and auth is not None and bool(cameras))
    upgrade = _needs_upgrade_login()
    login_error = last_login_error
    if upgrade and not login_error:
        login_error = "检测到旧版单摄像头缓存（只启用了 1 台）；请输入账号密码登录一次，以启用账号下全部摄像头"
    warnings = []
    if _token_starved:
        _remain = max(0, TOKEN_STARVED_RETRY_SEC - int(time.time() - _token_starved_since)) \
            if TOKEN_STARVED_RETRY_SEC > 0 else 0
        _auto = f"约 {_remain // 60 + 1} 分钟后会自动重试" if _remain else "可手动强制重新登录"
        warnings.append("云端连续多次未下发取流 token，已暂停自动重登。常见原因：摄像头离线、或该设备是分享设备"
                        f"（需用设备主人账号登录）。请在手机 App 确认设备在线 / 账号归属；{_auto}，"
                        "也可直接在下方输入账号密码强制重新登录（不用先退出）")
    if cams:
        if any(c.get("rtsp_port_conflict") for c in cams):
            warnings.append(f"RTSP 端口 {RTSP_PORT} 被其它程序占用（不是 MediaMTX），已降级为 MJPEG 模式（仅视频、无音频）；"
                            f"可关闭占用程序，或设置 BRIDGE_RTSP_PORT 换端口后重启")
        elif all(c.get("relay_mode") == "mjpeg" for c in cams):
            warnings.append(f"未检测到 MediaMTX（RTSP 端口 {RTSP_PORT} 没有监听），当前为 MJPEG 模式（仅视频、无音频）；"
                            f"请确认 MediaMTX 已启动、端口未被其它程序占用")
        for c in cams:
            if c.get("onvif_port_shifted"):
                warnings.append(f"ONVIF 端口 {c['onvif_port_requested']} 被其它程序占用，第 {c['index'] + 1} 台「{c['name']}」已自动改用 "
                                f"{c['onvif_port']}（EasyNVR 请按卡片显示的新端口填写）；想换起始端口可设 BRIDGE_ONVIF_PORT")
            if c.get("encoder_fallback"):
                warnings.append(f"第 {c['index'] + 1} 台「{c['name']}」{c['encoder_fallback']}"
                                "（排查核显/驱动/Docker /dev/dri 透传后，在基本信息里重新保存硬编可重试）")
            if c.get("mjpeg_port_busy"):
                warnings.append(f"MJPEG 降级端口 {c.get('mjpeg_port')} 被占用，降级推流可能失败；可设 BRIDGE_MJPEG_PORT 换一个起始端口")
    return {
        "ok": ready and bool(cams) and all(c["stream_ok"] for c in cams),
        "logged_in": ready,
        "need_login": (not ready) or upgrade,
        "upgrade_login": upgrade,
        "login_error": login_error,
        "host_ip": HOST_IP,
        "host_ip_source": HOST_IP_SOURCE,
        "host_ip_candidates": host_ip_candidates(),
        "encoder": ENCODER,
        "encoder_source": ENCODER_SOURCE,
        "encoder_hw_label": ENCODER_HW_LABEL,
        "encoder_hw_device_ok": (None if os.name == "nt" else os.path.exists(
            os.getenv("BRIDGE_VAAPI_DEVICE", "") or "/dev/dri/renderD128")),
        "rtsp_port": RTSP_PORT,
        "warnings": warnings,
        "uptime": max(0.0, time.time() - started_at),
        "camera_count": len(cams),
        "cameras": cams,
        "token": _token_info(),
    }


def _streaming_ok():
    return bool(workers) and all(w.relay.alive() for w in workers)


def _web_login(phone, password):
    """状态网页提交的登录（强制重登）：只要用户提交账号密码就真的重新登录换新 token，
    不再因 logged_in=True 直接返回——旧 token 可能已过期但标志还没清，那样输对密码也换不掉。
    唯一例外：刚登录完且推流正常、还在 60 秒冷却内时不重复登录防风控。
    登录成功把 token 写入本地缓存、账号密码加密保存，并启动所有已选摄像头的推流/ONVIF。"""
    global last_login_error, _last_web_login_ts
    phone = str(phone or "").strip()
    password = str(password or "")
    if not phone or not password:
        return {"ok": False, "message": "请输入和家亲手机号和密码"}
    if not (phone.isdigit() and 6 <= len(phone) <= 15):
        return {"ok": False, "message": "手机号格式不正确"}
    now = time.time()
    if now - _last_web_login_ts < 5:
        return {"ok": False, "message": "操作太频繁，请 5 秒后再试"}
    _last_web_login_ts = now
    with login_lock:
        if logged_in and auth is not None and cameras and _streaming_ok() \
                and time.time() - last_login_ts < LOGIN_COOLDOWN:
            wait = int(LOGIN_COOLDOWN - (time.time() - last_login_ts)) + 1
            return {"ok": True, "message": f"已登录且推流正常，登录冷却中（{wait} 秒后可强制重新登录）"}
        print("状态页提交登录请求，强制重新登录和家亲...")
        if not perform_login(phone, password, save=True):
            return {"ok": False, "message": last_login_error or "登录失败，请检查账号密码"}
    sel = select_cameras(cameras)
    print(f"网页登录成功，账号下共 {len(cameras)} 台摄像头，启用 {len(sel)} 台")
    # 取流/启动转发可能要几秒到几十秒，放后台线程，避免网页请求一直等
    threading.Thread(target=_start_streaming, daemon=True).start()
    return {"ok": True, "message": f"登录成功，已启用 {len(sel)} 台摄像头，token 已保存到本地，正在后台启动取流和推流"}


_last_web_logout_ts = 0.0


def _web_logout():
    """状态页“退出登录 / 清空 token”：停止所有摄像头推流和 ONVIF，清空内存登录态，并把本地缓存写成空对象 {}。
    文件本身保留（Docker 是单文件挂载，删文件会让容器重启失败）；清空后不会自动用保存的账号重登，
    等用户在状态页重新输入账号密码登录，登录时重新拉取摄像头列表（新增的摄像头就会被一起启用）。"""
    global auth, cameras, logged_in, last_login_error, fail_streak, _legacy_cache
    global _logged_out, _last_web_logout_ts, PHONE, PASSWORD
    global _no_token_streak, _token_starved, _token_starved_since
    now = time.time()
    if now - _last_web_logout_ts < 2:
        return {"ok": False, "message": "操作太频繁，请 2 秒后再试"}
    _last_web_logout_ts = now
    with login_lock:
        _logged_out = True
        logged_in = False
        auth = None
        cameras = []
        last_login_error = ""
        fail_streak = 0
        _legacy_cache = False
        _no_token_streak = 0
        _token_starved = False
        _token_starved_since = 0.0
        PHONE, PASSWORD = "", ""   # 内存凭据也清掉，退出后绝不自动重登（重启按环境变量/保存文件重新加载）
        clear_web_creds()
        with _stream_lock:
            old = list(workers)
            workers.clear()
        for w in old:
            w.stop()
        _clear_token_cache()
    if old:
        print(f"状态页退出登录：已停止 {len(old)} 台摄像头推流和 ONVIF，并清空本地 token 缓存")
    else:
        print("状态页退出登录：已清空本地 token 缓存")
    return {"ok": True, "message": "已退出登录并清空本地 token（无需删除 token_cache.json）。请重新输入账号密码登录，桥接会按最新摄像头列表重新启用"}


if WEB_ENABLED:
    WEB_AUTH = WebAuth(
        password_file=os.getenv("BRIDGE_WEB_PASSWORD_FILE") or os.path.join(RUN_DIR, "web_password.txt"),
        session_hours=os.getenv("BRIDGE_WEB_SESSION_HOURS", "12"),
        enabled=os.getenv("BRIDGE_WEB_AUTH", "1") != "0",
    )
    try:
        start_web_server_thread(
            "0.0.0.0", WEB_PORT, _web_state, lambda: list(LOG_LINES),
            display_host=HOST_IP, login_handler=_web_login, logout_handler=_web_logout,
            host_ip_handler=_web_set_host_ip, encoder_handler=_web_set_encoder,
            web_auth=WEB_AUTH,
        )
        if WEB_AUTH.enabled:
            print(f"{_AUTH_NOTICE_TAG} 账号: {WEB_AUTH.user}（密码来源: {WEB_AUTH.password_source}）")
            if WEB_AUTH.generated_password:
                print(f"{_AUTH_NOTICE_TAG} 首次登录密码: {WEB_AUTH.generated_password}")
            else:
                print(f"{_AUTH_NOTICE_TAG} 密码: 已在 .env / 密码文件中设置（不打印明文）")
    except Exception as e:
        print(f"状态页启动失败（不影响桥接）: {e}")


if logged_in and auth is not None and cameras:
    _start_streaming()
elif not WEB_ENABLED:
    print("状态页已禁用（BRIDGE_WEB_DISABLE=1），且本地没有可用 token / 登录失败，退出")
    sys.exit(1)
else:
    print(f"尚未登录：请浏览器打开状态页 http://{HOST_IP}:{WEB_PORT}/ 输入和家亲手机号和密码（登录一次后 token 会保存到本地）")

print("桥接已启动，Ctrl+C 退出")
try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    for _w in workers:
        try:
            _w.stop()
        except Exception:
            pass
    print("已停止")
