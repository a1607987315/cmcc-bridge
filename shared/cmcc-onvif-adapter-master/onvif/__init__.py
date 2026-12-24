"""ONVIF Adapter for CMCC V31S

每台摄像头对应一个 ONVIFService 实例：独立的 ONVIF 端口、RTSP 路径、设备 UUID、
云台状态机、快照缓存。同一个进程里可以同时运行多个实例（一个桥接管理多台摄像头）。
"""

import logging, os, subprocess, threading, time, urllib.parse, uuid, xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
log = logging.getLogger("onvif")

from onvif.discovery import run as discovery_run, run_multi as discovery_run_multi  # noqa: F401

DEVICE_NAME = "CMCC-V31S"
MANUFACTURER = "CMCC"
MODEL = "V31S"
DEFAULT_RTSP_PORT = 8554
BASE_SCOPES = ["onvif://www.onvif.org/type/video_encoder",
               "onvif://www.onvif.org/type/audio_encoder",
               "onvif://www.onvif.org/type/ptz",
               "onvif://www.onvif.org/type/audio_output",
               "onvif://www.onvif.org/Profile/Streaming"]
PROFILE_TOKEN = "main"
VIDEO_SRC_TOKEN = "vs"
VIDEO_ENC_TOKEN = "ve"
PTZ_NODE_TOKEN = "ptz"
PTZ_CONFIG_TOKEN = "ptzcfg"
AUDIO_SRC_TOKEN = "as"
AUDIO_ENC_TOKEN = "ae"
AUDIO_OUTPUT_TOKEN = "spk"

PTZ_MIN_MOVE = 0.40       # 单次点击至少转 0.4 秒，确保有点击反馈
PTZ_STOP_GRACE = 0.15     # Stop 需要持续 0.15 秒才生效，避免长按时夹在两次 Move 之间的 Stop 把动作打断
PTZ_IDLE_TIMEOUT = 1.0    # 超过 1 秒没收到新的 ContinuousMove 就自动停

# 快照缓存有效期（秒）：只有 /snapshot.jpg 被请求时才抓帧，TTL 内复用缓存；0 表示每次请求都抓
SNAPSHOT_TTL = float(os.getenv("BRIDGE_SNAPSHOT_TTL", "10"))


def _ffmpeg_bin():
    return os.getenv("BRIDGE_FFMPEG") or "ffmpeg"


def soap_response(body):
    return ('<?xml version="1.0" encoding="utf-8"?>'
            '<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope"'
            ' xmlns:tds="http://www.onvif.org/ver10/device/wsdl"'
            ' xmlns:trt="http://www.onvif.org/ver10/media/wsdl"'
            ' xmlns:tr2="http://www.onvif.org/ver20/media/wsdl"'
            ' xmlns:tdio="http://www.onvif.org/ver10/deviceIO/wsdl"'
            ' xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl"'
            ' xmlns:tt="http://www.onvif.org/ver10/schema">'
            f'<SOAP-ENV:Body>{body}</SOAP-ENV:Body>'
            '</SOAP-ENV:Envelope>').encode()


class _ONVIFServer(ThreadingHTTPServer):
    """每台摄像头一个 HTTP 服务；Windows 上必须关掉 SO_REUSEADDR 才能正确检测端口占用。"""
    daemon_threads = True
    allow_reuse_address = (os.name != "nt")


class ONVIFHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        svc = self.server.service
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8", errors="ignore")
        action = (self.headers.get("SOAPAction") or "").strip().strip('"')
        op = action.split("/")[-1] if action else ""
        if not op:
            # 有些客户端（如 EasyNVR）不带 SOAPAction，或把它放在 Content-Type 的 action= 参数里
            ct = self.headers.get("Content-Type", "")
            if "action=" in ct:
                op = ct.split("action=")[-1].strip().strip('"').strip("'").split("/")[-1].strip('"').strip("'")
        if not op:
            # 最后兜底：从 SOAP Body 的第一个子元素解析操作名
            try:
                root = ET.fromstring(body)
                for elem in root.iter():
                    if elem.tag.split("}")[-1] == "Body":
                        for child in list(elem):
                            op = child.tag.split("}")[-1]
                            break
                        break
            except Exception:
                pass
        print(f"[ONVIF {svc.short_label}] {op}")
        resp = svc.handle(op, body)
        self.send_response(200)
        self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
        self.send_header("Content-Length", len(resp))
        self.end_headers()
        self.wfile.write(resp)

    def do_GET(self):
        svc = self.server.service
        if self.path.split("?", 1)[0] == "/snapshot.jpg":
            data = svc.refresh_snapshot()
            if data:
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", len(data))
                self.end_headers()
                self.wfile.write(data)
                return
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.end_headers()
        self.wfile.write(b"<Envelope/>")


