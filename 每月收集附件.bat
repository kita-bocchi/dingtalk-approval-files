@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo.
echo   正在收集本月「二次分配材料审批」的附件 ...
echo.
python dingtalk_approval_files.py
echo.
echo   按任意键关闭窗口
pause >nul
