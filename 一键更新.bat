@echo off
cd /d "%~dp0"
title 钉钉审批附件下载 - 一键更新

set "REPO=kita-bocchi/dingtalk-approval-files"
set "BRANCH=main"
set "URL1=https://github.com/%REPO%/archive/refs/heads/%BRANCH%.zip"
set "URL2=https://codeload.github.com/%REPO%/zip/refs/heads/%BRANCH%"

echo ==========================================
echo    钉钉审批附件下载 - 一键更新
echo ==========================================
echo.

if exist ".git" (
    where git >nul 2>nul
    if not errorlevel 1 goto :git_update
)

set "DD_URL1=%URL1%"
set "DD_URL2=%URL2%"
set "DD_DEST=%~dp0"
set "DD_SELF=%~f0"
echo 正在从 GitHub 下载最新版本 ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { [Net.ServicePointManager]::SecurityProtocol = 3072; $zip = Join-Path $env:TEMP ('dd_' + [guid]::NewGuid().ToString('N') + '.zip'); try { (New-Object Net.WebClient).DownloadFile($env:DD_URL1, $zip) } catch { (New-Object Net.WebClient).DownloadFile($env:DD_URL2, $zip) }; $out = Join-Path $env:TEMP ('dd_x_' + [guid]::NewGuid().ToString('N')); New-Item -ItemType Directory -Path $out -Force | Out-Null; if (Get-Command Expand-Archive -ErrorAction SilentlyContinue) { Expand-Archive -LiteralPath $zip -DestinationPath $out -Force } else { $sh = New-Object -ComObject Shell.Application; $sh.NameSpace($out).CopyHere($sh.NameSpace($zip).Items(), 20); $deadline = (Get-Date).AddSeconds(90); do { Start-Sleep -Milliseconds 300; $top = @(Get-ChildItem -LiteralPath $out -Force) } while (($top.Count -eq 0 -or -not (Test-Path (Join-Path $top[0].FullName '.gitignore'))) -and (Get-Date) -lt $deadline) }; $src = Get-ChildItem -LiteralPath $out -Directory | Select-Object -First 1; if ($null -eq $src) { throw 'extract failed' }; Get-ChildItem -LiteralPath $src.FullName -Force | Where-Object { $_.Name -ne (Split-Path $env:DD_SELF -Leaf) } | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $env:DD_DEST -Recurse -Force }; Remove-Item -LiteralPath $out -Recurse -Force -ErrorAction SilentlyContinue; Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue } catch { Write-Host ('ERROR: ' + $_.Exception.Message); exit 1 }"
if errorlevel 1 goto :fail
echo.
echo   更新完成，程序文件已是最新版本。
goto :done

:git_update
echo 检测到 Git 仓库，正在拉取最新版本 ...
git -c safe.directory=* pull --ff-only
if errorlevel 1 goto :git_fail
echo.
echo   更新完成，程序文件已是最新版本。
goto :done

:git_fail
echo.
echo   更新失败：可能是网络问题，或本地文件被改动导致无法合并。
echo   请稍后重试；如果还是不行，把上面的提示截图发给管理员。
pause
exit /b 1

:fail
echo.
echo   更新失败：可能是网络问题，或者电脑无法访问 GitHub。
echo   请稍后重试；如果还是不行，把上面的提示截图发给管理员。
pause
exit /b 1

:done
echo.
echo 提醒：config.ini、缓存和已下载的审批附件都不会被改动。
echo 现在可以双击「每月收集附件.bat」继续使用。
pause
exit /b 0
