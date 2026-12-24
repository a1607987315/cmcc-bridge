# -*- coding: utf-8 -*-
"""模拟 EasyNVR 的 ONVIF 探测流程，逐接口测试返回是否正常。"""
import sys, socket, urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

IP = sys.argv[1] if len(sys.argv) > 1 else "192.168.100.90"
PORT = sys.argv[2] if len(sys.argv) > 2 else "8089"
URL = f"http://{IP}:{PORT}/onvif/device_service"

# 先测端口通不通
print("=" * 60)
print(f"测试 ONVIF 服务: {URL}")
print("=" * 60)
s = socket.socket(); s.settimeout(3)
try:
    s.connect((IP, int(PORT)))
    print("端口连通: OK")
except Exception as e:
    print(f"端口不通: {e}")
finally:
    s.close()

ENV = ('<?xml version="1.0" encoding="UTF-8"?>'
       '<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope"'
       ' xmlns:tds="http://www.onvif.org/ver10/device/wsdl"'
       ' xmlns:trt="http://www.onvif.org/ver10/media/wsdl"'
       ' xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl">'
       '<SOAP-ENV:Body>{body}</SOAP-ENV:Body></SOAP-ENV:Envelope>')

CASES = [
    ("GetDeviceInformation", "tds", '<tds:GetDeviceInformation/>'),
    ("GetServices",          "tds", '<tds:GetServices/>'),
    ("GetCapabilities",      "tds", '<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>'),
    ("GetProfiles",          "trt", '<trt:GetProfiles/>'),
    ("GetVideoSources",      "trt", '<trt:GetVideoSources/>'),
    ("GetStreamUri",         "trt", '<trt:GetStreamUri><trt:StreamSetup><tt:Stream xmlns:tt="http://www.onvif.org/ver10/schema">RTP-Unicast</tt:Stream><tt:Transport xmlns:tt="http://www.onvif.org/ver10/schema"><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup><trt:ProfileToken>main</trt:ProfileToken></trt:GetStreamUri>'),
    ("GetNodes",             "tptz", '<tptz:GetNodes/>'),
]
NS = {"tds":"http://www.onvif.org/ver10/device/wsdl",
      "trt":"http://www.onvif.org/ver10/media/wsdl",
      "tptz":"http://www.onvif.org/ver20/ptz/wsdl"}

for name, ns, body in CASES:
    action = f'"{NS[ns]}/{name}"'
    data = ENV.format(body=body).encode()
    req = urllib.request.Request(URL, data=data, headers={
        "Content-Type": "application/soap+xml; charset=utf-8",
        "SOAPAction": action,
    })
    print()
    print("-" * 60)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            text = resp.read().decode("utf-8", errors="replace")
            # 关键字段判断
            checks = []
            for kw in ["GetProfilesResponse", "Profiles", "GetCapabilitiesResponse",
                       "GetServicesResponse", "Media", "XAddr", "rtsp://", "GetDeviceInformationResponse",
                       "GetNodesResponse", "PTZNode", "Encoding", "H264"]:
                if kw in text:
                    checks.append(kw)
            print(f"[{name}] HTTP {resp.status}  长度={len(text)}")
            print(f"  命中关键字: {checks}")
            print(f"  片段: {text[:300].replace(chr(10),' ')}")
    except Exception as e:
        print(f"[{name}] 失败: {e}")
