<#
.SYNOPSIS
  Runs BuzzFlow as an autonomous agent on this PC using Windows Task Scheduler.

.DESCRIPTION
  Registers seven tasks under Task Scheduler > BuzzFlow, for the current user:
    Evening Run      Mon-Fri 18:30 and 21:30 (retry). Swing picks and paper trades,
                     portfolio (SIP installments, snapshot, checks) and IPO watch,
                     sent to Telegram. Runs as soon as possible if the PC was off.
    IPO Midday       Mon-Fri 14:30. IPOs closing that day: apply now, or apply but hold the UPI mandate.
    IPO Final Call   Mon-Fri 16:08. After institutional bids lock at 4 pm: approve or cancel
                     the UPI mandate before 5 pm.
    IPO Snapshots    Mon-Fri 10:30 to 17:00, every 30 min. Quietly stores live subscription.
    Monthly Retrain  Saturdays 11:00; retrains only if the last retrain is 28+ days old,
                     and keeps the old model if the new one tests worse.
    Telegram Bot     At logon; answers /portfolio /ipo /picks /trades /record /run ...
    Dashboard        At logon; http://localhost:5000 (this PC only).
  All tasks run hidden (pythonw) and only while you are logged in.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1
  powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1 -Uninstall
#>
param([switch]$Uninstall)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$TaskPath = "\BuzzFlow\"

if ($Uninstall) {
    Get-ScheduledTask -TaskPath $TaskPath -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-ScheduledTask -TaskPath $TaskPath -TaskName $_.TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskPath $TaskPath -TaskName $_.TaskName -Confirm:$false
    }
    Write-Host "Removed all BuzzFlow scheduled tasks."
    return
}

$Pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $Pyw) { throw "pythonw.exe not found on PATH. Install Python 3.11+ first." }
if (-not (Test-Path (Join-Path $Root "models\swing_lgbm.txt"))) {
    throw "No trained model in models\. Run once: python -m swing.backtest --rebuild"
}
if (-not (Test-Path (Join-Path $Root "models\ipo_meta.json"))) {
    Write-Warning "No IPO model yet: IPO alerts stay off until you run: python -m ipo.dataset; python -m ipo.model"
}
if (-not (Test-Path (Join-Path $Root ".env"))) {
    Write-Warning ".env not found: Telegram messages will be disabled until you create it."
}
if ((Get-TimeZone).Id -ne "India Standard Time") {
    Write-Warning "PC time zone is not IST; schedule times below are in your local time."
}

$User = "$env:USERDOMAIN\$env:USERNAME"
$Principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited

function New-PyAction([string]$Arguments) {
    New-ScheduledTaskAction -Execute $Pyw -Argument $Arguments -WorkingDirectory $Root
}

$Weekdays = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"
$JobSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1)
$RetrainSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$ServiceSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)

$SnapshotSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$SnapshotTrigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Weekdays -At "10:30"
$SnapshotTrigger.Repetition = (New-ScheduledTaskTrigger -Once -At "10:30" `
    -RepetitionInterval (New-TimeSpan -Minutes 30) -RepetitionDuration (New-TimeSpan -Hours 6 -Minutes 35)).Repetition

$tasks = @(
    @{ Name = "Evening Run"; Args = "-m swing.agent daily"; Settings = $JobSettings
       Triggers = @((New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Weekdays -At "18:30"),
                    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Weekdays -At "21:30"))
       Desc = "BuzzFlow: update prices, follow paper trades, publish next-session picks (idempotent)." },
    @{ Name = "IPO Midday"; Args = "-m swing.agent ipo-midday"; Settings = $JobSettings
       Triggers = @(New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Weekdays -At "14:30")
       Desc = "BuzzFlow: IPOs closing today - apply now, or apply but hold the UPI mandate." },
    @{ Name = "IPO Final Call"; Args = "-m swing.agent ipo-final"; Settings = $JobSettings
       Triggers = @(New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Weekdays -At "16:08")
       Desc = "BuzzFlow: final IPO call after institutional bids lock at 4 pm." },
    @{ Name = "IPO Snapshots"; Args = "-m swing.agent ipo-snapshot"; Settings = $SnapshotSettings
       Triggers = @($SnapshotTrigger)
       Desc = "BuzzFlow: store live IPO subscription every 30 minutes while bidding is open." },
    @{ Name = "Monthly Retrain"; Args = "-m swing.agent retrain --if-due"; Settings = $RetrainSettings
       Triggers = @(New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At "11:00")
       Desc = "BuzzFlow: retrain the model every 28 days; keeps the old one if the new one tests worse." },
    @{ Name = "Telegram Bot"; Args = "telegram_bot.py"; Settings = $ServiceSettings
       Triggers = @(New-ScheduledTaskTrigger -AtLogOn -User $User)
       Desc = "BuzzFlow: Telegram command bot." },
    @{ Name = "Dashboard"; Args = "dashboard\app.py"; Settings = $ServiceSettings
       Triggers = @(New-ScheduledTaskTrigger -AtLogOn -User $User)
       Desc = "BuzzFlow: dashboard at http://localhost:5000 (this PC only)." }
)

foreach ($t in $tasks) {
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $t.Name -Action (New-PyAction $t.Args) `
        -Trigger $t.Triggers -Settings $t.Settings -Principal $Principal -Description $t.Desc -Force | Out-Null
    Write-Host ("Registered  BuzzFlow\{0}" -f $t.Name)
}

# Start the always-on parts now instead of waiting for the next logon.
Start-ScheduledTask -TaskPath $TaskPath -TaskName "Telegram Bot"
Start-ScheduledTask -TaskPath $TaskPath -TaskName "Dashboard"

Write-Host ""
Write-Host "BuzzFlow agent installed. Dashboard: http://localhost:5000  Logs: $Root\logs\agent.log"
Write-Host "Next evening run:" (Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName "Evening Run").NextRunTime
