@echo off
REM ============================================================
REM  NiDailyUpdate installer  -  run update_daily.bat daily at 18:00
REM  ASCII-only on purpose (cmd.exe + GBK console). Do NOT save as UTF-8.
REM  Lines MUST be CRLF. LF-only breaks cmd parsing.
REM ============================================================
setlocal

set "ROOT=C:\Users\cai\Documents\ni_system"
set "BAT=%ROOT%\update_daily.bat"
set "TASK=NiDailyUpdate"
set "TASKTIME=18:00"

echo.
echo   install scheduled task
echo   ------------------------------------------------------------
echo   root    %ROOT%
echo   script  %BAT%
echo   task    %TASK%   daily at %TASKTIME%
echo.

if not exist "%BAT%" (
    echo   [X] script not found: %BAT%
    echo       edit ROOT at the top of this file and retry.
    exit /b 1
)

schtasks /create /tn "%TASK%" /tr "%BAT%" /sc daily /st %TASKTIME% /f
if errorlevel 1 (
    echo   [X] schtasks failed. Try install_task.ps1 instead:
    echo       powershell -ExecutionPolicy Bypass -File install_task.ps1
    exit /b 1
)

echo.
echo   [OK] registered: %TASK%
echo.
echo   verify  ^>  check_task.bat
echo   test    ^>  schtasks /run /tn %TASK%
echo   remove  ^>  remove_task.bat
echo.
echo   NOTE: PC must be ON and logged in at %TASKTIME%.
echo         update_daily.bat does "cd /d %%~dp0" itself, so the
echo         working directory is safe even though schtasks starts
echo         from System32.
echo.
endlocal
