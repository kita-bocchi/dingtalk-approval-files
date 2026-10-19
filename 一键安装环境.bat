@echo off
cd /d "%~dp0"
title 钉钉审批附件下载 - 一键安装环境
setlocal enabledelayedexpansion

set "PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple"
set "PIP_MIRROR2=https://mirrors.aliyun.com/pypi/simple/"
set "WHEELS=%~dp0wheels"

echo ==========================================
echo    钉钉审批附件下载 - 一键安装环境
echo ==========================================
echo.

where python >nul 2>nul
if errorlevel 1 goto :no_python
python -V >nul 2>nul
if errorlevel 1 goto :no_python

for /f "delims=" %%v in ('python -V 2^>^&1') do set "PYVER=%%v"
echo [1/3] 已找到 !PYVER!
for /f "delims=" %%p in ('python -c "import sys;print(sys.executable)" 2^>^&1') do echo       位置：%%p
echo.
goto :check_pip

:no_python
echo [1/3] 没有找到可用的 Python。
echo.
echo   可能没装，或者装的时候没勾选 "Add Python to PATH"。
echo.
echo   Windows 7 请装 Python 3.8.10（3.9 以后不支持 Win7）：
echo   https://www.python.org/downloads/release/python-3810/
echo   安装时务必勾选 "Add Python to PATH"，装完重新双击本文件。
echo.
pause
exit /b 1

:check_pip
echo [2/3] 检查 pip ...
python -m pip --version >nul 2>nul
if errorlevel 1 (
    echo       pip 不可用，尝试修复 ...
    python -m ensurepip
)

echo.
echo [3/3] 安装 requests ...
if exist "%WHEELS%\requests-2.31.0-py3-none-any.whl" (
    echo       发现自带的离线安装包，先离线安装（不需要联网）...
    python -m pip install --no-index --find-links "%WHEELS%" requests
    if not errorlevel 1 goto :verify
    echo       离线安装没成功，改试在线镜像 ...
)

python -m pip install requests -i %PIP_MIRROR% --trusted-host pypi.tuna.tsinghua.edu.cn
if errorlevel 1 (
    echo.
    echo       清华镜像没成功，换阿里云镜像重试 ...
    python -m pip install requests -i %PIP_MIRROR2% --trusted-host mirrors.aliyun.com
)
if errorlevel 1 (
    echo.
    echo       还是失败，改为装到当前用户目录再试一次 ...
    python -m pip install --user requests -i %PIP_MIRROR%
)

:verify
echo.
echo 正在验证安装结果 ...
python -c "import requests;print('requests version:', requests.__version__)"
if errorlevel 1 (
    echo.
    echo   安装没有成功。
    echo   请把下面两条命令的输出截图发给管理员：
    echo     python -V
    echo     python -m pip -V
    echo.
    pause
    exit /b 1
)

echo.
echo ==========================================
echo    安装完成，现在可以双击「每月收集附件.bat」
echo ==========================================
echo.
if not exist "config.ini" (
    echo   提醒：还没建 config.ini。
    echo   请把 config.example.ini 复制一份、改名为 config.ini，
    echo   然后填上 app_key 和 app_secret。
    echo.
)
pause
