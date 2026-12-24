#!/bin/sh
# ============================================================
# 一键构建并启动（推荐用这个代替 docker compose up -d --build）
#   1) 基础镜像：依次尝试 .env 的 BASE_IMAGE 和多个国内镜像源，哪个能拉用哪个
#   2) 镜像内部的 apt / pip / MediaMTX 下载也会自动切换源（见 Dockerfile）
#
# 用法（在飞牛上）：
#   cd /vol1/1000/docker/cmcc-bridge/docker
#   sh build.sh
# ============================================================
set -u
# 飞牛等环境里 BuildKit 可能使用独立 DNS，导致镜像源域名解析失败；
# 默认关闭 BuildKit，让构建使用宿主机 DNS。需要强制开启时可设 DOCKER_BUILDKIT=1。
export DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-0}"
cd "$(dirname "$0")"

# 读取 .env（去掉 Windows 换行符，避免值后面带 \r）
if [ -f .env ]; then
    _tmp="$(mktemp 2>/dev/null || echo /tmp/cmcc-env.$$)"
    tr -d '\r' < .env > "$_tmp"
    set -a
    # shellcheck disable=SC1090
    . "$_tmp"
    set +a
    rm -f "$_tmp"
fi

DEFAULT_IMAGE="docker.m.daocloud.io/library/python:3.11-slim"
CANDIDATES="${BASE_IMAGE:-} ${DEFAULT_IMAGE} docker.1ms.run/library/python:3.11-slim docker.xuanyuan.me/library/python:3.11-slim docker.1panel.live/library/python:3.11-slim docker.rainbond.cc/library/python:3.11-slim docker.1panel.top/library/python:3.11-slim python:3.11-slim"

echo "== 开始构建 cmcc-bridge（自动选择可用的基础镜像源）"
OK_IMAGE=""
for img in $CANDIDATES; do
    if docker image inspect "$img" >/dev/null 2>&1; then
        echo "   本地已有镜像: $img"
        OK_IMAGE="$img"
        break
    fi
    echo "   尝试拉取: $img"
    if docker pull "$img"; then
        OK_IMAGE="$img"
        break
    fi
    echo "   拉取失败，换下一个源"
done

if [ -z "$OK_IMAGE" ]; then
    echo "!! 所有基础镜像源都拉取失败：请检查网络，或在 .env 里把 BASE_IMAGE 设为可用的镜像地址"
    exit 1
fi

echo "== 使用基础镜像: $OK_IMAGE"
if ! BASE_IMAGE="$OK_IMAGE" docker compose build; then
    echo "!! 镜像构建失败：请看上面的日志（apt / pip / MediaMTX 会自动换源重试）"
    exit 1
fi

echo "== 构建完成，启动容器"
docker compose up -d
echo "== 完成。状态页: http://<飞牛IP>:${BRIDGE_WEB_PORT:-9080}/   日志: docker logs -f cmcc-bridge"
