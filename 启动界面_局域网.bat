@echo off
cd /d "%~dp0"
title Futures Risk System - LAN (0.0.0.0:8765)

set PY=
where python >nul 2>nul && set PY=python
if not defined PY (
    where python3 >nul 2>nul && set PY=python3
)
if not defined PY (
    echo   [ERROR] Python not found. Please install it and add to PATH.
    echo.
    pause
    exit /b 1
)

echo.
echo   Using interpreter: %PY%
echo   Listen on ALL interfaces, port 8765.
echo   An access token will be printed below - needed for phone/other devices.
echo   Close this window to stop the service.
echo.

%PY% ui\ui_server.py --host 0.0.0.0 --port 8765

echo.
echo   Service stopped.
pause
