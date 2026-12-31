@echo off
setlocal
REM ============================================================
REM   Daily auto update  -  Windows batch
REM   Termux version: daily_update.sh
REM ------------------------------------------------------------
REM   Steps (order matters):
REM     1 Daily bars       all symbols   (Sina, incremental)
REM     2 Minute bars      main symbols  (TqSdk 5/15/30/60, Sina fallback)
REM     2b Contract table  active months + expiry (Sina)
REM     2c TqSdk all       optional, OFF by default (TQ_ALL=1)
REM     2d Fund term       ON by default  (TQ_FUND=0 to disable)
REM     3 Cache rebuild    purge future bars then ATR/corr/slip
REM     4 Holiday calendar local rebuild (CAL_NET=1 to fetch online)
REM     5 Freshness report what is still stale
REM     6 Auto backup      rotated, keeps latest N
REM
REM   Why minute bars come from TqSdk now:
REM     - Sina caps at 1023 bars per period (~4 months).
REM     - TqSdk free returns 8000 per pull (~8x) and merges
REM       cumulatively, so NI0 5-min already reached 9000+.
REM     - One login reused for every symbol, no reconnect.
REM     - If TqSdk fails (not installed / trial ended / no net),
REM       this script falls back to Sina automatically, so the
REM       daily chain never breaks.
REM     - --main is REQUIRED: without it tq.py writes NI2612
REM       (only 205 bars since listing); with it the data lands
REM       on NI0, which is the key every other command reads.
REM
REM   Why this order:
REM     - Cache rebuild purges future bars BEFORE recomputing ATR.
REM       Reversing it bakes polluted bars into ATR (6.3% off).
REM     - Backup runs last so it captures today's updated data.
REM
REM   Windows Task Scheduler:
REM     1. Win+R -> taskschd.msc
REM     2. Create Basic Task -> Daily -> 18:00
REM     3. Action: Start a program -> this .bat file
REM     4. Check "Run whether user is logged on or not"
REM
REM   Tunables (set before running, or pass as env vars):
REM     set DO_MIN=0           skip minute bars
REM     set MIN_SRC=tq         minute source: tq (default) or sina
REM     set MIN_SYMBOLS=NI     comma separated, e.g. NI,SS
REM     set MIN_PERIODS=5,15,30,60
REM     set TQ_ALL=1           also run tq.py update --all (slow)
REM     set TQ_FUND=0          disable daily fund term structure collection
REM     set DO_CACHE=0         skip cache rebuild
REM     set CAL_NET=1          fetch holidays online
REM     set DO_BACKUP=0        skip auto backup
REM     set MAX_AGE=6          skip symbols updated within N hours
REM     set LOCK_MAX_HOURS=3   auto-clear lock older than N hours
REM     set FORCE=1            clear lock immediately, always run
REM   v2.20.1: lock records the owner PID. A dead owner is cleared
REM            automatically, so a crash no longer blocks every
REM            later run with 'Cannot acquire lock'. SKIPPED lines
REM            now carry a timestamp, and check_task.bat judges
REM            only the LAST run (not the whole log).
REM
REM   v2.20.3: data\update.log is OVERWRITE mode. Every run
REM            truncates it and keeps ONE previous copy in
REM            update.log.prev. A monthly all-symbol command is
REM            appended at the END of every run (success or skip),
REM            so check_task.bat's Tail 15 always shows it.
REM
REM   Legacy: USE_TQ=0 is honoured as MIN_SRC=sina.
REM
REM   NOTE: This file must stay CRLF + pure ASCII.
REM         LF-only endings or non-ASCII bytes break cmd.exe.
REM         Do NOT re-save with Notepad: it changes BOTH.
REM         All Python logic lives in tools\update_helper.py, which
REM         keeps this file free of cmd special characters.
REM ============================================================

cd /d "%~dp0"

