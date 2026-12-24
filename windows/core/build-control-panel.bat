@echo off
chcp 65001 >nul
setlocal

set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
    echo C# compiler not found.
    pause
    exit /b 1
)

"%CSC%" /nologo /target:winexe /optimize+ /out:"%~dp0..\control-panel.exe" /r:System.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Management.dll "%~dp0control-panel.cs"

if errorlevel 1 (
    echo.
    echo ===== Build FAILED - 请截图上面的错误信息反馈 =====
    echo.
    pause
    exit /b 1
)

echo.
echo ===== Build OK: %~dp0..\control-panel.exe =====
echo.
pause
