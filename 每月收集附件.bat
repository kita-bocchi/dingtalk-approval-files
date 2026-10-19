@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 钉钉审批附件下载
python dingtalk_approval_files.py
echo.
pause