if "%DO_DAILY%"=="" set DO_DAILY=1
if "%DO_MIN%"=="" set DO_MIN=1
if "%MIN_SYMBOLS%"=="" set MIN_SYMBOLS=NI
if "%MIN_SRC%"=="" set MIN_SRC=tq
if "%MIN_PERIODS%"=="" set MIN_PERIODS=5,15,30,60
if "%TQ_ALL%"=="" set TQ_ALL=0
REM --- v2.27.5: Windows daily chain had NO fund step at all before this.
REM     fund_daily.sh is the Termux/cron side; NiDailyUpdate (this bat) never
REM     called it. Each trading day adds exactly ONE term snapshot, so the
REM     200-sample gate can only be reached if this runs every trading day.
if "%TQ_FUND%"=="" set TQ_FUND=1
if "%USE_TQ%"=="" set USE_TQ=1
if "%DO_CACHE%"=="" set DO_CACHE=1
if "%DO_CALENDAR%"=="" set DO_CALENDAR=1
if "%CAL_NET%"=="" set CAL_NET=0
if "%DO_BACKUP%"=="" set DO_BACKUP=1
if "%DO_CONTRACT%"=="" set DO_CONTRACT=1
if "%CONTRACT_SYMBOLS%"=="" set CONTRACT_SYMBOLS=NI,SS
if "%DO_STATUS%"=="" set DO_STATUS=1
if "%MAX_AGE%"=="" set MAX_AGE=6
if "%LOCK_MAX_HOURS%"=="" set LOCK_MAX_HOURS=3

REM --- legacy switch: USE_TQ=0 forced the old Sina-only path ---
if "%USE_TQ%"=="0" set MIN_SRC=sina

set PY=python
where python >nul 2>nul
if not errorlevel 1 goto havepy
set PY=py -3
where py >nul 2>nul
if not errorlevel 1 goto havepy
echo [X] python not found. Install Python 3.9+ and add to PATH.
exit /b 1

:havepy
set LOCKDIR=data\.update.lock
set HELPER=tools\update_helper.py
set LOG=data\update.log
set FAILEDCOUNT=0

if exist "%HELPER%" goto havehelper
echo [X] Missing helper: %HELPER%
echo     Place update_helper.py into the tools folder.
exit /b 1

:havehelper
if "%FORCE%"=="1" goto clearlock

REM lock-check now clears ghost locks by itself (dead owner PID).
%PY% "%HELPER%" lock-check "%LOCKDIR%" %LOCK_MAX_HOURS%
if errorlevel 1 goto locked
goto takelock

:clearlock
echo [*] FORCE=1 : clearing lock.
echo     NOTE: FORCE stays set in this shell. Remove it after the run
echo     (PowerShell: Remove-Item Env:FORCE) or the mutex is bypassed.
%PY% "%HELPER%" lock-clear "%LOCKDIR%"
goto takelock

:locked
echo [~] Previous run still active within %LOCK_MAX_HOURS%h. Skipping.
echo     To force: set FORCE=1 and rerun.
%PY% "%HELPER%" log-begin "%LOG%"
%PY% "%HELPER%" log-skip "%LOG%" "lock held within %LOCK_MAX_HOURS%h"
exit /b 0

:takelock
%PY% "%HELPER%" lock-take "%LOCKDIR%"
if not errorlevel 1 goto runsteps
echo [~] Cannot acquire lock. Skipping.
%PY% "%HELPER%" log-begin "%LOG%"
%PY% "%HELPER%" log-skip "%LOG%" "cannot acquire lock"
exit /b 0

:runsteps
%PY% "%HELPER%" log-head "%LOG%"

if "%DO_DAILY%"=="0" goto skipdaily
echo --- Daily bars --- >> %LOG%
call :run %PY% ni.py history --do update --max-age %MAX_AGE%

:skipdaily
if "%DO_MIN%"=="0" goto skipmin
for %%S in (%MIN_SYMBOLS%) do call :runmin %%S

REM --- active contract table (main months / expiry) ---
if "%DO_CONTRACT%"=="0" goto skipcontract
for %%S in (%CONTRACT_SYMBOLS%) do (
echo --- Contract table %%S --- >> %LOG%
call :run %PY% ni.py contract --symbol %%S --refresh
)

:skipcontract
:skipmin
if "%TQ_ALL%"=="1" goto dotqall
echo --- TqSdk all symbols: OFF (TQ_ALL=1 to enable) --- >> %LOG%
goto skiptqall

