@echo off
REM ============================================================
REM  NiDailyUpdate status checker
REM  ASCII-only on purpose. Lines MUST be CRLF.
REM  Log path follows update_daily.bat: data\update.log
REM ============================================================
setlocal
cd /d "%~dp0"
set "TASK=NiDailyUpdate"
set "LOG=%~dp0data\update.log"
set "LOG2=%~dp0update_daily.log"

echo.
echo   scheduled task status
echo   ============================================================

schtasks /query /tn "%TASK%" >nul 2>nul
if errorlevel 1 (
    echo   [X] task %TASK% is NOT registered.
    echo       install with install_task.bat or install_task.ps1
    exit /b 1
)

REM full dump: do NOT filter by English keywords,
REM schtasks output is localized (Chinese on zh-CN Windows).
schtasks /query /tn "%TASK%" /fo list /v

echo.
echo   last lines of update log
echo   ------------------------------------------------------------

set "USED="
if exist "%LOG%" set "USED=%LOG%"
if not defined USED if exist "%LOG2%" set "USED=%LOG2%"

if not defined USED (
    echo   [~] no log yet.
    echo       expected: %LOG%
    echo.
    echo   [!] "Last Result: 0" does NOT prove the update ran.
    echo       update_daily.bat exits 0 also when it SKIPS
    echo       ^(lock held or cannot acquire lock^).
    echo       Run once by hand to confirm:
    echo         cd /d %~dp0 ^&^& update_daily.bat
    echo       then re-run this checker.
    goto done
)

echo   file: %USED%
if exist "%USED%.prev" echo   previous copy: %USED%.prev
powershell -NoProfile -Command "$f='%USED%'; (Get-Item -LiteralPath $f) | ForEach-Object { '   updated: ' + $_.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss') + '   size: ' + $_.Length + ' bytes' }"
REM The log is UTF-8, but the console code page is GBK on zh-CN Windows.
REM Reading it with the default (ANSI) encoding turns Chinese into mojibake.
REM Do NOT chcp 65001 here: schtasks output is GBK and would then break.
REM So: try UTF-8, fall back to the system encoding when it fails to decode.
powershell -NoProfile -Command "$f='%USED%'; $a=Get-Content -LiteralPath $f -Tail 15 -Encoding UTF8; if ((($a -join '') -match [char]0xFFFD)) { $a=Get-Content -LiteralPath $f -Tail 15; Write-Host '   encoding: system ANSI (UTF-8 decode failed)' } else { Write-Host '   encoding: UTF-8' }; $a"
REM v2.20.1: judge ONLY the last run. Scanning the whole log for
REM 'SKIPPED' used to warn forever after a single forced run.
set "PY=python"
where python >nul 2>nul
if errorlevel 1 set "PY=py -3"
if exist "%~dp0tools\update_helper.py" (
    %PY% "%~dp0tools\update_helper.py" log-verdict "%USED%"
) else (
    echo   [~] missing tools\update_helper.py - cannot judge last run
)

:done
echo.
echo   commands
echo   ------------------------------------------------------------
echo   run now    : schtasks /run /tn %TASK%
echo   run inline : cd /d %~dp0 ^&^& update_daily.bat
echo   remove     : remove_task.bat
echo.
endlocal
