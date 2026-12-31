@echo off
setlocal
cd /d "%~dp0"
title Futures Risk System - Monthly Full Backup
set PYTHONIOENCODING=utf-8

set PY=
where python >nul 2>nul && set PY=python
if not defined PY (
    where python3 >nul 2>nul && set PY=python3
)
if not defined PY (
    echo [ERROR] Python not found. Please install it and add to PATH.
    pause
    exit /b 1
)

%PY% tools\monthly_backup.py
if errorlevel 1 (
    echo.
    echo Monthly backup FAILED. See messages above.
    pause
    exit /b 1
)

endlocal