:dotqall
echo --- TqSdk all symbols --- >> %LOG%
call :run %PY% tq.py update --all --periods %MIN_PERIODS%

:skiptqall
if "%DO_CACHE%"=="0" goto skipcache
echo --- Cache rebuild --- >> %LOG%
call :run %PY% ni.py cache --do refresh --days 120

:skipcache
if "%DO_CALENDAR%"=="0" goto skipcal
echo --- Calendar --- >> %LOG%
if "%CAL_NET%"=="1" goto calnet
call :run %PY% ni.py calendar --do refresh --days 120
goto skipcal

:calnet
call :run %PY% ni.py calendar --do refresh --days 120 --net

:skipcal
REM --- freshness report (what is still stale) ---
if "%DO_STATUS%"=="0" goto skipstatus
echo --- Freshness --- >> %LOG%
call :run %PY% ni.py cache --do status

:skipstatus
REM --- non-OHLCV: term structure snapshot (one per trading day) ---
if "%TQ_FUND%"=="0" goto skipfund
echo --- Fund term structure (TQ_FUND=1) --- >> %LOG%
call :runsoft %PY% ni.py fund --do update
:skipfund
if "%DO_BACKUP%"=="0" goto skipbak
echo --- Auto backup --- >> %LOG%
call :run %PY% ni.py autobackup

:skipbak
%PY% "%HELPER%" log-tail "%LOG%" %FAILEDCOUNT%
%PY% "%HELPER%" status data\update.status %FAILEDCOUNT%
%PY% "%HELPER%" lock-clear "%LOCKDIR%"
%PY% "%HELPER%" log-rotate "%LOG%" 3000

echo Done. failed=%FAILEDCOUNT%  log: %LOG%
endlocal
exit /b 0

REM ============================================================
REM  Minute bars: TqSdk first, Sina fallback.
REM  Called as: call :runmin NI
REM  A single source failing must NOT count as a run failure,
REM  so FAILEDCOUNT only grows when BOTH sources fail.
REM ============================================================
:runmin
if "%1"=="" exit /b 0
set MSYM=%1
if /i "%MIN_SRC%"=="sina" goto minsina

echo --- Minute bars %MSYM% (TqSdk %MIN_PERIODS%) --- >> %LOG%
%PY% tq.py update --symbol %MSYM% --main --periods %MIN_PERIODS% >> %LOG% 2>&1
if not errorlevel 1 goto minok

echo     [~] TqSdk unavailable for %MSYM% (not installed / trial ended / no net) >> %LOG%
:minsina
echo --- Minute bars %MSYM% (Sina fallback) --- >> %LOG%
%PY% ni.py history --do update --symbol %MSYM% --min --max-age %MAX_AGE% >> %LOG% 2>&1
if errorlevel 1 goto minfail
echo     [OK] minute %MSYM% via Sina >> %LOG%
exit /b 0

:minok
echo     [OK] minute %MSYM% via TqSdk >> %LOG%
exit /b 0

:minfail
set /a FAILEDCOUNT+=1
echo     [X] FAILED: minute %MSYM% (TqSdk and Sina both failed) >> %LOG%
exit /b 0

:run
%* >> %LOG% 2>&1
if errorlevel 1 goto runfail
echo     [OK] %* >> %LOG%
goto rundone

:runfail
set /a FAILEDCOUNT+=1
echo     [X] FAILED: %* >> %LOG%

:rundone
exit /b 0

REM ============================================================
REM  Optional step: failure is a WARN, NOT a run failure.
REM  fund is incremental sample collection; a missed day does not
REM  corrupt bars / ledger / cache, so it must not turn failed=0
REM  into failed=1 and trigger a false alarm in check_task.bat.
REM ============================================================
:runsoft
%* >> %LOG% 2>&1
if errorlevel 1 goto runsoftfail
echo     [OK] %* >> %LOG%
goto runsoftdone

:runsoftfail
echo     [WARN] optional step failed (NOT counted in failed=): %* >> %LOG%

:runsoftdone
exit /b 0
