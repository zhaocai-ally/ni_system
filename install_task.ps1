# NiDailyUpdate - register Windows scheduled task for update_daily.bat
# Usage (PowerShell):
#   powershell -ExecutionPolicy Bypass -File install_task.ps1
# ASCII only on purpose: avoids codepage / unzip encoding issues.

$ErrorActionPreference = "Stop"

$ROOT = "C:\Users\cai\Documents\ni_system"
$BAT  = Join-Path $ROOT "update_daily.bat"
$TASK = "NiDailyUpdate"
$TIME = "18:00"

if (-not (Test-Path $BAT)) {
    Write-Host "[X] script not found: $BAT" -ForegroundColor Red
    Write-Host "    fix ROOT at the top of this file, then retry." -ForegroundColor Red
    exit 1
}

Write-Host "root   : $ROOT"
Write-Host "script : $BAT"
Write-Host "task   : $TASK  daily at $TIME"
Write-Host ""

try {
    $act = New-ScheduledTaskAction -Execute $BAT -WorkingDirectory $ROOT
    $trg = New-ScheduledTaskTrigger -Daily -At $TIME
    $set = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -RestartCount 1 -RestartInterval (New-TimeSpan -Minutes 10)

    Register-ScheduledTask -TaskName $TASK -Action $act -Trigger $trg `
        -Settings $set -Description "NI system daily data update at 18:00" -Force | Out-Null

    Write-Host "[OK] registered (PowerShell): $TASK" -ForegroundColor Green
} catch {
    Write-Host "[!] PowerShell registration failed: $($_.Exception.Message)" -ForegroundColor Yellow
    Write-Host "    fallback: schtasks (no StartWhenAvailable, no WorkingDirectory)" -ForegroundColor Yellow
    & schtasks /create /tn $TASK /tr $BAT /sc daily /st $TIME /f
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[X] schtasks also failed." -ForegroundColor Red
        exit 1
    }
    Write-Host "[OK] registered (schtasks): $TASK" -ForegroundColor Green
}

Write-Host ""
Write-Host "verify : schtasks /query /tn $TASK /fo list /v"
Write-Host "or run : check_task.bat"
Write-Host "test   : schtasks /run /tn $TASK"
Write-Host ""
Write-Host "NOTE: the PC must be powered on and logged in at $TIME."
Write-Host "      StartWhenAvailable = missed runs are retried after next boot."
