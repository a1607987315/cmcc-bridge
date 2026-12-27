#!/bin/sh
# ============================================================
# 容器启动脚本
# 把原来挤在 Dockerfile CMD 一行里的复杂命令独立成文件，
# 避免在飞牛等图形面板里"停止->再启动"时命令被重新解析/截断，
# 导致 sh: Syntax error: end of file unexpected。
#
# 流程：先按端口变量生成 mediamtx 配置并后台启动 MediaMTX，
#       再把容器 PID 1 交给桥接主程序（状态页 9080）。
# ============================================================
set -u

# 0a) token 缓存目录：新版 compose 挂 ./data:/app/data，缓存放 /app/data/token_cache.json。
# 旧版单文件挂载若宿主文件不存在会被 Docker 建成目录（缓存写不进去）；
# 这里把旧位置的有效缓存文件迁移过来，目录则忽略（代码会自动改用备用文件）。
mkdir -p /app/data 2>/dev/null || true
if [ -f /app/token_cache.json ] && [ ! -f /app/data/token_cache.json ]; then
    cp /app/token_cache.json /app/data/token_cache.json 2>/dev/null || true
fi

# 0) 凭据解密：如果挂载了种子文件 + cred.enc，则解密账号密码注入环境变量（明文不落盘）。
#    种子文件放在 NAS 项目目录之外（compose 里挂载到 /app/cred.seed），拷走项目也解不开。
#    没有这两个文件时保持原样：仍可用 .env 里的 CMCC_PHONE/CMCC_PASSWORD，或状态页网页登录。
if [ -f /app/cred.seed ] && [ -f /app/cred.enc ]; then
    echo "检测到加密凭据，正在解密账号密码..."
    CREDS=$(python /app/cred_tool.py env /app/cred.seed /app/cred.enc 2>&1)
    if [ $? -eq 0 ]; then
        eval "$CREDS"
        echo "凭据解密成功（账号密码已注入环境变量，明文不落盘）"
    else
        echo "凭据解密失败：$CREDS"
        echo "请检查种子文件与 cred.enc 是否匹配；将以 .env / 状态页登录方式继续。"
    fi
fi

# 1) 按环境变量生成端口联动的 mediamtx 配置（用 | 作分隔符，避免替换内容里的 / 冲突）
# WebRTC ICE 候选：只发布飞牛的真实局域网 IP，避免一堆 172.x 虚拟网卡地址让浏览器选错导致灰屏。
# 用官方配置项 webrtcIPsFromInterfaces:false + webrtcAdditionalHosts:[IP]（v1.22.1 支持）。
# 对外 IP 优先级：状态页保存的选择（/app/data/host_ip.txt）> BRIDGE_HOST_IP > 自动识别。
# 自动识别排除代理 TUN 的 198.18.0.0/15、回环、链路本地，优先真实局域网网卡
# （192.168 > 10 > 172.16/12），避免代理劫持默认路由时把 ICE/地址写成 198.18.0.1。
MEDIA_IP=""
if [ -f /app/data/host_ip.txt ]; then
    MEDIA_IP=$(head -1 /app/data/host_ip.txt 2>/dev/null | tr -d ' \r\n')
fi
if [ -z "$MEDIA_IP" ]; then
    MEDIA_IP="${BRIDGE_HOST_IP:-}"
fi
case "$MEDIA_IP" in
    198.18.*|198.19.*|127.*|169.254.*|0.*)
        echo "⚠ 对外 IP $MEDIA_IP 是代理 TUN/回环等不可用地址，已忽略，改自动识别真实网卡"
        MEDIA_IP=""
        ;;
esac
if [ -z "$MEDIA_IP" ]; then
    MEDIA_IP=$(python3 -c '
import socket, struct
try:
    import fcntl
except Exception:
    fcntl = None
found = set()
try:
    for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
        found.add(info[4][0])
except Exception:
    pass
if fcntl:
    try:
        for _i, name in socket.if_nameindex():
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                packed = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name[:15].encode()))
                found.add(socket.inet_ntoa(packed[20:24]))
            except Exception:
                pass
            finally:
                s.close()
    except Exception:
        pass
probe = ""
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.connect(("223.5.5.5", 80)); probe = s.getsockname()[0]; found.add(probe)
except Exception:
    pass
finally:
    s.close()
def ok(ip):
    p = ip.split(".")
    if len(p) != 4 or not all(x.isdigit() and 0 <= int(x) <= 255 for x in p):
        return False
    a, b = int(p[0]), int(p[1])
    return not (a in (0, 127) or (a == 169 and b == 254) or (a == 198 and b in (18, 19)) or a >= 224)
def score(ip):
    p = [int(x) for x in ip.split(".")]
    s = 100 if p[:2] == [192, 168] else 90 if p[0] == 10 else 80 if p[0] == 172 and 16 <= p[1] <= 31 else 40 if p[0] == 100 and 64 <= p[1] <= 127 else 50
    return s + (10 if ip == probe else 0)
cands = sorted((ip for ip in found if ok(ip)), key=lambda ip: (-score(ip), ip))
print(cands[0] if cands else "")
' 2>/dev/null)
fi
if [ -n "$MEDIA_IP" ]; then
    # 传给桥接主程序，保证状态页/RTSP/ONVIF 地址与 MediaMTX ICE 用同一个 IP
    BRIDGE_HOST_IP="$MEDIA_IP"
    export BRIDGE_HOST_IP
fi
ICE_HOSTS="[]"
ICE_FROM_IFACES="true"
if [ -n "$MEDIA_IP" ]; then
    echo "WebRTC ICE 只发布地址: $MEDIA_IP"
    ICE_HOSTS="[${MEDIA_IP}]"
    ICE_FROM_IFACES="false"
else
    echo "⚠ 未探测到局域网 IP（可在 .env 设 BRIDGE_HOST_IP）：WebRTC 将自动收集所有网卡地址，"
    echo "  可能因虚拟网卡地址导致预览灰屏，建议在 .env 里明确写 BRIDGE_HOST_IP=飞牛局域网IP"
fi

sed \
  -e "s|^rtspAddress: :8554|rtspAddress: :${BRIDGE_RTSP_PORT:-8554}|" \
  -e "s|^hlsAddress: :8888|hlsAddress: :${BRIDGE_HLS_PORT:-8888}|" \
  -e "s|^webrtcAddress: :8889|webrtcAddress: :${BRIDGE_WEBRTC_PORT:-8889}|" \
  -e "s|^webrtcIPsFromInterfaces: .*|webrtcIPsFromInterfaces: ${ICE_FROM_IFACES}|" \
  -e "s|^webrtcAdditionalHosts: .*|webrtcAdditionalHosts: ${ICE_HOSTS}|" \
  /app/mediamtx.yml > /tmp/mediamtx.yml

# 2) 后台启动 MediaMTX（RTSP :8554 / HLS :8888 / WebRTC :8889）
mediamtx /tmp/mediamtx.yml >/dev/null 2>&1 &

# 3) 等 2 秒让 RTSP 端口就绪
sleep 2

# 4) 前台启动桥接主程序（exec 使其成为 PID 1，容器停止时能正确收到信号）
exec python /app/bridge.py
