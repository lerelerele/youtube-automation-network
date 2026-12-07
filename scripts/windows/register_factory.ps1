# Arranca ComfyUI y la fabrica solas cada vez que inicias sesion en Windows (sin ventana: pythonw).
# Lanzadas por el Programador de tareas no dependen de ninguna otra ventana ni programa (cerrar Claude no las para).
#   powershell -ExecutionPolicy Bypass -File scripts\windows\register_factory.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\windows\register_factory.ps1 -Canales "tech-es,tech-en"
#   powershell -ExecutionPolicy Bypass -File scripts\windows\register_factory.ps1 -SinComfyUI
#   powershell -ExecutionPolicy Bypass -File scripts\windows\register_factory.ps1 -Quitar
# Para arrancarlas ahora sin reiniciar:  Start-ScheduledTask YAN-comfyui ; Start-ScheduledTask YAN-fabrica
# Se ejecutan con tu usuario y solo con la sesion iniciada: asi Ollama, la GPU y tus claves (setx) estan disponibles.
# No uses powershell -WindowStyle Minimized/Hidden: powershell.exe es una app de consola y igual parpadea.
param([string]$Canales = "ciencia-es,historia-es,naturaleza-es,motor-es,tech-es,games-es,musica-es", [switch]$SinComfyUI, [switch]$Quitar)
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$fab, $cui = "YAN-fabrica", "YAN-comfyui"
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
if ($Quitar) {
  foreach ($n in $fab, $cui) { Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue }
  Write-Host "Tareas $fab y $cui eliminadas."
  exit 0
}
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) `
  -Priority 4
# Prioridad 4 = normal. La de serie (7) es "por debajo de lo normal" y ademas baja la prioridad de memoria
# y disco: con ella cada plano IA tardaba ~600 s en vez de ~255 s (medido el 19-11).

if (-not $SinComfyUI) {
  $a = New-ScheduledTaskAction -Execute $pyw -WorkingDirectory $root `
    -Argument "scripts\windows\start_comfyui.py"
  $t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
  Register-ScheduledTask -TaskName $cui -Action $a -Trigger $t -Settings $settings -Force | Out-Null
  Write-Host "Registrada la tarea ${cui}: ComfyUI arrancara al iniciar sesion (pythonw, sin ventana)."
}

$a = New-ScheduledTaskAction -Execute $pyw -WorkingDirectory $root `
  -Argument "-m yan factory -c $Canales"
$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$t.Delay = "PT2M"   # deja que ComfyUI cargue antes; si no responde, la fabrica usa los fondos normales
Register-ScheduledTask -TaskName $fab -Action $a -Trigger $t -Settings $settings -Force | Out-Null
Write-Host "Registrada la tarea ${fab}: la fabrica arrancara al iniciar sesion (pythonw, canales: $Canales)."
