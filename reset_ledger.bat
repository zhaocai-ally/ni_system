@echo off
REM reset_ledger launcher - DRILL RUN by default (no write).
REM Real run: reset_ledger.bat --yes --principal 28000
cd /d "%~dp0"
python reset_ledger.py %*
echo.
pause
