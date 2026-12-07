# Registers one daily Windows scheduled task per channel (current user, runs only when logged on,
# so Ollama and the GPU are available). Re-run after adding a channel.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\register_tasks.ps1 -Time 03:17
param([string]$Time = "03:17", [string]$StatsTime = "04:41")
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$runner = Join-Path $PSScriptRoot "run_channel.ps1"
Get-ChildItem "$root\channels" -Directory | Where-Object { Test-Path "$($_.FullName)\channel.toml" } | ForEach-Object {
  $slug = $_.Name
  foreach ($job in @(@{n = "YAN-$slug"; c = "run"; t = $Time }, @{n = "YAN-$slug-stats"; c = "stats"; t = $StatsTime })) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
      -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$runner`" -Channel $slug -Command $($job.c)"
    $trigger = New-ScheduledTaskTrigger -Daily -At $job.t
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $job.n -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "registered $($job.n) at $($job.t)"
  }
}
