# Reanuda la produccion:
#   1. rehace con owner_voice (v5) la voz de los videos que quedaron con otra voz (scripts\revoice.py)
#   2. abre ComfyUI (planos IA) y espera a que responda
#   3. abre la fabrica (Start-ScheduledTask YAN-fabrica, pythonw)
# Lo lanza una tarea programada de una sola vez ("YAN reanudar"), que se borra sola al terminar.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\reanudar.ps1 -Since "2026-11-17 17:25" -Until "2026-11-17 23:51"
param([string]$Since = "2026-11-17 17:25", [string]$Until = "2026-11-17 23:51", [switch]$SinTarea)
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $root
$env:PYTHONUTF8 = "1"
$log = Join-Path $root ("data\logs\reanudar-{0:yyyyMMdd-HHmm}.log" -f (Get-Date))
function Log($m) { "{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $m | Tee-Object -FilePath $log -Append }
try { $host.UI.RawUI.WindowTitle = "YAN - reanudando" } catch {}

Log "1/3 rehaciendo voces con owner_voice v5 ($Since -> $Until)"
& .\.venv\Scripts\python.exe scripts\revoice.py --since $Since --until $Until 2>&1 |
    Where-Object { $_ -notmatch ' INFO ' } | ForEach-Object { Log "   $_" }

$running = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*main.py*8188*' }
if (-not $running) {
    Log "2/3 abriendo ComfyUI"
    Start-ScheduledTask -TaskName "YAN-comfyui"
}
$ok = $false
for ($i = 0; $i -lt 60 -and -not $ok; $i++) {
    try { Invoke-RestMethod -Uri http://127.0.0.1:8188/system_stats -TimeoutSec 3 | Out-Null; $ok = $true } catch { Start-Sleep 5 }
}
Log ("   ComfyUI " + $(if ($ok) { "listo" } else { "NO responde: la fabrica usara los fondos normales" }))

$fab = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*yan factory*' }
if ($fab) { Log "3/3 la fabrica ya estaba en marcha" }
else {
    Log "3/3 abriendo la fabrica"
    if (Test-Path data\STOP) { Remove-Item data\STOP }
    Start-ScheduledTask -TaskName "YAN-fabrica"
}
if (-not $SinTarea) { Unregister-ScheduledTask -TaskName "YAN reanudar" -Confirm:$false -ErrorAction SilentlyContinue }
Log "hecho. Registro: $log"
