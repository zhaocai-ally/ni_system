@echo off
REM ==========================================================
REM  fetch_all_min.bat - wrapper for fetch_all_min.py
REM  Fetches minute bars (5/15/30/60) for ALL symbols.
REM
REM  Why a wrapper: ni.py history --do update --min skips the whole
REM  step when more than 3 symbols are given, so the loop must call
REM  one symbol at a time. fetch_all_min.py does that plus resume.
REM
REM  ASCII-only ON PURPOSE: cmd.exe decodes bytes as the console
REM  code page (GBK on zh-CN). UTF-8 bytes break line boundaries.
REM  CRLF ON PURPOSE: LF-only makes cmd swallow leading characters.
REM  Do NOT re-save this file with Notepad as UTF-8.
REM
REM  Usage:
REM    fetch_all_min.bat                 fetch all (about 30 min)
REM    fetch_all_min.bat --dry-run       show plan, no network
REM    fetch_all_min.bat --limit 5       test on first 5 symbols
REM    fetch_all_min.bat --symbols NI,SS only these
REM    fetch_all_min.bat --periods 60    only 60-min bars
REM ==========================================================
setlocal
cd /d "%~dp0"

python fetch_all_min.py %*
set RC=%ERRORLEVEL%

if "%RC%"=="0" (
  echo.
  echo [OK] all symbols fetched
) else (
  echo.
  echo [!] exit code %RC% - some symbols failed, see summary above
  echo     run again to resume from where it stopped
)

endlocal
pause
