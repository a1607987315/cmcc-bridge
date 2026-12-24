# cmcc-bridge

移动和家亲摄像头云端引流桥接：本地输出 RTSP / ONVIF / HLS，供 EasyNVR 等接入。

部署与使用见 [使用说明.md](使用说明.md)，更新记录见 [CHANGES-更新说明.md](CHANGES-更新说明.md)。

注意：不要把账号密码、token、.env、证书私钥提交到仓库；配置参考 docker/.env.example。

## 更新（NAS）

不用重新下载整包、不用重新填账号。在 NAS 上进桥接目录（有 `shared/`、`docker/` 的那层）运行：

```sh
cd /path/to/cmcc-bridge   # 换成你 NAS 上桥接的实际目录
sh update.sh
```

第一次还没有 `update.sh` 时，先下载这一个文件再运行：

```sh
cd /path/to/cmcc-bridge
curl -fsSL https://raw.githubusercontent.com/a1607987315/cmcc-bridge/main/update.sh -o update.sh
sh update.sh
```

（`curl` 拉不动时可换加速地址：`https://ghfast.top/https://raw.githubusercontent.com/a1607987315/cmcc-bridge/main/update.sh`，或在浏览器打开仓库页面下载 `update.sh` 后传到 NAS 桥接目录。）

`update.sh` 会：

1. 备份旧 `shared/` 到 `.update-backup-<时间>/`；
2. 当前目录是 git 仓库时优先 `git pull`，否则下载 GitHub `main` 分支 zip 覆盖源码（`shared/`、`docker/` 代码文件、文档）；
3. `docker compose up -d --build` 重建重启，并打印状态页地址。

**不会触碰** `docker/.env`、`docker/data/`（含 `token_cache.json`）、`data/`、`docker/cred.enc`，更新后不用重新登录。更新失败时脚本会打印回滚命令（用备份恢复旧 `shared/` 再重启）。

更新完打开状态页确认出画：`http://<NAS的IP>:9080/`（端口以 `docker/.env` 的 `BRIDGE_WEB_PORT` 为准）。
