#!/bin/sh
# cmcc-bridge 一键更新（在 NAS 的桥接目录里运行：sh update.sh）
#
# 做的事：
#   1. 备份旧 shared/（和 docker/docker-compose.yml）到 .update-backup-<时间>/
#   2. 优先 git pull（当前目录是 git 仓库时）；否则下载 GitHub main 分支 zip 覆盖源码
#   3. docker compose up -d --build 重启
# 绝不触碰：docker/.env、docker/data/、data/、token_cache*、docker/cred.enc
#   （账号、token、登录态都在这些文件里，更新后不用重新登录）
#
# 可选环境变量：
#   CMCC_UPDATE_ZIP_URL   自定义 zip 下载地址（默认 GitHub 官方，失败自动试加速镜像）
#   CMCC_UPDATE_NO_RESTART=1   只更新源码，不重启容器
set -eu

REPO="a1607987315/cmcc-bridge"
BRANCH="main"
ZIP_URL="${CMCC_UPDATE_ZIP_URL:-https://github.com/$REPO/archive/refs/heads/$BRANCH.zip}"

# ---- 定位桥接目录：脚本所在目录优先，其次当前目录 ----
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -d "$SCRIPT_DIR/shared" ] && [ -d "$SCRIPT_DIR/docker" ]; then
    ROOT="$SCRIPT_DIR"
elif [ -d "./shared" ] && [ -d "./docker" ]; then
    ROOT=$(pwd)
else
    echo "错误：没找到 shared/ 和 docker/，请把 update.sh 放到桥接目录（cmcc-bridge 根目录）里再运行。" >&2
    echo "当前目录：$(pwd)" >&2
    exit 1
fi
cd "$ROOT"
echo "桥接目录：$ROOT"

STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP="$ROOT/.update-backup-$STAMP"
TMPDIR_WORK=$(mktemp -d "${TMPDIR:-/tmp}/cmcc-update.XXXXXX")
UPDATED=0

