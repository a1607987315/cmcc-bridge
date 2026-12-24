"""直播流与设备信息模块"""

from auth import HJQAuth, CameraInfo, make_sign
import requests

HTTP_TIMEOUT = 15


def get_live_url(auth: HJQAuth, cam: CameraInfo) -> str | None:
    url = cam.base_url + "/dcs/device/getLiveAddress"
    params = auth.camera_signed_params(cam, url, requestTime=str(int(__import__("time").time() * 1000)))
    try:
        r = requests.get(url, params=params, headers=auth.camera_headers(cam), timeout=HTTP_TIMEOUT)
    except Exception as e:
        print(f"❌ 获取流地址失败: {e}")
        return None
    try:
        data = r.json()
    except Exception:
        print(f"❌ 获取流地址失败: {r.text[:120]}")
        return None
    if "data" not in data or "flv" not in data["data"]:
        print(f"❌ 未获取到流: {r.text[:120]}")
        return None
    return data["data"]["flv"]


def get_device_info(auth: HJQAuth, cam: CameraInfo) -> dict:
    url = cam.base_url + "/dcs/device/fullInfo"
    params = auth.camera_signed_params(cam, url)
    try:
        r = requests.get(url, params=params, headers=auth.camera_headers(cam), timeout=HTTP_TIMEOUT)
        return r.json().get("data", {})
    except Exception as e:
        print(f"❌ 获取设备信息失败: {e}")
        return {}


def keep_alive(auth: HJQAuth, cam: CameraInfo) -> dict:
    """保活续期。永远返回 dict（异常也包装成失败 dict），交上层按返回码分类，
    不再出现请求卡死拖死保活线程、或失败被当成功的情况。"""
    url = cam.base_url + "/dcs/device/keepOpenLiveAddress"
    params = auth.camera_signed_params(cam, url)
    try:
        r = requests.post(url, data=params,
                          headers={**auth.camera_headers(cam),
                                   "Content-Type": "application/x-www-form-urlencoded"},
                          timeout=HTTP_TIMEOUT)
    except Exception as e:
        return {"code": "EXCEPTION", "msg": str(e)[:200]}
    try:
        return r.json()
    except Exception:
        return {"code": f"HTTP_{r.status_code}", "msg": r.text[:200]}


def take_snapshot(auth, cam, output_path="/tmp/camera_snap.jpg"):
    """从直播流截取一帧"""
    import subprocess, os
    url = get_live_url(auth, cam)
    if not url:
        return None
    subprocess.run(
        ["ffmpeg", "-y", "-rw_timeout", "10000000", "-i", url,
         "-vframes", "1", "-f", "image2", output_path],
        capture_output=True, timeout=15,
    )
    return output_path if os.path.exists(output_path) else None
