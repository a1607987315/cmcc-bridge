# -*- coding: utf-8 -*-
"""和家亲 token 诊断：只读接口，dump queryList 完整返回，定位 jwtoken 去向。"""
import sys, os, json, time, hashlib, urllib.parse
import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SECRET_KEY = "r8rw4d1kjwqgqqto9dwsq3ew0ip2np1b"
PHONE = sys.argv[1] if len(sys.argv) > 1 else os.getenv("CMCC_PHONE")
PASSWORD = sys.argv[2] if len(sys.argv) > 2 else os.getenv("CMCC_PASSWORD")

if not PHONE or not PASSWORD:
    print("用法: diag_token.py <手机号> <密码>")
    sys.exit(1)

md5 = lambda s: hashlib.md5(s.encode()).hexdigest()
sha1 = lambda s: hashlib.sha1(s.encode()).hexdigest()

def sign(params, api_url):
    raw = "".join(k + str(params[k]) for k in sorted(params))
    raw += urllib.parse.urlparse(api_url).path + SECRET_KEY
    return md5(raw)

def brief(v):
    """敏感值只显示类型和长度，避免完整 token 打屏。"""
    if v is None:
        return "None"
    if isinstance(v, (dict, list)):
        return f"{type(v).__name__}(len={len(v)})"
    s = str(v)
    if len(s) > 24:
        return f"str(len={len(s)}) {s[:8]}...{s[-4:]}"
    return repr(s)

s = requests.Session()

print("=" * 60)
print("STEP 1  账号登录 passwdLogin")
print("=" * 60)
url = "https://base.hjq.komect.com/base/user/passwdLogin"
body = {
    "virtualAuthdata": md5(PASSWORD),
    "authType": "10",
    "userAccount": PHONE,
    "authdata": sha1("fetion.com.cn:" + PASSWORD),
}
r = s.post(url, json=body, headers={"Content-Type": "application/json"})
print("HTTP", r.status_code)
if "Set-Cookie" not in r.headers:
    print("登录失败:", r.text[:300])
    sys.exit(1)
hjq_token = r.headers["Set-Cookie"].split("=")[1].split(";")[0]
login_data = r.json()
print("hjq_token:", brief(hjq_token))
print("登录返回 data 字段:", list(login_data.get("data", {}).keys()))
pass_id = login_data["data"]["passId"]
print("passId:", brief(pass_id))

print()
print("=" * 60)
print("STEP 2  视频鉴权 loginByHJQToken")
print("=" * 60)
url = "https://video.komect.com/user/login/loginByHJQToken"
ts = str(int(time.time() * 1000))
params = {
    "HJQToken": hjq_token, "nonce": ts + "abcde",
    "passId": pass_id, "time": ts, "userId": PHONE,
}
params["sign"] = sign(params, url)
r = s.post(url, data=params, headers={
    "AppName": "hejiaqin", "DeviceId": "abc", "DeviceType": "ANDROID",
    "Content-Type": "application/x-www-form-urlencoded",
})
print("HTTP", r.status_code)
vd = r.json()
if "data" not in vd or "token" not in vd["data"]:
    print("视频鉴权失败:", r.text[:300])
    sys.exit(1)
video_token = vd["data"]["token"]
print("video_token:", brief(video_token))
print("视频鉴权返回 data 字段:")
for k, v in vd["data"].items():
    print(f"    {k}: {brief(v)}")

print()
print("=" * 60)
print("STEP 3  设备列表 queryList  —— 完整字段结构")
print("=" * 60)
url = "https://video.komect.com/camera/core/api/bind/queryList"
ts = str(int(time.time() * 1000))
params = {
    "nonce": ts + "m5kjt", "number": "100", "page": "1",
    "time": ts, "user_id": PHONE,
}
params["sign"] = sign(params, url)
r = s.get(url, params=params, headers={
    "AppName": "hejiaqin", "DeviceId": "abc", "Version": "6.11.1",
    "DeviceType": "ANDROID", "AuthorizationToken": video_token,
})
print("HTTP", r.status_code)
qd = r.json()
print("顶层字段:", list(qd.keys()))
print("msg:", qd.get("msg"), " code:", qd.get("code"))
if "data" not in qd or not isinstance(qd["data"], list):
    print("queryList 无 data 列表，原始返回:", r.text[:600])
    sys.exit(1)
print("设备数量:", len(qd["data"]))
for i, cam in enumerate(qd["data"]):
    print(f"\n--- 设备 [{i}] 全部字段 ---")
    if not isinstance(cam, dict):
        print("  非 dict:", brief(cam))
        continue
    for k, v in cam.items():
        print(f"    {k}: {brief(v)}")
    # 重点标注任何名字像 token 的字段
    print("  [token 相关字段]")
    for k, v in cam.items():
        if "token" in k.lower() or "jwt" in k.lower() or "auth" in k.lower():
            print(f"    >> {k}: {brief(v)}")

print()
print("=" * 60)
print("STEP 4  用不同 token 组合实测 getLiveAddress")
print("=" * 60)
if qd["data"] and isinstance(qd["data"][0], dict):
    cam = qd["data"][0]
    base = cam.get("baseUrl") or cam.get("base_url") or ""
    mac = cam.get("mac_id") or ""
    jw = cam.get("jwtoken") or ""
    print("baseUrl:", base)
    print("mac_id:", brief(mac))
    print("queryList.jwtoken:", brief(jw))
    api = base + "/dcs/device/getLiveAddress"

    candidates = [
        ("空 jwtoken（当前脚本行为）", ""),
        ("queryList 返回的 jwtoken", jw),
        ("用 video_token 当 jwtoken", video_token),
        ("用 hjq_token 当 jwtoken", hjq_token),
        ("用 passId 当 jwtoken", pass_id),
    ]
    for label, jwval in candidates:
        ts = str(int(time.time() * 1000))
        p = {"macId": mac, "time": ts, "nonce": ts + "gs08t",
             "requestTime": ts}
        p["sign"] = sign(p, api)
        h = {
            "AppName": "hejiaqin", "DeviceId": "abc", "Version": "6.11.1",
            "DeviceType": "ANDROID", "AuthorizationToken": video_token,
            "AuthorizationJwtoken": jwval,
        }
        try:
            rr = requests.get(api, params=p, headers=h, timeout=15)
            txt = rr.text[:160].replace("\n", " ")
            ok = '"flv"' in rr.text
            print(f"  [{label}] -> HTTP {rr.status_code} {'成功拿到流!' if ok else ''} {txt}")
        except Exception as e:
            print(f"  [{label}] -> 异常 {e}")
else:
    print("无设备，跳过")

print()
print("诊断完成。")
