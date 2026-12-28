# cmcc-bridge 修复版更新说明（2026-12-20）

## v1.0.7（2026-12-28）Windows 单 exe 全打包
- CI：Release 时 PyInstaller 把 bridge.py 及全部依赖（含 ffmpeg/mediamtx）全打包成单个 `cmcc-bridge.exe` 附到 Release；Docker 镜像自动构建并推送 GHCR。
## v1.0.6（2026-12-28）文档加致谢

- 使用说明末尾新增致谢，注明本项目部分基于 [LinuxSuRen/cmcc-onvif-adapter](https://github.com/LinuxSuRen/cmcc-onvif-adapter)，其余为本项目自行开发，感谢原作者的开源工作。
 

## v1.0.5（2026-12-27）状态页选择软编/硬编（核显 QSV/VAAPI），失败自动回退

- 状态页「基本信息」新增编码方式选择：软编 libx264（CPU 转码，默认，兼容最好）/ 硬编（核显全链路解码+缩放+编码：Windows 走 QSV，Linux/Docker 走 VAAPI），保存后自动重启全部推流生效（约几秒中断），选择保存到 token 缓存同目录 `encoder.txt`，重启不丢；优先级：状态页保存 > `BRIDGE_ENCODER` 环境变量 > 软编。每台摄像头卡片「推流」行显示实际编码器（libx264 / h264_qsv / h264_vaapi），方便切换前后对比资源占用（飞牛看容器 CPU%，Windows 看任务管理器 CPU 与 GPU 的 Video Encode）。
- 硬编起不来（无核显/驱动缺失/Docker 没透传 `/dev/dri`/ffmpeg 立即退出或长时间无帧）时，每台自动回退软编继续出画（保留 15fps CFR/到达时间戳/GOP15 等现行参数），状态页顶部警告与卡片会标明已回退；排查后在状态页重新保存一次硬编即可重试。硬编码率与软编同口径（`BRIDGE_FFMPEG_MAXRATE/BUFSIZE`，默认 6M/12M），GOP/B 帧一致，每帧单 slice 为硬件编码器默认，MiBee 绿屏修复不回退。
- Docker：镜像新增 Intel VAAPI 驱动（amd64：intel-media-va-driver + i965-va-driver）；`docker-compose.yml` 新增 `BRIDGE_ENCODER`（默认 soft）与注释掉的 `devices: /dev/dri:/dev/dri`——用硬编先取消注释透传核显，再 `docker compose up -d --build --force-recreate` 重建；宿主机无 `/dev/dri` 不要开。顺带删掉 compose 里重复的 `BRIDGE_FFMPEG_X264_PARAMS` 空值条目（它会覆盖 slices=1 默认值）。
- 状态页手机端横向溢出修复（长地址/设备 ID 撑宽页面）；`start.ps1` 与 `docker/.env.example` 补状态页 admin 密码固定方法注释。
- Windows：`start.ps1` 默认 `BRIDGE_ENCODER=soft`，状态页切硬编即走 QSV（需核显驱动正常、ffmpeg 带 h264_qsv）。
- 部署注意：Docker 必须重建镜像才有新代码和驱动；Windows 覆盖 shared/ 后重新生成 exe 或直接跑源码。不要提交 .env、data/、encoder.txt 或任何凭据文件。

## v1.0.4（2026-12-27）NVR 录像兼容：绿屏 / 断连 abort / 时间轴空洞

- 修复 MiBee NVR（蜂录）等纯 Go MP4 封装录像机回放/下载半屏绿块+马赛克：`-tune zerolatency` + 多线程默认每帧切 2 个 slice，纯 Go muxer + WebCodecs 解不全会丢色度平面。现默认 `BRIDGE_FFMPEG_X264_PARAMS=slices=1:sliced-threads=0`（每帧 1 slice）；已实测确认绿屏消失。旧录像文件已损坏，需删除后重新录制。
- 修复 NVR 偶发 `[disconnected]disconnected-connect abort!`：`shared/mediamtx.yml` 新增 `rtspTransports: [tcp]`，强制所有 RTSP 客户端走 TCP（interleaved），避免 UDP 丢包/防火墙/RTSP ALG 导致断连。VLC 手拉流可用 `--rtsp-tcp`。
- 减少 EasyNVR 录像时间轴几秒空洞：默认关键帧间隔 `BRIDGE_FFMPEG_GOP` 从 30 改为 15（15fps 下每 1 秒一个 IDR），断流重连最多等 1 秒恢复出画/录像；想更省码率可设回 30。
- Windows `windows/core/start.ps1`、Docker `docker/docker-compose.yml`、`docker/.env.example` 与 `使用说明.md`（FAQ 13）同步更新；重启桥接生效，Docker 需重新构建镜像。若源流本身中断仍有空洞，可降码率 `BRIDGE_FFMPEG_CRF=28`、`BRIDGE_FFMPEG_MAXRATE=1200k`。

## v1.0.3（2026-12-27）强制重登报错修复 / 录像合并快放丢段修复

- 修复强制重新登录报 `name 'mac' is not defined`：重登后同步 worker 列表时字典推导用了未定义变量，登录本身成功但同步中断。改为按摄像头 mac_id 建索引（无 mac_id 的跳过）。
- 修复预览正常、NVR（如 MiBee）合并录像却快放/显示不全：云端 FLV 时间戳会跳变/压缩、帧成串到达或成段缺失，照源时间戳推流时帧数与真实时长对不上，按帧数合并就快放丢段。现在 ffmpeg 输入改用本机到达时间打时间戳（`BRIDGE_WALLCLOCK_TS=0` 可关），转码默认恒定 15fps（fps 滤镜补帧填空洞、丢多余帧，输出锁定 CFR；`BRIDGE_FFMPEG_FPS=0` 恢复不限帧，设其它值改帧率）。copy 直通改为原样保留时间戳不复制/丢帧。ffmpeg 快速退出时仍自动回退旧版安全参数（不限帧/源时间戳）。
- 注意：已有的旧录像文件不会变好，新录像从更新后开始正常；启动瞬间首批帧成串到达会有约半秒时长压缩，属一次性。Docker/Windows 默认帧率同步改为 15，.env 里显式写了 `BRIDGE_FFMPEG_FPS=0` 的需改掉或删掉才生效。
- 部署注意：Docker 更新后需 docker compose up -d --build --force-recreate 重建镜像；Windows 覆盖 shared/ 后重新生成 exe 或直接跑源码。不要提交 .env、data/ 或任何凭据文件。

## v1.0.2（2026-12-27）状态页选择本机 IP / 自动识别排除代理网段

- 状态页「基本信息」新增本机 IP 选择：下拉列出本机网卡 IPv4（也可手动填），点「保存 IP」后全局使用——状态页显示、每台摄像头的 RTSP / ONVIF / HLS / WebRTC 地址、ONVIF 服务与 WS-Discovery 应答立即按新 IP 生成；选择保存到 token 缓存同目录 host_ip.txt，重启不丢，Docker/Windows 启动脚本也会读它生成 MediaMTX 的 WebRTC ICE 候选（ICE 需重启桥接后跟上）。选「自动识别」保存则清除保存、恢复自动。
- 自动识别不再只看默认出口：枚举全部网卡，排除代理 TUN 的 198.18.0.0/15（FlClash 等劫持默认路由时会把出口探测成 198.18.0.1）、回环和链路本地，优先真实局域网（192.168 > 10 > 172.16/12）。BRIDGE_HOST_IP / 保存文件里若是这类不可用地址也会被忽略并改自动识别。
- 优先级：状态页保存的选择 > BRIDGE_HOST_IP 环境变量（Windows 命令行 -HostIp 最高）> 自动识别。
- 部署注意：Docker 更新后需 docker compose up -d --build --force-recreate 重建镜像；Windows 覆盖 shared/ 后重新生成 exe 或直接跑源码。data 目录需可写（host_ip.txt 要落盘）。不要提交 .env、data/、host_ip.txt 或任何凭据文件。

## v1.0.1（2026-12-27）强制重登 / 熔断自恢复 / token 过期自动重登

- 强制重登：状态页只要提交账号密码就真的重新登录换新 token，不再因「已登录」直接返回（旧 token 已过期时输对密码也换不掉的问题）。已登录但不推流/有警告时登录卡也会显示，按钮为「强制重新登录」，不用先退出。刚登录且推流正常、60 秒冷却内不重复登录防风控。重登时云端没下发 token 会保留旧 token 继续推流，不覆盖正在工作的状态。
- token 过期自动重登：状态页登录成功后账号密码加密保存到本地（token 缓存同目录 cred_web.enc + cred_web.seed，0600，明文不落盘；种子与密文同目录，只防随手查看/误传，与 token_cache.json 同级保护）。重启后自动读取，token 过期时取流/保活自动重登，不用再手动登录。退出登录会删除保存的凭据并清空内存账号。设 BRIDGE_SAVE_WEB_CREDS=0 可关闭保存。注意同账号多处登录仍会互踢，只留一台跑。
- 熔断自恢复：云端连续不下发 token 熔断后不再永久卡死，默认 30 分钟后自动解除并重试一次（设备恢复在线可自愈；仍无 token 会重新熔断计时）。可用 BRIDGE_TOKEN_STARVED_RETRY_SEC 调间隔，设 0 关闭自恢复。状态页警告会显示自动重试倒计时。
- 登录失败也占 60 秒冷却，避免密码错误/云端异常时高频重试触发风控。
- 部署注意：Docker 更新后需 docker compose up -d --build --force-recreate 重建镜像；data 目录需可写（token 缓存与加密凭据都要落盘）。Windows 覆盖 shared/ 后重新生成 exe 或直接跑源码。不要提交 .env、data/、cred_web.* 或任何凭据文件。

## 2026-12-27 登录后推流未启动修复

- 现象：状态页登录后显示已登录，但摄像头为 0 台，RTSP/HLS 返回 404，worker/ffmpeg 未启动。
- 修复：已登录分支不再直接返回，会补启动 _start_streaming；状态检查发现已登录、有摄像头但无 worker 时也会自动补启动推流。
- 修复：cache_writable 改为检查 token 缓存目录是否可写，不再以缓存文件是否存在误判。
- 部署注意：Docker 代码烘焙在镜像中，更新后需 docker compose up -d --build --force-recreate；仅重启容器不会加载新代码。data 目录需对容器可写，token 缓存才能落盘。


## 这次修什么

现象：token 还有效，但推流状态没了、监控不定时掉线且不自愈。
根因不是 token 过期，是 ffmpeg 僵死没人管 + 保活假报成功。本版逐项修复：

1. **ffmpeg 无帧看门狗（治本）**
   - 输入加 `-rw_timeout 15000000`：云端 FLV 15 秒没数据，ffmpeg 自己退出。
   - stderr 不再丢弃：后台解析 `frame=` 计数记录「最近帧时间」，环形保留最近
     50 行日志（云端流地址/token 自动脱敏）。
   - 进程还在但超过 30 秒无新帧 → 主动 kill，监控线程立即重新取流重启。
     阈值可用 `BRIDGE_WATCHDOG_NO_FRAME_SEC` 调。
2. **保活不再假报 OK**
   - 全部 HTTP 请求加 15 秒超时（登录/视频鉴权/设备列表/取流/保活/云台），
     网络卡住不会再拖死保活线程。
   - 保活按返回码分类：非成功码记失败并计数，连续 3 次或 token/区域类
     错误触发重登（受 60 秒登录冷却约束，防风控）。成功日志改为 5 分钟
     汇总一条，不再刷满状态页日志。
3. **区域错误 5100006 自愈**
   - 以前命中 `device not exist or not in this region` 只会拿旧区域地址
     反复重试，永远好不了。现在走重登路径刷新设备列表与区域地址
     （同样受失败阈值 + 冷却约束）。无账号密码时状态页会明确提示重新登录。
4. **重试退避**
   - 取流失败指数退避（3/6/12/24/48/60 秒封顶）；监控重启失败退避
     5 秒翻倍、封顶 120 秒。云端抖动时不再高频请求触发风控。
   - 顺带修了一个监控线程持锁调 ensure_stream 的自死锁隐患（改 RLock）。
5. **日志与状态页**
   - 日志带完整日期时间；状态页每台新增「最近帧（几秒前）/ 视频模式 /
     源编码 / ffmpeg 重启次数 / 看门狗 kill 次数 / 保活返回码」。
   - 状态页刷新 2 秒 → 5 秒，页面隐藏时暂停请求。

## CPU 优化

- **视频模式 `BRIDGE_VIDEO_MODE=auto`（默认）**：启动时 ffprobe 探测源编码
  （结果缓存 6 小时，重启不重复探测）。
  - 源已是 H.264 且分辨率不超目标 → `-c:v copy` 直通，几乎不吃 CPU
    （带 genpts/时间戳归零处理 FLV→RTSP 时间戳问题；copy 失败或无帧
    会自动标记，下次重启回退转码）。
  - 源是 HEVC（和家亲常见 2304x1296）或需要缩到 720p → 必须转码
    （HEVC 直通 EasyNVR/老盒子解不了）。
  - 可强制：`copy` / `transcode`。
- **转码降耗**：preset 默认 `veryfast` → `ultrafast`；限帧 15fps
  （`BRIDGE_FFMPEG_FPS`，0=不限）；CRF 20→23、码率上限 6M→4M；
  源分辨率已达标时跳过缩放滤镜。
- **音频 `BRIDGE_AUDIO=auto`（默认）**：源 AAC 直接 copy；设 `off`
  完全丢弃音频最省；`aac` 强制转码（32k 单声道）。
- **预期**：源 H.264 走 copy 时单路 CPU 接近 0；源 HEVC 仍要转码，
  ultrafast+限帧+降码率预计比旧版省约 30%–50%（实际看 NAS CPU）。
  注意：`BRIDGE_FFMPEG_SCALE=none` 且源 HEVC 时是全分辨率转码，反而更吃
  CPU；想省 CPU 保持默认 1280:720。

## Windows 与 Docker 同步

两套部署跑同一份 `shared/` 代码，本版同步修正：

- **Windows**：`windows/core/start.ps1` 以前只要 `runtime/bridge.exe`
  存在就跑旧打包 exe，绕过 shared 全部修复。现在默认跑 shared 源码，
  只有显式设 `BRIDGE_USE_EXE=1` 才用 exe；检测到旧 exe 会打印提醒。
  新开关默认值（auto/ultrafast/15fps）已在脚本里设好，不覆盖已有环境变量。
- **Docker**：Dockerfile 本来就 `COPY shared /app`，新文件自动进镜像；
  `docker-compose.yml` / `.env.example` 同步 preset 默认 ultrafast，
  并透传 `BRIDGE_VIDEO_MODE / BRIDGE_FFMPEG_FPS / BRIDGE_AUDIO /
  BRIDGE_WATCHDOG_NO_FRAME_SEC`。
- 本包不含 `windows/runtime`（74M 的 venv/ffmpeg/mediamtx 运行时），
  更新时保留你原目录的 runtime，不要删。

## 更新部署步骤

### Docker（飞牛 NAS）

1. 备份：把现有项目目录整个复制一份（如 `cmcc-bridge.bak-20261220`），
   特别保留 `docker/token_cache.json`、`docker/cred.enc`、种子文件、
   `docker/.env`（你的真实配置）。
2. 解压本包，用其中的 `shared/`、`docker/Dockerfile`、
   `docker/docker-compose.yml`、`docker/.env.example` 覆盖对应文件；
   **不要覆盖**你自己的 `.env`、`token_cache.json`、`cred.enc`。
   （.env 里若写了 `BRIDGE_FFMPEG_PRESET=veryfast` 想省 CPU 改成
   `ultrafast`，或删掉该行用默认。）
3. 重建重启：`cd docker && docker compose up -d --build`
4. 看日志确认：`docker logs -f cmcc-bridge`，应看到
   `[relay:camera] 源编码=... -> 视频模式=copy/transcode` 和带日期的日志。

### Windows

1. 停掉正在运行的桥接（控制面板停止，或结束 bridge/mediamtx 进程）。
2. 备份原项目目录；保留 `windows/runtime`（含 token_cache.json、
   cred.dat、ffmpeg.exe、mediamtx.exe、.venv）。
3. 用本包的 `shared/` 和 `windows/core/start.ps1` 覆盖对应文件；
   删除或改名 `windows/runtime/bridge.exe`（旧打包版，会绕过修复）。
4. 按原方式启动（run.bat / 控制面板），看状态页和日志。

## 回滚方法

- Docker：停容器，把备份目录的 `shared/` 与 `docker/` 文件拷回，
  `docker compose up -d --build`。token/凭据文件没动过，不用重新登录。
- Windows：停桥接，把备份的 `shared/` 与 `windows/core/start.ps1` 拷回，
  按原方式启动（旧 bridge.exe 若已删，从备份 runtime 里拷回即可）。

## 观察指标（状态页 http://NAS或电脑IP:9080/）

- **最近帧**：应始终在几秒内；若涨到 30 秒，看门狗会 kill 并自动重取流，
  「看门狗 kill 次数」+1、「ffmpeg 重启次数」+1，随后最近帧恢复——
  这就是自愈生效，不用人工重启。
- **保活返回码**：正常为 0；连续失败会显示次数，满 3 次自动重登。
- **视频模式/源编码**：确认 copy 还是 transcode，与 CPU 占用对照。
- 日志里搜 `无帧看门狗`、`保活失败`、`5100006`，能定位每次掉线原因；
  若看门狗频繁触发（每小时多次），说明云端流本身经常断，把带时间戳的
  日志发回分析。

## 2026-12-20 二次修复：ffmpeg 启动 5 秒退出循环 + token 缓存变目录

实测现象：源 HEVC 转码，ffmpeg 转发启动约 5 秒就退出、循环重启，
最近帧尚无帧；状态页 Token 缓存「无效/缺失」、video_token 空，
日志报 `token 缓存写入失败 Errno 21 Is a directory: '/app/token_cache.json'`。

查因结论：

- 转码命令本身没问题（本地用 HEVC 2304x1296 + AAC 测试流跑完整命令
  scale/fps/ultrafast/aac copy 正常出帧）。5 秒退出最可能是新版改的
  音频 AAC copy 推 RTSP 与该源流不兼容（旧版是音频重编码），
  但旧版 stderr 被环形保留却不打进主日志，退出原因看不到。
- token_cache.json 变目录是 Docker 单文件挂载经典坑：宿主文件不存在时
  Docker 把它建成目录，缓存永远写不进去。登录取流本身是通的（能探测到
  编码），只是缓存落不了盘、状态页只读文件误报 token 无效。

本版修复：

1. **ffmpeg 退出原因可见**：退出时 stderr 最后几行（脱敏）打进主日志，
   状态页每台新增「ffmpeg 错误」行。
2. **自动降级安全参数**：ffmpeg 启动 15 秒内无帧退出，下次自动改用旧版
   已知可用组合（音频重编码 AAC、无 fps 滤镜）重试，不再死循环。
3. **token 缓存双修**：compose 改挂目录 `./data:/app/data`，缓存放
   `/app/data/token_cache.json`；代码发现缓存路径是目录时自动改用备用
   文件并打印警告；状态页 token 状态以内存登录态为准，不再误报。

### 用户侧要做的（Docker）

1. 停容器：`cd docker && docker compose down`
2. 删掉宿主上被建成的目录：`rm -rf docker/token_cache.json`
   （它是个空目录，删掉没损失；若是文件且有内容先备份）
3. 用新包覆盖 `shared/` 与 `docker/docker-compose.yml`（保留自己的 .env）
4. `docker compose up -d --build`，看日志：应出现最近帧持续更新；
   若仍退出，日志里会有 `ffmpeg: ...` 报错行，状态页也有「ffmpeg 错误」，
   把那几行发回即可定性。

## 2026-12-20 三次修复：Invalid data 真因是 ffprobe 预探测占用直播地址

实测拿到真实报错：token 正常、源 HEVC 转码，ffmpeg 约 4 秒失败，
`[vf#0:0] Invalid data found when processing input`、输出无 packets。

查因结论（更正二次修复的猜测，不是音频 copy 的问题）：

- 上一版为了决定 copy/转码，先用 ffprobe 打开云端 FLV 直播地址探测
  编码，ffmpeg 再打开同一地址。云端直播地址不能被打开两次：第二次
  拿到的是无效/截断数据，于是 Invalid data、无帧退出。旧版从不
  预探测，所以能出画。本地模拟单次有效 URL 复现了同样的报错；
  本地 HEVC FLV 文件上新旧三组参数都能正常出帧，参数本身没问题。

本版修复：

1. **默认命令与旧版逐字一致**：veryfast、crf20、maxrate 6M、音频
   AAC 64k 重编码、不加 rw_timeout、不限帧、不预探测。看门狗只靠
   stderr 解析 frame= + 无帧 kill，不改命令，先保证能出画。
2. **省 CPU 全部改 opt-in**（出画后逐项开、逐项验证）：
   `BRIDGE_FFMPEG_PRESET=ultrafast`、`BRIDGE_FFMPEG_FPS=15`、
   `BRIDGE_AUDIO=copy` 或 `off`、`BRIDGE_VIDEO_MODE=copy`
   （强制直通不探测，仅源 H.264 且不需缩放）、
   `BRIDGE_FFMPEG_RW_TIMEOUT_US=15000000`。
   `BRIDGE_VIDEO_MODE=auto` 现在等同 transcode，不再自动探测；
   真要探测须显式 `BRIDGE_PROBE_SOURCE=1`（自担地址被占用风险）。
   Docker/Windows 默认值已同步改回旧版（transcode/veryfast/0/aac）。
3. **快速无帧退出逐级回退**：先关全部 opt-in 回旧版参数，再放大
   输入探测（probesize/analyzeduration=10M）。
4. **日志增强**：ffmpeg 退出时打印完整命令（URL/token 脱敏）+
   stderr 前 20 行（输入探测段）+ 最后几行；状态页「ffmpeg 错误」
   保留首行关键错误。

### 用户侧要做的（Docker）

1. 用新包覆盖 `shared/` 和 `docker/docker-compose.yml`，保留自己的
   `.env`；**检查 .env 里有没有上一版抄进去的**
   `BRIDGE_VIDEO_MODE=auto`、`BRIDGE_FFMPEG_PRESET=ultrafast`、
   `BRIDGE_FFMPEG_FPS=15`、`BRIDGE_AUDIO=auto`，有就删掉或改回
   transcode/veryfast/0/aac（auto 本身已无害，但其余三项是 opt-in
   优化，先关掉验证出画）。
2. `docker compose up -d --build`，看状态页「最近帧」是否持续几秒内、
   视频模式 transcode。还失败就把日志里 `命令:` 行和 stderr 前 20 行
   发回（已脱敏，可直接发）。
3. 出画稳定后想省 CPU，再逐项打开上面的 opt-in 开关，每开一项
   观察几分钟最近帧和 CPU。

## 2026-12-22 本地新增：状态页访问登录

解决的问题：原先直接访问 `http://IP:9080/` 就能看到摄像头地址、token 状态和日志。

改动：
- 新增 `shared/cmcc-onvif-adapter-master/webauth.py`：独立鉴权模块（凭据解析、
  HttpOnly Cookie 会话、滑动续期、按 IP 失败限流），纯标准库可离线单测。
- `webui.py`：鉴权在 `_authed()` 一处判定；未登录访问 `/` 只返回登录页，
  `/api/status`、`/api/login`、`/api/logout` 返回 401；`/healthz` 保持开放且不含业务信息。
  管理页登录/登出独立为 `/api/auth/login`、`/api/auth/logout`，与「和家亲账号登录」彻底分开。
- `bridge.py`：启动时构造 `WebAuth` 并注入状态页服务，密码来源打印在日志中
  （用户自设密码不打印明文）。
- `docker-compose.yml` / `.env.example` / `windows/core/start.ps1`：透传
  `BRIDGE_WEB_USER / BRIDGE_WEB_PASSWORD / BRIDGE_WEB_PASSWORD_FILE /
  BRIDGE_WEB_SESSION_HOURS / BRIDGE_WEB_AUTH`。

默认行为与用法：
- 默认开启鉴权；账号 `admin`，密码取 `BRIDGE_WEB_PASSWORD`，留空则首次启动
  自动生成 16 位随机密码并持久化到 `docker/data/web_password.txt`（Windows 为
  `windows\runtime\web_password.txt`），启动日志会打印首次密码，重启沿用。
- 会话默认 12 小时、请求滑动续期；同一 IP 连续 5 次密码错误锁定 1 分钟。
- `BRIDGE_WEB_AUTH=0` 可关闭鉴权恢复旧行为（不推荐）。
- 部署到飞牛：`docker/.env` 里加 `BRIDGE_WEB_PASSWORD=你的密码` 后
  `docker compose up -d --build`，然后访问 9080 登录。
