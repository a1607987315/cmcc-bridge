"""CMCC V31S 云台控制 - DCS ptzControl API (抓包验证)"""

import hashlib
import time as _time
from auth import HJQAuth, CameraInfo

SECRET = "r8rw4d1kjwqgqqto9dwsq3ew0ip2np1b"
PTZ_BASE = "https://accessnb.region.video.komect.com:2443"


def _sign(params, path="/dcs/device/ptzControl"):
    raw = "".join(k + str(params[k]) for k in sorted(params))
    return hashlib.md5((raw + path + SECRET).encode()).hexdigest()


class PTZController:
    # 方向码按实测校准：ONVIF 的 left/right 与设备实际转向相反，已对调
    # （原 DIRECTION 为 {"left": "4", "right": "3"}，实测按"左"实际往右转）
    DIRECTION = {"up": "1", "down": "2", "left": "3", "right": "4"}

    def __init__(self, auth: HJQAuth, cam: CameraInfo):
        self.auth = auth
        self.cam = cam
        # 云台接口必须走设备所在的区域服务器（cam.base_url），硬编码的 accessnb 会报
        # "device not exist or not in this region" (5100006)
        base = (getattr(cam, "base_url", "") or PTZ_BASE).rstrip("/")
        self.url = base + "/dcs/device/ptzControl"

    def _headers(self):
        return {
            "AppName": "hejiaqin",
            "DeviceId": "abc",
            "Version": "6.11.1",
            "DeviceType": "ANDROID",
            "AuthorizationToken": self.auth.video_token,
            "AuthorizationJwtoken": self.cam.jwtoken,
        }

    def start(self, direction):
        """发送"开始转动"指令（不等待、不自动停止），由调用方负责 stop。"""
        import requests
        dv = self.DIRECTION.get(direction, direction)
        ts = str(int(_time.time() * 1000))
        params = {
            "macId": self.cam.mac_id,
            "action": "start",
            "ctrlType": "0",
            "direction": dv,
            "time": ts,
            "nonce": ts + "41411901864",
        }
        params["sign"] = _sign(params)
        try:
            r = requests.get(self.url, params=params, headers=self._headers(), timeout=10)
            resp = r.json()
        except Exception as e:
            print(f"[PTZ] start {direction} 异常: {e}")
            return False
        ok = str(resp.get("code")) == "0"
        if not ok:
            print(f"[PTZ] start {direction} FAILED: {resp}")
        return ok

    def move(self, direction, duration_ms=500):
        """转指定时长后自动停（供脚本/命令行调用）。"""
        ok = self.start(direction)
        if ok:
            _time.sleep(duration_ms / 1000)
            self.stop()
        return ok

    def stop(self):
        import requests
        ts = str(int(_time.time() * 1000))
        params = {
            "macId": self.cam.mac_id,
            "action": "stop",
            "ctrlType": "0",
            "direction": "1",
            "time": ts,
            "nonce": ts + "41411901864",
        }
        params["sign"] = _sign(params)
        try:
            r = requests.get(self.url, params=params, headers=self._headers(), timeout=10)
            return str(r.json().get("code")) == "0"
        except Exception as e:
            print(f"[PTZ] stop 异常: {e}")
            return False

    def zoom(self, direction="in", duration_ms=300):
        import requests
        dv = "5" if direction == "in" else "6"
        ts = str(int(_time.time() * 1000))
        params = {
            "macId": self.cam.mac_id, "action": "start", "ctrlType": "0",
            "direction": dv, "time": ts, "nonce": ts + "41411901864",
        }
        params["sign"] = _sign(params)
        r = requests.get(self.url, params=params, headers=self._headers(), timeout=10)
        ok = r.json().get("code") == "0"
        if ok:
            _time.sleep(duration_ms / 1000)
            self.stop()
        return ok
