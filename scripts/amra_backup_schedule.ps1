<#
.SYNOPSIS
    Schedule and run AMRA production backups with Windows Task Scheduler.

.DESCRIPTION
    install   Register (or replace) a daily Scheduled Task that runs the online
              AMRA backup via scripts\amra_backup.py and appends to a log file.
    status    Show the registered task state, last run, and next run.
    run       Execute the backup now (also used by the Scheduled Task action).
    uninstall Remove the Scheduled Task.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\amra_backup_schedule.ps1 -Action install

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\amra_backup_schedule.ps1 -Action install -At 03:30 -Keep 14

.NOTES
    Requires Windows PowerShell 5.1+ or PowerShell 7+, the ScheduledTasks
    module, Docker CLI, and Python. Backups intentionally exclude secrets
    such as .env.production.
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('install', 'uninstall', 'status', 'run')]
    [string]$Action = 'status',

    [ValidateNotNullOrEmpty()]
    [string]$TaskName = 'AMRA Production Backup',

    [ValidatePattern('^\d{2}:\d{2}$')]
    [string]$At = '02:00',

    [ValidateRange(1, 365)]
    [int]$Keep = 7,

    [string]$LogPath = ''
)

$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$BackupScript = Join-Path $RepoRoot 'scripts\amra_backup.py'
if ([string]::IsNullOrWhiteSpace($LogPath)) {
    $LogPath = Join-Path $RepoRoot 'backups\scheduled_backup.log'
}

function Resolve-Executable {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [string[]]$Fallbacks = @()
    )
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($candidate in $Fallbacks) {
        if ($candidate -and (Test-Path $candidate)) { return $candidate }
    }
    return $null
}

function Get-DockerExecutable {
    return Resolve-Executable -Name 'docker' -Fallbacks @(
        'C:\Program Files\Docker\Docker\resources\bin\docker.exe',
        (Join-Path $env:LOCALAPPDATA 'Docker\resources\bin\docker.exe')
    )
}

function Get-PythonExecutable {
    return Resolve-Executable -Name 'python' -Fallbacks @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe')
    )
}

function Ensure-Directory {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path -Path $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Write-LogLine {
    param([Parameter(Mandatory = $true)][string]$Message)
    $stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    Add-Content -Path $LogPath -Value "[$stamp] $Message" -Encoding UTF8
}

function Invoke-BackupRun {
    if (-not (Test-Path -Path $BackupScript)) {
        throw "Backup script not found: $BackupScript"
    }
    $docker = Get-DockerExecutable
    if (-not $docker) {
        throw 'Docker CLI not found. Start Docker Desktop or add docker to PATH.'
    }
    $python = Get-PythonExecutable
    if (-not $python) {
        throw 'Python executable not found. Install Python 3.11+ or add it to PATH.'
    }

    Ensure-Directory -Path (Split-Path -Parent $LogPath)
    Ensure-Directory -Path (Join-Path $RepoRoot 'backups')
    $env:Path = (Split-Path -Parent $docker) + ';' + $env:Path
    Set-Location -LiteralPath $RepoRoot

    Write-LogLine "Starting AMRA backup (keep=$Keep, docker=$docker, python=$python)"
    try {
        $output = & $python $BackupScript backup --keep $Keep 2>&1
        $exitCode = $LASTEXITCODE
        if ($output) {
            Add-Content -Path $LogPath -Value ($output | ForEach-Object { "$_" }) -Encoding UTF8
        }
    }
    catch {
        Write-LogLine "Backup failed with exception: $($_.Exception.Message)"
        throw
    }
    Write-LogLine "AMRA backup finished with exit code $exitCode"
    if ($exitCode -ne 0) {
        throw "AMRA backup failed with exit code $exitCode (see $LogPath)"
    }
}

function Get-TaskSchedulerAvailable {
    return [bool](Get-Command Register-ScheduledTask -ErrorAction SilentlyContinue) -and
           [bool](Get-Command Get-ScheduledTask -ErrorAction SilentlyContinue)
}

function Install-ScheduledBackup {
    if (-not (Get-TaskSchedulerAvailable)) {
        throw 'ScheduledTasks module is unavailable. Run this on Windows with Task Scheduler enabled.'
    }
    $powershell = Resolve-Executable -Name 'powershell.exe' -Fallbacks @(
        (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe')
    )
    if (-not $powershell) {
        throw 'powershell.exe not found.'
    }
    Ensure-Directory -Path (Split-Path -Parent $LogPath)
    New-Item -ItemType Directory -Path (Join-Path $RepoRoot 'backups') -Force | Out-Null

    $arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden ' +
                 "-File `"$PSCommandPath`" -Action run -Keep $Keep -LogPath `"$LogPath`""
    $taskAction = New-ScheduledTaskAction -Execute $powershell -Argument $arguments -WorkingDirectory $RepoRoot
    try {
        $trigger = New-ScheduledTaskTrigger -Daily -At $At
    }
    catch {
        throw "Invalid -At value '$At'. Expected HH:mm between 00:00 and 23:59."
    }
    $settings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    $description = "Daily online AMRA production backup (SQLite named volume + processed_data + data/raw, keep $Keep archives). Log: $LogPath"

    $task = Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $taskAction `
        -Trigger $trigger `
        -Settings $settings `
        -Description $description `
        -Force
    Write-Output "Registered scheduled task '$($task.TaskName)' daily at $At (keep=$Keep)."
    Write-Output "  Repository: $RepoRoot"
    Write-Output "  Log file:   $LogPath"
    Write-Output "  Run now:    powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Action run"
}

function Show-ScheduledBackupStatus {
    if (-not (Get-TaskSchedulerAvailable)) {
        Write-Output 'ScheduledTasks module is unavailable; cannot query Task Scheduler.'
        return
    }
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Output "Scheduled task '$TaskName' is not registered."
        return
    }
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Output "Task:      $($task.TaskName)"
    Write-Output "State:     $($task.State)"
    Write-Output "Last run:  $($info.LastRunTime)"
    Write-Output "Result:    $($info.LastTaskResult)"
    Write-Output "Next run:  $($info.NextRunTime)"
}

function Uninstall-ScheduledBackup {
    if (-not (Get-TaskSchedulerAvailable)) {
        Write-Output 'ScheduledTasks module is unavailable; nothing to remove.'
        return
    }
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Output "Scheduled task '$TaskName' is not registered."
        return
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed scheduled task '$TaskName'."
}

switch ($Action) {
    'install'   { Install-ScheduledBackup }
    'status'    { Show-ScheduledBackupStatus }
    'run'       { Invoke-BackupRun }
    'uninstall' { Uninstall-ScheduledBackup }
}
