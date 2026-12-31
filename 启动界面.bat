@echo off
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title FuturesRisk NI - Local UI

REM ASCII-only on purpose: cmd.exe parses .bat with the local codepage
REM (GBK on Chinese Windows). A UTF-8 batch containing CJK plus a
REM mid-file "chcp 65001" corrupts the byte offsets and breaks parsing.
REM Chinese messages are printed by Python instead (WriteConsoleW,
REM unaffected by console codepage).

set PY=
where python >nul 2>nul && set PY=python
if not defined PY (
    where python3 >nul 2>nul && set PY=python3
)
if not defined PY (
    echo [ERROR] Python not found. Install Python and add it to PATH.
    echo.
    pause
    exit /b 1
)

echo Starting local UI server ^(interpreter: %PY%^) ...
echo Browser opens automatically; if already running it reuses that page.
echo The real address is shown below as "Address:".
echo Close this window to stop the service.
echo.

%PY% ui\ui_server.py --port 8765

echo.
echo Service stopped.
pause
