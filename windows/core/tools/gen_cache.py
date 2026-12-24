# -*- coding: utf-8 -*-
"""一次性生成 token 缓存：登录一次拿到有效 jwtoken 后写入 token_cache.json。"""
import sys, os, json, time, hashlib, urllib.parse
import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SECRET_KEY = "r8rw4d1kjwqgqqto9dwsq3ew0ip2np1b"
PHONE = sys.argv[1]; PASSWORD = sys.argv[2]
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
CORE_DIR = os.path.dirname(TOOLS_DIR)
WINDOWS_DIR = os.path.dirname(CORE_DIR)
RUNTIME_DIR = os.path.join(WINDOWS_DIR, "runtime")
os.makedirs(RUNTIME_DIR, exist_ok=True)
CACHE = os.path.join(RUNTIME_DIR, "token_cache.json")
md5 = lambda s: hashlib.md5(s.encode()).hexdigest()
sha1 = lambda s: hashlib.sha1(s.encode()).hexdigest()
def sign(params, api_url):
    return md5("".join(k+str(params[k]) for k in sorted(params))
               + urllib.parse.urlparse(api_url).path + SECRET_KEY)

s = requests.Session()
url = "https://base.hjq.komect.com/base/user/passwdLogin"
r = s.post(url, json={"virtualAuthdata":md5(PASSWORD),"authType":"10",
    "userAccount":PHONE,"authdata":sha1("fetion.com.cn:"+PASSWORD)},
    headers={"Content-Type":"application/json"})
if "Set-Cookie" not in r.headers:
    print("登录失败:", r.text[:200]); sys.exit(1)
hjq_token = r.headers["Set-Cookie"].split("=")[1].split(";")[0]
pass_id = r.json()["data"]["passId"]

url = "https://video.komect.com/user/login/loginByHJQToken"
ts = str(int(time.time()*1000))
p = {"HJQToken":hjq_token,"nonce":ts+"abcde","passId":pass_id,"time":ts,"userId":PHONE}
p["sign"] = sign(p, url)
r = s.post(url, data=p, headers={"AppName":"hejiaqin","DeviceId":"abc",
    "DeviceType":"ANDROID","Content-Type":"application/x-www-form-urlencoded"})
video_token = r.json()["data"]["token"]

url = "https://video.komect.com/camera/core/api/bind/queryList"
ts = str(int(time.time()*1000))
p = {"nonce":ts+"m5kjt","number":"100","page":"1","time":ts,"user_id":PHONE}
p["sign"] = sign(p, url)
r = s.get(url, params=p, headers={"AppName":"hejiaqin","DeviceId":"abc",
    "Version":"6.11.1","DeviceType":"ANDROID","AuthorizationToken":video_token})
cams = r.json().get("data", [])
if not cams:
    print("无设备:", r.text[:200]); sys.exit(1)
cam_list = []
for cam in cams:
    jw = cam.get("jwtoken", "")
    print("设备:", cam.get("mac_name"), cam.get("mac_id"),
          "jwtoken:", ("非空(len=%d)" % len(jw)) if jw else "空")
    if jw:
        cam_list.append({"mac_id": cam.get("mac_id", ""), "mac_name": cam.get("mac_name", ""),
                         "base_url": cam.get("baseUrl", ""), "jwtoken": jw})
if not cam_list:
    print("所有摄像头的 jwtoken 都为空，不写缓存")
    sys.exit(2)

# 用每台摄像头的 token 实测取流，确认有效后再写缓存
ok_list = []
for cam in cam_list:
    api = cam["base_url"] + "/dcs/device/getLiveAddress"
    ts = str(int(time.time()*1000))
    p = {"macId":cam["mac_id"],"time":ts,"nonce":ts+"gs08t","requestTime":ts}
    p["sign"] = sign(p, api)
    h = {"AppName":"hejiaqin","DeviceId":"abc","Version":"6.11.1","DeviceType":"ANDROID",
         "AuthorizationToken":video_token,"AuthorizationJwtoken":cam["jwtoken"]}
    try:
        rr = requests.get(api, params=p, headers=h, timeout=15)
        ok = '"flv"' in rr.text
    except Exception as e:
        rr = None; ok = False
        print("取流验证异常:", cam["mac_name"], e)
    if ok:
        ok_list.append(cam)
    else:
        print("取流验证失败，跳过这台:", cam["mac_name"], (rr.text[:150] if rr is not None else ""))
if not ok_list:
    print("没有一台通过取流验证，不写缓存")
    sys.exit(2)
print("取流验证成功 ✓", len(ok_list), "台")

data = {"version": 2, "saved_at": time.time(), "phone": PHONE, "hjq_token": hjq_token,
        "pass_id": pass_id, "video_token": video_token, "cameras": ok_list}
with open(CACHE, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
print("已写入缓存:", CACHE, f"（{len(ok_list)} 台摄像头）")
