@echo off
cd /d "%~dp0"
title 钉钉审批附件下载 - 一键更新

set "REPO=kita-bocchi/dingtalk-approval-files"
set "BRANCH=main"
set "GH=https://github.com/%REPO%/archive/refs/heads/%BRANCH%.zip"

echo ==========================================
echo    钉钉审批附件下载 - 一键更新
echo ==========================================
echo.

if exist ".git" (
    where git >nul 2>nul
    if not errorlevel 1 goto :git_update
)
goto :zip_update

:git_update
echo 检测到 Git 仓库，正在拉取最新版本 ...
git -c safe.directory=* pull --ff-only
if not errorlevel 1 goto :git_success
echo.
echo  直接拉取失败，改用国内镜像下载更新 ...

:zip_update
set "DD_URL1=%GH%"
set "DD_URL2=https://codeload.github.com/%REPO%/zip/refs/heads/%BRANCH%"
set "DD_URL3=https://ghfast.top/%GH%"
set "DD_URL4=https://gh-proxy.com/%GH%"
set "DD_URL5=https://ghproxy.net/%GH%"
set "DD_URL6=https://ghproxy.cc/%GH%"
set "DD_URL7=https://github.moeyy.xyz/%GH%"
set "DD_DEST=%~dp0"
set "DD_SELF=%~f0"
echo 正在下载最新版本（GitHub 直连不通会自动切换国内镜像）...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { [Net.ServicePointManager]::SecurityProtocol = 3072; $zip = Join-Path $env:TEMP ('dd_' + [guid]::NewGuid().ToString('N') + '.zip'); $urls = @($env:DD_URL1,$env:DD_URL2,$env:DD_URL3,$env:DD_URL4,$env:DD_URL5,$env:DD_URL6,$env:DD_URL7); $got = $false; for ($i = 0; $i -lt $urls.Length; $i++) { $u = $urls[$i]; if (-not $u) { continue }; Write-Host ('Trying download source ' + ($i + 1) + '/' + $urls.Length + ' ...'); try { if (Get-Command Invoke-WebRequest -ErrorAction SilentlyContinue) { Invoke-WebRequest -Uri $u -OutFile $zip -UseBasicParsing -TimeoutSec 15 -ErrorAction Stop } else { (New-Object Net.WebClient).DownloadFile($u, $zip) }; if ((Test-Path -LiteralPath $zip) -and ((Get-Item -LiteralPath $zip).Length -gt 10000)) { $b = [IO.File]::ReadAllBytes($zip); if ($b.Length -gt 2 -and $b[0] -eq 80 -and $b[1] -eq 75) { $got = $true; break } } } catch { }; try { Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue } catch { } }; if (-not $got) { throw 'all download sources failed' }; $out = Join-Path $env:TEMP ('dd_x_' + [guid]::NewGuid().ToString('N')); New-Item -ItemType Directory -Path $out -Force | Out-Null; if (Get-Command Expand-Archive -ErrorAction SilentlyContinue) { Expand-Archive -LiteralPath $zip -DestinationPath $out -Force } else { $sh = New-Object -ComObject Shell.Application; $sh.NameSpace($out).CopyHere($sh.NameSpace($zip).Items(), 20); $deadline = (Get-Date).AddSeconds(90); do { Start-Sleep -Milliseconds 300; $top = @(Get-ChildItem -LiteralPath $out -Force) } while (($top.Count -eq 0 -or -not (Test-Path (Join-Path $top[0].FullName '.gitignore'))) -and (Get-Date) -lt $deadline) }; $src = Get-ChildItem -LiteralPath $out -Directory | Select-Object -First 1; if ($null -eq $src) { throw 'extract failed' }; Get-ChildItem -LiteralPath $src.FullName -Force | Where-Object { $_.Name -ne (Split-Path $env:DD_SELF -Leaf) } | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $env:DD_DEST -Recurse -Force }; Remove-Item -LiteralPath $out -Recurse -Force -ErrorAction SilentlyContinue; Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue } catch { Write-Host ('ERROR: ' + $_.Exception.Message); exit 1 }"
if errorlevel 1 goto :fail
goto :zip_success

:git_success
echo.
echo   更新完成，程序文件已是最新版本。
goto :done

:zip_success
echo.
echo   更新完成，程序文件已是最新版本。
goto :done

:fail
echo.
echo   更新失败：GitHub 直连和国内镜像都没下载成功。
echo   请检查网络后重试；如果还是不行，把上面的提示截图发给管理员。
pause
exit /b 1

:done
echo.
echo 提醒：config.ini、缓存和已下载的审批附件都不会被改动。
echo 现在可以双击「每月收集附件.bat」继续使用。
pause
exit /b 0
