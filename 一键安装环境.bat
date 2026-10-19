@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 钉钉审批附件下载 - 一键安装环境
setlocal enabledelayedexpansion

set "PIP_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple"
set "PIP_MIRROR2=https://mirrors.aliyun.com/pypi/simple/"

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
goto :install_pkg

:no_python
echo [1/3] 没有找到可用的 Python。
echo.
where winget >nul 2>nul
if errorlevel 1 goto :manual_install

echo   检测到系统自带 winget，可以自动安装 Python 3.12。
choice /c YN /n /m "  现在自动安装吗？(Y=自动 / N=手动)"
if errorlevel 2 goto :manual_install

echo.
echo   正在安装 Python 3.12，几分钟左右，请不要关窗口 ...
winget install --id Python.Python.3.12 -e --scope user --accept-source-agreements --accept-package-agreements
echo.
echo   安装结束。请关闭这个窗口后重新双击本文件，继续装依赖。
echo.
pause
exit /b 0

:manual_install
echo   请手动安装 Python 3：https://www.python.org/downloads/
echo   安装时务必勾选 "Add Python to PATH"，装完重新双击本文件。
echo.
pause
exit /b 1

:install_pkg
echo [2/3] 检查 pip ...
python -m pip --version >nul 2>nul
if errorlevel 1 (
    echo       pip 不可用，尝试修复 ...
    python -m ensurepip --upgrade
)

echo.
echo [3/3] 安装 requests（清华镜像）...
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

echo.
echo 正在验证安装结果 ...
python -c "import requests;print('      requests 版本:', requests.__version__)"
if errorlevel 1 (
    echo.
    echo   安装没有成功。请把这个窗口截图发给管理员。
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
