# ============================================================
# 直接运行 shared/ 源码的镜像（不再封装二进制）
# 构建时的网络自动回退：
#   1) 基础镜像：默认走 daocloud 镜像源（飞牛可直接 docker compose up -d --build）；
#      若拉不动，改 .env 的 BASE_IMAGE，或用 docker/build.sh 自动尝试多个源
#   2) apt / pip / MediaMTX 下载：在本文件内按候选列表自动切换，成功即停
# ============================================================
ARG BASE_IMAGE=docker.m.daocloud.io/library/python:3.11-slim
FROM ${BASE_IMAGE}

# PyPI 源候选（第一个是 .env 里配置的，失败后自动依次尝试其它源）
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
# 源证书异常时才需要填（如 mirrors.aliyun.com），一般留空
ARG PIP_TRUSTED_HOST=""
# MediaMTX 架构：x86 用 amd64（默认），ARM 改成 arm64
ARG MTX_ARCH=amd64
# 可选：指定 MediaMTX 下载地址（会排在候选第一位，失败仍会自动换其它源）
ARG MEDIAMTX_URL=""

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 1) 系统依赖：apt 默认源失败时，自动切换国内 Debian 镜像源
RUN set -eu; \
    apt_update() { apt-get update -o Acquire::Retries=2; }; \
    switch_apt() { \
        f=/etc/apt/sources.list.d/debian.sources; \
        [ -f "$f" ] || return 0; \
        sed -i -E "s|https?://[^/ ]+/debian|https://$1/debian|g" "$f"; \
    }; \
    if ! apt_update; then \
        for m in mirrors.aliyun.com mirrors.cloud.tencent.com mirrors.tuna.tsinghua.edu.cn mirrors.ustc.edu.cn; do \
            echo "== apt 默认源失败，切换: $m"; \
            switch_apt "$m"; \
            if apt_update; then break; fi; \
        done; \
    fi; \
    apt-get install -y --no-install-recommends ffmpeg curl ca-certificates; \
    if [ "$(dpkg --print-architecture)" = "amd64" ]; then \
        apt-get install -y --no-install-recommends intel-media-va-driver i965-va-driver vainfo || \
        apt-get install -y --no-install-recommends intel-media-va-driver vainfo || true; \
    fi; \
    rm -rf /var/lib/apt/lists/*

# 2) Python 依赖：PyPI 源逐个尝试，直到 requests 安装成功
RUN set -eu; \
    tried=" "; \
    for src in "${PIP_INDEX_URL:-}" \
               https://mirrors.aliyun.com/pypi/simple/ \
               https://mirrors.cloud.tencent.com/pypi/simple/ \
               https://pypi.tuna.tsinghua.edu.cn/simple \
               https://mirrors.ustc.edu.cn/pypi/simple/ \
               https://pypi.org/simple; do \
        [ -n "$src" ] || continue; \
        case "$tried" in *" $src "*) continue ;; esac; \
        tried="$tried$src "; \
        echo "== 尝试 PyPI: $src"; \
        extra=""; \
        [ -n "${PIP_TRUSTED_HOST:-}" ] && extra="--trusted-host $PIP_TRUSTED_HOST"; \
        if pip install --no-cache-dir --timeout 30 --retries 2 --index-url "$src" $extra "requests>=2.28"; then \
            python -c "import requests" && break; \
        fi; \
        echo "   该源失败，换下一个"; \
    done; \
    python -c "import requests; print('requests', requests.__version__)"

# 3) MediaMTX：GitHub 官方源及常见加速源逐个尝试，成功即停
RUN set -eu; \
    path="/bluenviron/mediamtx/releases/download/v1.22.1/mediamtx_v1.22.1_linux_${MTX_ARCH}.tar.gz"; \
    for url in "${MEDIAMTX_URL:-}" \
               "https://github.com${path}" \
               "https://ghfast.top/https://github.com${path}" \
               "https://gh-proxy.com/https://github.com${path}" \
               "https://ghproxy.net/https://github.com${path}" \
               "https://mirror.ghproxy.com/https://github.com${path}"; do \
        [ -n "$url" ] || continue; \
        echo "== 尝试下载 MediaMTX: $url"; \
        if curl -fSL --connect-timeout 15 --max-time 180 "$url" -o /tmp/mtx.tar.gz \
           && tar -xzf /tmp/mtx.tar.gz -C /usr/local/bin mediamtx; then \
            chmod +x /usr/local/bin/mediamtx; \
            rm -f /tmp/mtx.tar.gz; \
            break; \
        fi; \
        rm -f /tmp/mtx.tar.gz; \
        echo "   该地址失败，换下一个"; \
    done; \
    test -x /usr/local/bin/mediamtx; \
    echo "MediaMTX 就绪"

# 直接拷贝源码运行（镜像内即 shared/ 源码，改代码后重建镜像即可）
WORKDIR /app
COPY shared /app
RUN chmod +x /app/tools/check_token.sh

ENV CMCC_RUN_DIR=/app \
    CMCC_IN_CONTAINER=1 \
    TZ=Asia/Shanghai

# 单容器内先起 MediaMTX（RTSP :8554，HLS :8888，WebRTC :8889），再起桥接主程序（状态页 :9080）
# 如果 .env 里改了 BRIDGE_RTSP_PORT / BRIDGE_HLS_PORT / BRIDGE_WEBRTC_PORT，这里用 sed 生成一份临时 mediamtx 配置，保证端口联动
# token_cache.json 通过 compose 挂载到 /app/token_cache.json
# 启动逻辑放到独立脚本 start.sh（COPY shared 时已带进镜像），
# 避免把复杂命令写在 CMD 里、在图形面板重启容器时被截断导致 Syntax error。
CMD ["sh", "/app/start.sh"]
