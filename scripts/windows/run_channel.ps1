# Called by Task Scheduler. One channel per task, one log per run. Never needs Claude open.
param([Parameter(Mandatory = $true)] [string]$Channel, [string]$Command = "run")
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $root
New-Item -ItemType Directory -Force "data\logs" | Out-Null
$log = "data\logs\$Channel-$(Get-Date -Format yyyyMMdd-HHmmss).log"
$env:PYTHONUTF8 = "1"
& "$root\.venv\Scripts\python.exe" -m yan $Command -c $Channel *>> $log
exit $LASTEXITCODE