class ONVIFService:
    """一台摄像头的 ONVIF 设备模拟。"""

    def __init__(self, host_ip, onvif_port=8089, rtsp_port=DEFAULT_RTSP_PORT,
                 rtsp_path="camera", snapshot_url=None, ptz_controller=None,
                 device_id="", device_name=DEVICE_NAME,
                 manufacturer=MANUFACTURER, model=MODEL,
                 max_port_tries=30, snapshot_ttl=None):
        self.host_ip = host_ip
        self.rtsp_port = int(rtsp_port)
        self.rtsp_path = str(rtsp_path or "camera").strip("/") or "camera"
        self.preferred_port = int(onvif_port)
        self.requested_port = int(onvif_port)   # 希望用的端口（preferred_port 的别名，方便日志/状态页说明端口被占）
        self.port = int(onvif_port)
        self.port_shifted = False               # True：希望用的端口被占用，已自动顺延到别的端口
        self.max_port_tries = int(max_port_tries)
        self.device_name = device_name or DEVICE_NAME
        self.manufacturer = manufacturer or MANUFACTURER
        self.model = model or MODEL
        # 同一台摄像头重启后 UUID 不变（序列号稳定），不同摄像头 UUID 不同
        if device_id:
            self.device_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, "cmcc-onvif:" + str(device_id)))
        else:
            self.device_uuid = str(uuid.uuid4())
        self.urn = f"urn:uuid:{self.device_uuid}"
        self.scopes = list(BASE_SCOPES)
        if self.device_name:
            self.scopes.append("onvif://www.onvif.org/name/" +
                               urllib.parse.quote(str(self.device_name), safe=""))

        self.stream_url = None
        self.snapshot_url = snapshot_url  # 静态 URL 字符串，或返回 URL 的可调用对象
        self.snapshot_ttl = SNAPSHOT_TTL if snapshot_ttl is None else float(snapshot_ttl)
        self._snapshot_cache = b""
        self._snapshot_cache_ts = 0.0
        self._snapshot_lock = threading.Lock()
        self._snapshot_fetch_lock = threading.Lock()

        self.ptz_controller = ptz_controller
        # 云台状态机：合并 EasyNVR 连发的多条 ContinuousMove，避免多线程同时开/停导致画面抖动
        self._ptz_lock = threading.Lock()
        self._ptz_dir = None
        self._ptz_start_ts = 0.0
        self._ptz_last_refresh = 0.0
        self._ptz_stop_requested = False
        self._ptz_stop_ts = 0.0
        self._ptz_worker = None

        self.ready = threading.Event()
        self.bind_error = None
        self._server = None

    # ── 标识 / 地址 ─────────────────────────────────
    @property
    def short_label(self):
        return (self.device_name or "cam") + f"@{self.port}"

    @property
    def base_url(self):
        return f"http://{self.host_ip}:{self.port}/onvif/device_service"

    @property
    def ptz_dir(self):
        return self._ptz_dir

    # ── 云台状态机（每台摄像头独立）──────────────────
    def _ptz_worker_loop(self):
        """单一云台工作线程：到时间/收到 Stop 才停，避免多个线程互相打架。"""
        while True:
            time.sleep(0.05)
            with self._ptz_lock:
                if self._ptz_dir is None:
                    return
                now = time.time()
                elapsed = now - self._ptz_start_ts
                idle = now - self._ptz_last_refresh
                stop_due = (
                    self._ptz_stop_requested
                    and elapsed >= PTZ_MIN_MOVE
                    and (now - self._ptz_stop_ts) >= PTZ_STOP_GRACE
                )
                if stop_due or idle > PTZ_IDLE_TIMEOUT:
                    if self.ptz_controller:
                        self.ptz_controller.stop()
                        print(f"[ONVIF PTZ {self.short_label}] stop {self._ptz_dir} (moved {elapsed:.2f}s)")
                    self._ptz_dir = None
                    self._ptz_stop_requested = False
                    self._ptz_stop_ts = 0.0
                    return

    def ptz_request_move(self, direction):
        """收到 ContinuousMove：同方向只刷新保持时间，换方向才真正切动作。"""
        if self.ptz_controller is None:
            print(f"[ONVIF PTZ {self.short_label}] PTZ_CONTROLLER=None, ignored")
            return
        with self._ptz_lock:
            now = time.time()
            if self._ptz_dir != direction:
                if self._ptz_dir is not None:
                    self.ptz_controller.stop()
                    print(f"[ONVIF PTZ {self.short_label}] switch {self._ptz_dir} -> {direction}")
                ok = self.ptz_controller.start(direction)
                print(f"[ONVIF PTZ {self.short_label}] start {direction}: {'OK' if ok else 'FAILED'}")
                self._ptz_dir = direction if ok else None
                self._ptz_start_ts = now
            self._ptz_last_refresh = now
            self._ptz_stop_requested = False
            self._ptz_stop_ts = 0.0
            if self._ptz_dir is not None and (self._ptz_worker is None or not self._ptz_worker.is_alive()):
                self._ptz_worker = threading.Thread(target=self._ptz_worker_loop, daemon=True)
                self._ptz_worker.start()

    def ptz_request_stop(self):
        """收到 Stop：标记停止，由工作线程保证至少移动了最短反馈时间。"""
        with self._ptz_lock:
            if self._ptz_dir is None:
                return
            if not self._ptz_stop_requested:
                self._ptz_stop_requested = True
                self._ptz_stop_ts = time.time()
            if self._ptz_worker is None or not self._ptz_worker.is_alive():
                self._ptz_worker = threading.Thread(target=self._ptz_worker_loop, daemon=True)
                self._ptz_worker.start()

    def _continuous_move(self, body):
        if self.ptz_controller is None:
            print(f"[ONVIF PTZ {self.short_label}] PTZ_CONTROLLER=None, returning fake OK")
            return soap_response("<tptz:ContinuousMoveResponse/>")
        try:
            root = ET.fromstring(body)
            ns = {
                "tt": "http://www.onvif.org/ver10/schema",
                "tptz": "http://www.onvif.org/ver20/ptz/wsdl",
            }
            vel = root.find(".//tptz:Velocity", ns)
            if vel is not None:
                pt_elem = vel.find("tt:PanTilt", ns)
                pan = float(pt_elem.get("x", "0")) if pt_elem is not None else 0
                tilt = float(pt_elem.get("y", "0")) if pt_elem is not None else 0
                if abs(pan) > 0.1:
                    self.ptz_request_move("left" if pan < 0 else "right")
                elif abs(tilt) > 0.1:
                    self.ptz_request_move("up" if tilt > 0 else "down")
                else:
                    # ONVIF 客户端也会用速度为 0 的 ContinuousMove 表示停止
                    print(f"[ONVIF PTZ {self.short_label}] velocity too low: pan={pan}, tilt={tilt} -> stop")
                    self.ptz_request_stop()
            else:
                print(f"[ONVIF PTZ {self.short_label}] no Velocity element found")
        except Exception as e:
            print(f"[ONVIF PTZ {self.short_label}] error: {e}")
            import traceback
            traceback.print_exc()
        return soap_response("<tptz:ContinuousMoveResponse/>")

    def _ptz_stop(self):
        try:
            self.ptz_request_stop()
        except Exception as e:
            print(f"[ONVIF PTZ {self.short_label}] stop error: {e}")
        return soap_response("<tptz:StopResponse/>")

    # ── 快照（按需抓帧 + TTL 缓存，每台独立）──────────
    def _get_snapshot_url(self):
        if self.snapshot_url is None:
            return None
        if callable(self.snapshot_url):
            return self.snapshot_url()
        return self.snapshot_url

    def capture_snapshot(self):
        """抓取一帧 JPEG 快照，失败返回空字节。"""
        url = self._get_snapshot_url()
        if not url:
            return b""
        cmd = [_ffmpeg_bin(), "-y"]
        if url.startswith("rtsp://"):
            cmd += ["-rtsp_transport", "tcp"]
        cmd += ["-i", url, "-vframes", "1", "-f", "image2", "pipe:1"]
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=15)
            if result.returncode == 0 and result.stdout:
                return result.stdout
            stderr = result.stderr.decode(errors="ignore")[-200:] if result.stderr else "no output"
            log.warning(f"Snapshot ffmpeg failed (rc={result.returncode}): {stderr}")
        except Exception as e:
            log.warning(f"Snapshot refresh error: {e}")
        return b""

    def refresh_snapshot(self, force=False):
        """按需刷新快照并返回 JPEG 字节。
        没有 /snapshot.jpg 请求时不启动 ffmpeg、不请求云端；TTL 内多个请求复用同一张缓存，
        并发请求只抓一次；抓取失败时保留旧缓存。"""
        now = time.time()
        with self._snapshot_lock:
            if self._snapshot_cache and not force and (now - self._snapshot_cache_ts) < self.snapshot_ttl:
                return self._snapshot_cache
        with self._snapshot_fetch_lock:
            with self._snapshot_lock:
                old = self._snapshot_cache
                if old and not force and (time.time() - self._snapshot_cache_ts) < self.snapshot_ttl:
                    return old
            data = self.capture_snapshot()
            if data:
                with self._snapshot_lock:
                    self._snapshot_cache = data
                    self._snapshot_cache_ts = time.time()
                return data
            return old

    # ── SOAP 请求分发 ───────────────────────────────
    def handle(self, op, body):
        host = self.host_ip
        port = self.port
        h = {
            "GetServices": lambda: soap_response(
                f"<tds:GetServicesResponse>"
                f'<tds:Service><tds:Namespace>http://www.onvif.org/ver10/device/wsdl</tds:Namespace>'
                f'<tds:XAddr>http://{host}:{port}/onvif/device_service</tds:XAddr>'
                f'<tds:Version><tt:Major>2</tt:Major><tt:Minor>4</tt:Minor></tds:Version>'
                f"</tds:Service>"
                f'<tds:Service><tds:Namespace>http://www.onvif.org/ver10/media/wsdl</tds:Namespace>'
                f'<tds:XAddr>http://{host}:{port}/onvif/device_service</tds:XAddr>'
                f'<tds:Version><tt:Major>2</tt:Major><tt:Minor>4</tt:Minor></tds:Version>'
                f"</tds:Service>"
                f'<tds:Service><tds:Namespace>http://www.onvif.org/ver20/ptz/wsdl</tds:Namespace>'
                f'<tds:XAddr>http://{host}:{port}/onvif/device_service</tds:XAddr>'
                f'<tds:Version><tt:Major>2</tt:Major><tt:Minor>4</tt:Minor></tds:Version>'
                f"</tds:Service>"
                f'<tds:Service><tds:Namespace>http://www.onvif.org/ver10/deviceIO/wsdl</tds:Namespace>'
                f'<tds:XAddr>http://{host}:{port}/onvif/device_service</tds:XAddr>'
                f'<tds:Version><tt:Major>2</tt:Major><tt:Minor>4</tt:Minor></tds:Version>'
                f"</tds:Service></tds:GetServicesResponse>"
            ),
            "GetServiceCapabilities": lambda: soap_response("<tds:GetServiceCapabilitiesResponse/>"),
            "GetCapabilities": lambda: soap_response(
                "<tds:GetCapabilitiesResponse><tds:Capabilities>"
                f'<tt:Device><tt:XAddr>http://{host}:{port}/onvif/device_service</tt:XAddr>'
                '<tt:Network><tt:IPFilter>false</tt:IPFilter><tt:ZeroIPConfiguration>false</tt:ZeroIPConfiguration></tt:Network>'
                '<tt:System><tt:DiscoveryResolve>false</tt:DiscoveryResolve><tt:DiscoveryBye>false</tt:DiscoveryBye><tt:RemoteDiscovery>false</tt:RemoteDiscovery><tt:SystemBackup>false</tt:SystemBackup><tt:SystemLogging>false</tt:SystemLogging><tt:FirmwareUpgrade>false</tt:FirmwareUpgrade></tt:System>'
                "</tt:Device>"
                f'<tt:Media><tt:XAddr>http://{host}:{port}/onvif/device_service</tt:XAddr>'
                '<tt:StreamingCapabilities><tt:RTPMulticast>false</tt:RTPMulticast><tt:RTP_TCP>true</tt:RTP_TCP><tt:RTP_RTSP_TCP>true</tt:RTP_RTSP_TCP></tt:StreamingCapabilities>'
                "</tt:Media>"
                f'<tt:PTZ><tt:XAddr>http://{host}:{port}/onvif/device_service</tt:XAddr></tt:PTZ>'
                "</tds:Capabilities></tds:GetCapabilitiesResponse>"
            ),
            "GetDeviceInformation": lambda: soap_response(
                f"<tds:GetDeviceInformationResponse>"
                f"<tds:Manufacturer>{self.manufacturer}</tds:Manufacturer>"
                f"<tds:Model>{self.model}</tds:Model>"
                f"<tds:FirmwareVersion>1.0</tds:FirmwareVersion>"
                f"<tds:SerialNumber>{self.device_uuid[:8]}</tds:SerialNumber>"
                f"<tds:HardwareId>v1</tds:HardwareId>"
                f"</tds:GetDeviceInformationResponse>"
            ),
            "GetSystemDateAndTime": lambda: soap_response("<tds:GetSystemDateAndTimeResponse/>"),
            "GetNetworkInterfaces": lambda: soap_response("<tds:GetNetworkInterfacesResponse/>"),
            "GetScopes": lambda: soap_response(
                "<tds:GetScopesResponse>" + "".join(f"<tds:Scopes>{s}</tds:Scopes>" for s in self.scopes) + "</tds:GetScopesResponse>"
            ),
            "GetProfiles": lambda: soap_response(
                f'<trt:GetProfilesResponse><trt:Profiles token="{PROFILE_TOKEN}" fixed="true">'
                f"<tt:Name>Main</tt:Name>"
                # VideoSourceConfiguration: UseCount 是 schema 必需字段
                f'<tt:VideoSourceConfiguration token="{VIDEO_SRC_TOKEN}"><tt:Name>VS</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount>'
                f'<tt:SourceToken>{VIDEO_SRC_TOKEN}</tt:SourceToken>'
                f'<tt:Bounds x="0" y="0" width="1920" height="1080"/></tt:VideoSourceConfiguration>'
                # VideoEncoderConfiguration: 补齐 UseCount/RateControl/SessionTimeout
                f'<tt:VideoEncoderConfiguration token="{VIDEO_ENC_TOKEN}"><tt:Name>H264</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount>'
                f'<tt:Encoding>H264</tt:Encoding>'
                f'<tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution>'
                f'<tt:Quality>10</tt:Quality>'
                f'<tt:RateControl><tt:FrameRateLimit>30</tt:FrameRateLimit>'
                f'<tt:EncodingInterval>1</tt:EncodingInterval><tt:BitrateLimit>4096</tt:BitrateLimit></tt:RateControl>'
                f'<tt:SessionTimeout>PT5S</tt:SessionTimeout>'
                f"</tt:VideoEncoderConfiguration>"
                # PTZConfiguration: 补齐必需字段
                f'<tt:PTZConfiguration token="{PTZ_CONFIG_TOKEN}"><tt:Name>PTZ</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount>'
                f'<tt:NodeToken>{PTZ_NODE_TOKEN}</tt:NodeToken>'
                f'<tt:DefaultContinuousPanTiltVelocitySpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace</tt:DefaultContinuousPanTiltVelocitySpace>'
                f'<tt:DefaultPTZSpeed><tt:PanTilt x="0.5" y="0.5"/><tt:Zoom x="0.5"/></tt:DefaultPTZSpeed>'
                f'<tt:DefaultPTZTimeout>PT5S</tt:DefaultPTZTimeout>'
                f"</tt:PTZConfiguration>"
                f'<tt:AudioSourceConfiguration token="{AUDIO_SRC_TOKEN}"><tt:Name>Mic</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount>'
                f'<tt:SourceToken>{AUDIO_SRC_TOKEN}</tt:SourceToken>'
                f"</tt:AudioSourceConfiguration>"
                f'<tt:AudioEncoderConfiguration token="{AUDIO_ENC_TOKEN}"><tt:Name>G711</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount>'
                f'<tt:Encoding>PCMU</tt:Encoding>'
                f'<tt:Bitrate>64</tt:Bitrate>'
                f'<tt:SampleRate>8000</tt:SampleRate>'
                f'<tt:SessionTimeout>PT5S</tt:SessionTimeout>'
                f"</tt:AudioEncoderConfiguration>"
                f"</trt:Profiles></trt:GetProfilesResponse>"
            ),
            "GetVideoSources": lambda: soap_response(
                f'<trt:GetVideoSourcesResponse><trt:VideoSources token="{VIDEO_SRC_TOKEN}">'
                f'<tt:Framerate>30</tt:Framerate>'
                f'<tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution>'
                f"</trt:VideoSources></trt:GetVideoSourcesResponse>"
            ),
            # ── 单独 configuration 查询：EasyNVR 等 NVR 逐个 profile 调用这些接口 ──
            # 缺失会让 NVR 判定"无有效通道"，是通道数 0 的常见根因
            "GetVideoSourceConfiguration": lambda: soap_response(
                f'<trt:GetVideoSourceConfigurationResponse>'
                f'<trt:VideoSourceConfiguration token="{VIDEO_SRC_TOKEN}"><tt:Name>VS</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount><tt:SourceToken>{VIDEO_SRC_TOKEN}</tt:SourceToken>'
                f'<tt:Bounds x="0" y="0" width="1920" height="1080"/>'
                f'</trt:VideoSourceConfiguration></trt:GetVideoSourceConfigurationResponse>'
            ),
            "GetVideoSourceConfigurations": lambda: soap_response(
                f'<trt:GetVideoSourceConfigurationsResponse>'
                f'<trt:Configurations token="{VIDEO_SRC_TOKEN}"><tt:Name>VS</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount><tt:SourceToken>{VIDEO_SRC_TOKEN}</tt:SourceToken>'
                f'<tt:Bounds x="0" y="0" width="1920" height="1080"/>'
                f'</trt:Configurations></trt:GetVideoSourceConfigurationsResponse>'
            ),
            "GetVideoEncoderConfiguration": lambda: soap_response(
                f'<trt:GetVideoEncoderConfigurationResponse>'
                f'<trt:VideoEncoderConfiguration token="{VIDEO_ENC_TOKEN}"><tt:Name>H264</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount><tt:Encoding>H264</tt:Encoding>'
                f'<tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution>'
                f'<tt:Quality>10</tt:Quality>'
                f'<tt:RateControl><tt:FrameRateLimit>30</tt:FrameRateLimit>'
                f'<tt:EncodingInterval>1</tt:EncodingInterval><tt:BitrateLimit>4096</tt:BitrateLimit></tt:RateControl>'
                f'<tt:SessionTimeout>PT5S</tt:SessionTimeout>'
                f'</trt:VideoEncoderConfiguration></trt:GetVideoEncoderConfigurationResponse>'
            ),
            "GetVideoEncoderConfigurations": lambda: soap_response(
                f'<trt:GetVideoEncoderConfigurationsResponse>'
                f'<trt:Configurations token="{VIDEO_ENC_TOKEN}"><tt:Name>H264</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount><tt:Encoding>H264</tt:Encoding>'
                f'<tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution>'
                f'<tt:Quality>10</tt:Quality>'
                f'<tt:RateControl><tt:FrameRateLimit>30</tt:FrameRateLimit>'
                f'<tt:EncodingInterval>1</tt:EncodingInterval><tt:BitrateLimit>4096</tt:BitrateLimit></tt:RateControl>'
                f'<tt:SessionTimeout>PT5S</tt:SessionTimeout>'
                f'</trt:Configurations></trt:GetVideoEncoderConfigurationsResponse>'
            ),
            "GetCompatibleVideoEncoderConfigurations": lambda: soap_response(
                f'<trt:GetCompatibleVideoEncoderConfigurationsResponse>'
                f'<trt:Configurations token="{VIDEO_ENC_TOKEN}"><tt:Name>H264</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount><tt:Encoding>H264</tt:Encoding>'
                f'<tt:Resolution><tt:Width>1920</tt:Width><tt:Height>1080</tt:Height></tt:Resolution>'
                f'<tt:Quality>10</tt:Quality><tt:SessionTimeout>PT5S</tt:SessionTimeout>'
                f'</trt:Configurations></trt:GetCompatibleVideoEncoderConfigurationsResponse>'
            ),
            "GetCompatibleVideoSourceConfigurations": lambda: soap_response(
                f'<trt:GetCompatibleVideoSourceConfigurationsResponse>'
                f'<trt:Configurations token="{VIDEO_SRC_TOKEN}"><tt:Name>VS</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount><tt:SourceToken>{VIDEO_SRC_TOKEN}</tt:SourceToken>'
                f'<tt:Bounds x="0" y="0" width="1920" height="1080"/>'
                f'</trt:Configurations></trt:GetCompatibleVideoSourceConfigurationsResponse>'
            ),
            "GetPTZConfiguration": lambda: soap_response(
                f'<tptz:GetPTZConfigurationResponse>'
                f'<tptz:PTZConfiguration token="{PTZ_CONFIG_TOKEN}"><tt:Name>PTZ</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount><tt:NodeToken>{PTZ_NODE_TOKEN}</tt:NodeToken>'
                f'<tt:DefaultContinuousPanTiltVelocitySpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace</tt:DefaultContinuousPanTiltVelocitySpace>'
                f'<tt:DefaultPTZSpeed><tt:PanTilt x="0.5" y="0.5"/><tt:Zoom x="0.5"/></tt:DefaultPTZSpeed>'
                f'<tt:DefaultPTZTimeout>PT5S</tt:DefaultPTZTimeout>'
                f'</tptz:PTZConfiguration></tptz:GetPTZConfigurationResponse>'
            ),
            "GetPTZConfigurations": lambda: soap_response(
                f'<tptz:GetPTZConfigurationsResponse>'
                f'<tptz:PTZConfiguration token="{PTZ_CONFIG_TOKEN}"><tt:Name>PTZ</tt:Name>'
                f'<tt:UseCount>1</tt:UseCount><tt:NodeToken>{PTZ_NODE_TOKEN}</tt:NodeToken>'
                f'<tt:DefaultContinuousPanTiltVelocitySpace>http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace</tt:DefaultContinuousPanTiltVelocitySpace>'
                f'<tt:DefaultPTZSpeed><tt:PanTilt x="0.5" y="0.5"/><tt:Zoom x="0.5"/></tt:DefaultPTZSpeed>'
                f'<tt:DefaultPTZTimeout>PT5S</tt:DefaultPTZTimeout>'
                f'</tptz:PTZConfiguration></tptz:GetPTZConfigurationsResponse>'
            ),
            "GetStreamUri": lambda: soap_response(
                f'<trt:GetStreamUriResponse><trt:MediaUri>'
                f'<tt:Uri>rtsp://{host}:{self.rtsp_port}/{self.rtsp_path}</tt:Uri>'
                f'<tt:InvalidAfterConnect>false</tt:InvalidAfterConnect>'
                f'<tt:InvalidAfterReboot>false</tt:InvalidAfterReboot>'
                f'<tt:Timeout>PT0S</tt:Timeout></trt:MediaUri></trt:GetStreamUriResponse>'
            ),
            "GetSnapshotUri": lambda: soap_response(
                f'<trt:GetSnapshotUriResponse><trt:MediaUri>'
                f'<tt:Uri>http://{host}:{port}/snapshot.jpg</tt:Uri>'
                f'</trt:MediaUri></trt:GetSnapshotUriResponse>'
            ),
            "GetNodes": lambda: soap_response(
                f'<tptz:GetNodesResponse><tptz:PTZNode token="{PTZ_NODE_TOKEN}" FixedHomePosition="false">'
                f"<tt:Name>PTZ</tt:Name>"
                f"<tt:SupportedPTZSpaces>"
                f"<tt:ContinuousPanTiltVelocitySpace>"
                f"<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>"
                f"<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>"
                f"</tt:ContinuousPanTiltVelocitySpace>"
                f"<tt:ContinuousZoomVelocitySpace>"
                f"<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>"
                f"</tt:ContinuousZoomVelocitySpace>"
                f"</tt:SupportedPTZSpaces>"
                f"<tt:MaximumNumberOfPresets>10</tt:MaximumNumberOfPresets>"
                f"<tt:HomeSupported>true</tt:HomeSupported>"
                f"</tptz:PTZNode></tptz:GetNodesResponse>"
            ),
            "GetConfigurations": lambda: soap_response(
                f'<tptz:GetConfigurationsResponse><tptz:PTZConfiguration token="{PTZ_CONFIG_TOKEN}">'
                f"<tt:Name>Default</tt:Name><tt:NodeToken>{PTZ_NODE_TOKEN}</tt:NodeToken>"
                f"<tt:DefaultContinuousPanTiltVelocitySpace>"
                f"http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace"
                f"</tt:DefaultContinuousPanTiltVelocitySpace>"
                f"<tt:DefaultPTZSpeed><tt:PanTilt x=\"0.5\" y=\"0.5\"/><tt:Zoom x=\"0.5\"/></tt:DefaultPTZSpeed>"
                f"<tt:DefaultPTZTimeout>PT5S</tt:DefaultPTZTimeout>"
                f"</tptz:PTZConfiguration></tptz:GetConfigurationsResponse>"
            ),
            "GetConfigurationOptions": lambda: soap_response("<tptz:GetConfigurationOptionsResponse/>"),
            "GetPresets": lambda: soap_response("<tptz:GetPresetsResponse/>"),
            "GetStatus": lambda: soap_response(
                "<tptz:GetStatusResponse><tptz:PTZStatus>"
                '<tt:Position><tt:PanTilt x="0" y="0"/><tt:Zoom x="0"/></tt:Position>'
                "</tptz:PTZStatus></tptz:GetStatusResponse>"
            ),
            "ContinuousMove": lambda: self._continuous_move(body),
            "Stop": lambda: self._ptz_stop(),
            "GetAudioSources": lambda: soap_response(
                f'<trt:GetAudioSourcesResponse>'
                f'<trt:AudioSources token="{AUDIO_SRC_TOKEN}">'
                f'<tt:Channels>1</tt:Channels>'
                f"</trt:AudioSources></trt:GetAudioSourcesResponse>"
            ),
            "GetAudioEncoderConfigurations": lambda: soap_response(
                f'<trt:GetAudioEncoderConfigurationsResponse>'
                f'<trt:Configurations token="{AUDIO_ENC_TOKEN}"><tt:Name>G711</tt:Name>'
                f'<tt:Encoding>PCMU</tt:Encoding>'
                f'<tt:Bitrate>64</tt:Bitrate>'
                f'<tt:SampleRate>8000</tt:SampleRate>'
                f"</trt:Configurations></trt:GetAudioEncoderConfigurationsResponse>"
            ),
            "GetAudioSourceConfiguration": lambda: soap_response(
                f'<trt:GetAudioSourceConfigurationResponse>'
                f'<trt:Configurations token="{AUDIO_SRC_TOKEN}"><tt:Name>Mic</tt:Name>'
                f'<tt:SourceToken>{AUDIO_SRC_TOKEN}</tt:SourceToken>'
                f"</trt:Configurations></trt:GetAudioSourceConfigurationResponse>"
            ),
            "GetAudioEncoderConfiguration": lambda: soap_response(
                f'<trt:GetAudioEncoderConfigurationResponse>'
                f'<trt:Configurations token="{AUDIO_ENC_TOKEN}"><tt:Name>G711</tt:Name>'
                f'<tt:Encoding>PCMU</tt:Encoding>'
                f'<tt:Bitrate>64</tt:Bitrate>'
                f'<tt:SampleRate>8000</tt:SampleRate>'
                f"</trt:Configurations></trt:GetAudioEncoderConfigurationResponse>"
            ),
            "GetAudioOutputs": lambda: soap_response(
                f'<tdio:GetAudioOutputsResponse>'
                f'<tdio:AudioOutputs token="{AUDIO_OUTPUT_TOKEN}">'
                f"</tdio:AudioOutputs></tdio:GetAudioOutputsResponse>"
            ),
            "GetAudioOutputConfiguration": lambda: soap_response(
                f'<tdio:GetAudioOutputConfigurationResponse>'
                f'<tdio:Configurations token="{AUDIO_OUTPUT_TOKEN}"><tt:Name>Speaker</tt:Name>'
                f'<tt:OutputLevel>50</tt:OutputLevel>'
                f"</tdio:Configurations></tdio:GetAudioOutputConfigurationResponse>"
            ),
            "GetCompatibleAudioEncoderConfigurations": lambda: soap_response(
                f'<trt:GetCompatibleAudioEncoderConfigurationsResponse>'
                f'<trt:Configurations token="{AUDIO_ENC_TOKEN}"><tt:Name>G711</tt:Name>'
                f'<tt:Encoding>PCMU</tt:Encoding>'
                f'<tt:Bitrate>64</tt:Bitrate>'
                f'<tt:SampleRate>8000</tt:SampleRate>'
                f"</trt:Configurations></trt:GetCompatibleAudioEncoderConfigurationsResponse>"
            ),
            "GetCompatibleAudioSourceConfigurations": lambda: soap_response(
                f'<trt:GetCompatibleAudioSourceConfigurationsResponse>'
                f'<trt:Configurations token="{AUDIO_SRC_TOKEN}"><tt:Name>Mic</tt:Name>'
                f'<tt:SourceToken>{AUDIO_SRC_TOKEN}</tt:SourceToken>'
                f"</trt:Configurations></trt:GetCompatibleAudioSourceConfigurationsResponse>"
            ),
        }
        handler = h.get(op, lambda: soap_response("<Response/>"))
        return handler()

    # ── 启动 HTTP 服务 ───────────────────────────────
    def start_onvif_server(self, host="0.0.0.0"):
        """在 preferred_port 起 ONVIF SOAP 服务；被占用时向上顺延（不会抢占其它摄像头的端口）。"""
        start_port = self.preferred_port
        for actual in range(start_port, start_port + self.max_port_tries):
            try:
                server = _ONVIFServer((host, actual), ONVIFHandler)
            except OSError:
                log.warning(f"[{self.device_name}] ONVIF 端口 {actual} 被占用，尝试 {actual + 1}")
                continue
            server.service = self
            self.port = actual
            self.port_shifted = (actual != start_port)
            self._server = server
            self.ready.set()
            log.info(f"[{self.device_name}] ONVIF http://{self.host_ip}:{actual}/onvif/device_service")
            try:
                server.serve_forever()
            finally:
                server.server_close()
            return actual
        self.bind_error = f"没有可用端口（尝试 {start_port}-{start_port + self.max_port_tries - 1}）"
        log.error(f"[{self.device_name}] ONVIF 启动失败: {self.bind_error}")
        self.ready.set()
        return None

    def stop(self):
        """停止 ONVIF HTTP 服务（进程退出时使用）。"""
        srv = self._server
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
            self._server = None
