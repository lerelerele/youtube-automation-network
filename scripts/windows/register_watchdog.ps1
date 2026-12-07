# 02-12-2026 (dueño): vigilante de la fábrica (aviso + reinicio controlado) y sync diario de Analytics.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\register_watchdog.ps1           # registra y activa las dos tareas
#   powershell -ExecutionPolicy Bypass -File scripts\windows\register_watchdog.ps1 -Quitar   # las borra
# YAN-vigilante: cada 10 min, `pythonw -m yan.watchdog` (sin ventana). Avisos: notificación de Windows,
#   data\alerts\alertas.log y data\ALERTA.txt. Registro de cada pasada: data\logs\watchdog-AAAAMM.log.
#   Pausa sin borrar la tarea: crea el fichero data\WATCHDOG_PAUSE. Prueba sin tocar nada:
#   .venv\Scripts\python.exe -m yan.watchdog --dry-run
# YAN-analytics: cada día a las 07:15, `pythonw -m yan.analytics.daily` (solo lectura en YouTube).
# Mismo usuario y modo que YAN-fabrica: tu sesión, solo con la sesión iniciada (la notificación necesita el escritorio).
param([switch]$Quitar)
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$wd, $an = "YAN-vigilante", "YAN-analytics"
if ($Quitar) {
  foreach ($n in $wd, $an) { Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue }
  Write-Host "Tareas $wd y $an eliminadas."
  exit 0
}
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew -Priority 6
$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

$a = New-ScheduledTaskAction -Execute $pyw -Argument "-m yan.watchdog" -WorkingDirectory $root
$t = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName $wd -Action $a -Trigger $t -Settings $settings -Principal $p -Force | Out-Null
Write-Host "Registrada ${wd}: cada 10 min."

$a = New-ScheduledTaskAction -Execute $pyw -Argument "-m yan.analytics.daily" -WorkingDirectory $root
$t = New-ScheduledTaskTrigger -Daily -At "07:15"
Register-ScheduledTask -TaskName $an -Action $a -Trigger $t -Settings $settings -Principal $p -Force | Out-Null
Write-Host "Registrada ${an}: cada día a las 07:15."
