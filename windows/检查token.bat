@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 检查 jwtoken 状态
echo ============================================================
echo   检查云端是否下发 jwtoken（只读，不推流、不抓包）
echo ============================================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0core\tools\check_token.ps1"
echo.
echo ============================================================
echo   看 STEP 3 里的 jwtoken 那一行：
echo     jwtoken: ''        = 云端没下发，重登录没用
echo     jwtoken: 有内容    = 恢复了，可以正常桥接
echo ============================================================
echo.
pause
