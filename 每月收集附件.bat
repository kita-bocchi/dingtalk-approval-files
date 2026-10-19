@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 钉钉审批附件下载

where python >nul 2>nul
if errorlevel 1 (
    echo.
    echo   没找到 Python，请先安装 Python 3：
    echo   https://www.python.org/downloads/
    echo   安装时务必勾选 "Add Python to PATH"
    echo.
    pause
    exit /b 1
)

python -c "import requests" >nul 2>nul
if errorlevel 1 (
    echo.
    echo   第一次使用，正在安装需要的组件 requests ...
    python -m pip install requests
    echo.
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