rollback_hint() {
    echo "" >&2
    echo "更新失败。旧代码备份在：$BACKUP" >&2
    echo "回滚方法（恢复旧 shared 并重启）：" >&2
    echo "  cd \"$ROOT\"" >&2
    echo "  rm -rf shared && cp -a \"$BACKUP/shared\" shared" >&2
    echo "  cd docker && docker compose up -d --build" >&2
    echo "（docker/.env、data/、token 未被触碰，回滚不影响登录态）" >&2
}
on_exit() {
    status=$?
    rm -rf "$TMPDIR_WORK"
    if [ "$status" -ne 0 ] && [ "$UPDATED" -eq 1 ]; then
        rollback_hint
    fi
    exit "$status"
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---- 记录受保护文件的校验和，更新后核对没被动过 ----
checksum() {
    if [ -f "$1" ]; then
        if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1;
        elif command -v md5sum >/dev/null 2>&1; then md5sum "$1" | cut -d' ' -f1;
        else echo "present"; fi
    else
        echo "absent"
    fi
}
ENV_SUM_BEFORE=$(checksum docker/.env)
TOKEN_SUM_BEFORE=$(checksum docker/data/token_cache.json)

# ---- 1. 备份 ----
mkdir -p "$BACKUP"
cp -a shared "$BACKUP/shared"
[ -f docker/docker-compose.yml ] && cp -a docker/docker-compose.yml "$BACKUP/docker-compose.yml"
echo "已备份旧 shared 到：$BACKUP"

# ---- 2. 拉取新代码 ----
download() {  # download <url> <dest>
    if command -v curl >/dev/null 2>&1; then
        curl -fL --connect-timeout 15 --max-time 300 -o "$2" "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -O "$2" "$1"
    else
        echo "错误：没有 curl 也没有 wget，无法下载。" >&2
        return 1
    fi
}

extract_zip() {  # extract_zip <zip> <destdir>
    mkdir -p "$2"
    if command -v unzip >/dev/null 2>&1; then
        unzip -q -o "$1" -d "$2"
    elif command -v python3 >/dev/null 2>&1; then
        python3 -c 'import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$1" "$2"
    else
        echo "错误：没有 unzip 也没有 python3，无法解压。" >&2
        return 1
    fi
}

update_from_zip() {
    zip_file="$TMPDIR_WORK/cmcc-bridge.zip"
    ok=0
    # 官方地址优先；用户自定义地址时只用它；否则失败再试加速镜像
    if [ -n "${CMCC_UPDATE_ZIP_URL:-}" ]; then
        urls="$ZIP_URL"
    else
        urls="$ZIP_URL
https://ghfast.top/$ZIP_URL
https://gh-proxy.com/$ZIP_URL"
    fi
    old_ifs=$IFS; IFS='
'
    for url in $urls; do
        IFS=$old_ifs
        echo "下载：$url"
        if download "$url" "$zip_file"; then ok=1; break; fi
        echo "该地址下载失败，换下一个…" >&2
        IFS='
'
    done
    IFS=$old_ifs
    [ "$ok" -eq 1 ] || { echo "错误：所有下载地址都失败，请检查 NAS 网络后重试（源码未改动）。" >&2; return 1; }

    extract_zip "$zip_file" "$TMPDIR_WORK/extracted"
    # zip 里顶层是 cmcc-bridge-main/；也兼容直接平铺的情况
    src=""
    for cand in "$TMPDIR_WORK/extracted"/* "$TMPDIR_WORK/extracted"; do
        if [ -f "$cand/shared/bridge.py" ] && [ -f "$cand/docker/docker-compose.yml" ]; then
            src="$cand"; break
        fi
    done
    [ -n "$src" ] || { echo "错误：下载包结构不对（缺 shared/bridge.py 或 docker/docker-compose.yml），已中止，未覆盖。" >&2; return 1; }

    echo "覆盖源码（保留 docker/.env、data/、token_cache、cred.enc）…"
    # shared 整体替换（旧的已备份），避免已删除的旧文件残留
    rm -rf shared.new
    cp -a "$src/shared" shared.new
    rm -rf shared
    mv shared.new shared
    # docker/ 只覆盖代码文件，绝不碰 .env / data / cred.enc
    for f in Dockerfile docker-compose.yml build.sh .env.example; do
        [ -f "$src/docker/$f" ] && cp -a "$src/docker/$f" "docker/$f"
    done
    # 根目录文档与脚本
    for f in README.md 使用说明.md CHANGES-更新说明.md .dockerignore LICENSE; do
        [ -f "$src/$f" ] && cp -a "$src/$f" "$f"
    done
    if [ -d "$src/windows" ]; then
        rm -rf windows.new && cp -a "$src/windows" windows.new
        rm -rf windows && mv windows.new windows
    fi
    # update.sh 自身：先写临时文件再 mv 替换（直接覆盖正在运行的脚本会出错）
    if [ -f "$src/update.sh" ]; then
        cp -a "$src/update.sh" update.sh.new && mv update.sh.new update.sh
        chmod +x update.sh 2>/dev/null || true
    fi
}

if [ -d .git ] && command -v git >/dev/null 2>&1; then
    echo "检测到 git 仓库，执行 git pull…"
    if git pull --ff-only; then
        UPDATED=1
    else
        echo "git pull 失败（可能有本地改动或网络问题），改用 zip 方式更新…" >&2
        update_from_zip
        UPDATED=1
    fi
else
    update_from_zip
    UPDATED=1
fi

# ---- 核对受保护文件没被动过 ----
if [ "$(checksum docker/.env)" != "$ENV_SUM_BEFORE" ] || \
   [ "$(checksum docker/data/token_cache.json)" != "$TOKEN_SUM_BEFORE" ]; then
    echo "警告：docker/.env 或 token_cache.json 发生变化，请检查！" >&2
    exit 1
fi
echo "源码更新完成，docker/.env 与 token 未改动。"

# ---- 3. 重启容器 ----
if [ "${CMCC_UPDATE_NO_RESTART:-0}" = "1" ]; then
    echo "已跳过重启（CMCC_UPDATE_NO_RESTART=1）。手动重启：cd docker && docker compose up -d --build"
    exit 0
fi

if docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
    COMPOSE="docker-compose"
else
    echo "错误：找不到 docker compose，请确认 Docker 已安装；或手动执行：cd \"$ROOT/docker\" && docker compose up -d --build" >&2
    exit 1
fi

echo "重建并重启容器（$COMPOSE up -d --build）…"
cd docker
# shellcheck disable=SC2086
$COMPOSE up -d --build
sleep 3
# shellcheck disable=SC2086
$COMPOSE ps || true
cd "$ROOT"

# ---- 状态页提示 ----
WEB_PORT=9080
if [ -f docker/.env ]; then
    p=$(grep -E '^BRIDGE_WEB_PORT=' docker/.env | tail -n 1 | cut -d= -f2 | tr -d ' \r' || true)
    [ -n "$p" ] && WEB_PORT="$p"
fi
NAS_IP=""
if command -v hostname >/dev/null 2>&1; then
    NAS_IP=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
fi
echo ""
echo "更新完成。打开状态页确认出画："
if [ -n "$NAS_IP" ]; then
    echo "  http://$NAS_IP:$WEB_PORT/"
else
    echo "  http://<NAS的IP>:$WEB_PORT/"
fi
echo "看日志：cd \"$ROOT/docker\" && $COMPOSE logs -f --tail 100"
echo "旧代码备份：$BACKUP（确认正常后可删除：rm -rf \"$BACKUP\"）"
