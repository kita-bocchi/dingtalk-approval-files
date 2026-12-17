@echo off
cd /d "%~dp0"
title 钉钉审批附件下载 - 一键更新

echo ==========================================
echo    钉钉审批附件下载 - 一键更新
echo ==========================================
echo.

where python >nul 2>nul
if errorlevel 1 goto :no_python
python -c "import requests" >nul 2>nul
if errorlevel 1 goto :no_requests
if not exist "update_helper.py" goto :no_helper

if exist ".git" (
    where git >nul 2>nul
    if not errorlevel 1 goto :git_update
)
goto :py_update

:git_update
echo 检测到 Git 仓库，正在拉取最新版本 ...
git -c safe.directory=* pull --ff-only
if not errorlevel 1 goto :success
echo.
echo  直接拉取失败，改用国内镜像下载更新 ...

:py_update
echo 正在下载最新版本（GitHub 直连不通会自动切换国内镜像）...
python update_helper.py
if errorlevel 1 goto :fail
pause
exit /b 0

:success
echo.
echo   更新完成，程序文件已是最新版本。
echo.
echo 提醒：config.ini、缓存和已下载的审批附件都不会被改动。
echo 现在可以双击「每月收集附件.bat」继续使用。
pause
exit /b 0

:no_python
echo 没有找到 Python，请先双击「一键安装环境.bat」装好环境再更新。
pause
exit /b 1

:no_requests
echo 缺少组件 requests，请先双击「一键安装环境.bat」装好环境再更新。
pause
exit /b 1

:no_helper
echo 找不到 update_helper.py，更新文件不完整，请重新解压最新的分发包。
pause
exit /b 1

:fail
echo.
echo   更新失败：请检查网络后重试；如果还是不行，把上面的提示截图发给管理员。
pause
exit /b 1
