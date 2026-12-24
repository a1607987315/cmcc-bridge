#!/bin/sh
# 检查 jwtoken 状态（Linux / Docker 版，对应 Windows 的 检查token.bat）
#
# 用法：
#   在飞牛 NAS（宿主机）上：
#       sh shared/tools/check_token.sh
#       sh shared/tools/check_token.sh 手机号 密码
#   在容器内：
#       docker exec cmcc-bridge sh /app/tools/check_token.sh
#       docker exec cmcc-bridge sh /app/tools/check_token.sh 手机号 密码
#
# 说明：
#   1) 先检查本地挂载的 token_cache.json（只看文件，不联网、不登录）；
#   2) 如果能拿到账号密码（参数优先，其次容器环境变量 CMCC_PHONE/CMCC_PASSWORD，
#      即 docker/.env 里填的），再调用 diag_token.py 只读检查云端是否下发 jwtoken。
#      注意这一步会完整登录一次，可能顶掉手机 App，排查时不要频繁执行。

set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CACHE_FILE="${TOKEN_CACHE:-/app/token_cache.json}"

# ── 宿主机模式：自动转进容器执行 ──
if [ "${CMCC_IN_CONTAINER:-0}" != "1" ] && [ ! -d /app/tools ]; then
    if ! command -v docker >/dev/null 2>&1; then
        echo "未找到 docker 命令；请把本脚本拷进容器或直接在容器内执行："
        echo "  sh /app/tools/check_token.sh"
        exit 1
    fi
    if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -qx 'cmcc-bridge'; then
        echo "容器 cmcc-bridge 未在运行，请先："
        echo "  cd cmcc-bridge/docker && docker compose up -d"
        exit 1
    fi
    exec docker exec cmcc-bridge sh /app/tools/check_token.sh "$@"
fi

PY=python
command -v "$PY" >/dev/null 2>&1 || PY=python3

echo "============================================================"
echo "  检查 jwtoken 状态（只读，不推流、不抓包）"
echo "============================================================"
echo
echo "------------------------------------------------------------"
echo "  本地 token 缓存: $CACHE_FILE"
echo "------------------------------------------------------------"
if [ ! -f "$CACHE_FILE" ]; then
    echo "  文件不存在：容器启动时若 .env 有账号密码会自动登录生成"
else
    "$PY" - "$CACHE_FILE" <<'PYEOF'
import json, sys, time

path = sys.argv[1]
try:
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
except Exception as e:
    print("  读取失败:", e)
    sys.exit(0)

def mask(v, n=8):
    s = str(v or "")
    if not s:
        return "(空)"
    if len(s) <= n * 2:
        return f"len={len(s)} {s[:4]}..."
    return f"len={len(s)} {s[:n]}...{s[-4:]}"

saved = d.get("saved_at") or 0
age = max(0.0, time.time() - float(saved))
if age < 3600:
    age_text = f"{int(age // 60)} 分钟前"
else:
    age_text = f"{age / 3600:.1f} 小时前"
saved_text = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(saved))) if saved else "(无)"
print(f"  保存时间  : {saved_text}（{age_text}）")
print(f"  账号      : {d.get('phone', '(空)')}")
print(f"  video_tok : {mask(d.get('video_token'))}")
print(f"  hjq_token : {mask(d.get('hjq_token'))}")

if isinstance(d.get("cameras"), list):
    cams = [c for c in d["cameras"] if isinstance(c, dict)]
    print(f"  摄像头数  : {len(cams)} 台（v2 多摄像头缓存）")
else:
    cams = [d] if (d.get("jwtoken") or d.get("mac_id")) else []
    print(f"  摄像头数  : {len(cams)} 台（旧版单摄像头缓存）")

any_ok = False
for i, c in enumerate(cams):
    ok = bool(c.get("jwtoken")) and bool(c.get("base_url"))
    any_ok = any_ok or ok
    print(f"  [{i}] {c.get('mac_name', '(空)')}  {c.get('mac_id', '')}")
    print(f"      区域     : {c.get('base_url', '(空)')}")
    print(f"      jwtoken  : {mask(c.get('jwtoken'))}  -> {'有效' if ok else '无效'}")
print("  结论      :", "缓存完整（至少一台 jwtoken 非空，可直接启动）" if any_ok else "缓存无效/不完整，需要重新登录")
PYEOF
fi

PHONE="${1:-${CMCC_PHONE:-}}"
PASSWORD="${2:-${CMCC_PASSWORD:-}}"

echo
echo "------------------------------------------------------------"
echo "  云端 jwtoken 诊断"
echo "------------------------------------------------------------"
if [ -z "$PHONE" ] || [ -z "$PASSWORD" ]; then
    echo "  未提供账号密码（参数或环境变量 CMCC_PHONE / CMCC_PASSWORD 为空），跳过云端诊断。"
    echo "  如需检查："
    echo "    sh /app/tools/check_token.sh 手机号 密码"
    echo "  或在 docker/.env 填 CMCC_PHONE / CMCC_PASSWORD 后重建容器。"
    exit 0
fi

if [ -x /app/tools/diag_token ]; then
    /app/tools/diag_token "$PHONE" "$PASSWORD"
    code=$?
elif [ -f /app/tools/diag_token.py ]; then
    "$PY" /app/tools/diag_token.py "$PHONE" "$PASSWORD"
    code=$?
else
    echo "  找不到诊断程序，请重新构建镜像：docker compose up -d --build"
    exit 1
fi
echo
echo "============================================================"
echo "  STEP 3 看 jwtoken："
echo "    jwtoken: ''       = 云端没下发，重登没用，等一段时间再试"
echo "    jwtoken: 有内容   = 正常，可以取流 / 桥接"
echo "============================================================"
exit $code
