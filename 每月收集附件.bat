@echo off
cd /d "%~dp0"
title 钉钉审批附件下载

where python >nul 2>nul
if errorlevel 1 (
    echo.
    echo   没找到 Python，请先双击「一键安装环境.bat」。
    echo.
    pause
    exit /b 1
)

python -c "import requests" >nul 2>nul
if errorlevel 1 (
    echo.
    echo   缺少组件 requests，请先双击「一键安装环境.bat」。
    echo.
    pause
    exit /b 1
)

if not exist "config.ini" (
    echo.
    echo   还没找到 config.ini。
    echo   请把 config.example.ini 复制一份、改名为 config.ini，
    echo   然后填上 app_key 和 app_secret。
    echo.
    pause
    exit /b 1
)

python dingtalk_approval_files.py
echo.
pause
