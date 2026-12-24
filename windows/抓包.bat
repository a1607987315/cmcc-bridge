@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 和家亲抓包 - 抓取 jwtoken 来源
echo ============================================================
echo   和家亲抓包工具  -  找出云端新的 jwtoken 来源
echo ============================================================
echo.
echo   [1] 本机局域网 IP（手机代理填这个）:
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /C:"IPv4"') do echo       %%a
echo.
echo   [2] 代理端口: 8080
echo.
echo   操作步骤:
echo     1. 手机连到和电脑同一个 WiFi
echo     2. 手机 WiFi 设置里, 手动代理填上面 IP, 端口 8080
echo     3. 手机浏览器打开  http://mitm.it  安装证书并信任
echo     4. 打开和家亲 App, 点开这个摄像头的实时画面, 等几秒
echo     5. 看到下面出现 ★重点 后, 按 Ctrl+C 停止
echo.
echo   抓到的流量保存在: core\tools\capture_log.jsonl
echo ============================================================
echo.
pause
"C:\python312\Scripts\mitmdump.exe" -p 8080 --ssl-insecure -s "%~dp0core\tools\capture_token.py"
echo.
echo 抓包已停止。请把 core\tools\capture_log.jsonl 发给分析者。
pause
