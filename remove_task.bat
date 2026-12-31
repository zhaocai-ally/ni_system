@echo off
REM ============================================================
REM  NiDailyUpdate uninstaller
REM  ASCII-only on purpose. Lines MUST be CRLF.
REM ============================================================
setlocal
set "TASK=NiDailyUpdate"

echo.
echo   remove scheduled task: %TASK%
echo   ------------------------------------------------------------

schtasks /query /tn "%TASK%" >nul 2>nul
if errorlevel 1 (
    echo   [~] task not found, nothing to remove.
    exit /b 0
)

schtasks /delete /tn "%TASK%" /f
if errorlevel 1 (
    echo   [X] delete failed.
    exit /b 1
)
echo   [OK] removed.
echo.
endlocal
