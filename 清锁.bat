@echo off
REM Clear the daily-update lock (use when a previous run was killed).
REM CRLF + ASCII only.
cd /d "%~dp0"
if exist "data\.update.lock" (
    rmdir /s /q "data\.update.lock"
    echo [OK] Lock cleared.
) else (
    echo [~] No lock found. Nothing to do.
)
pause
