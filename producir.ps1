# Produce videos sin parar y deja los terminados en la carpeta "listos" (video + .txt con titulo, descripcion y etiquetas).
#   powershell -ExecutionPolicy Bypass -File producir.ps1                      # canales tech-es, games-es y ciencia-es
#   powershell -ExecutionPolicy Bypass -File producir.ps1 -Canales "tech-es,tech-en"
# Para parar: cierra esta ventana, pulsa Ctrl+C o ejecuta parar.ps1 (termina el video en curso y se detiene).
param([string]$Canales = "ciencia-es,historia-es,naturaleza-es,motor-es,tech-es,games-es,musica-es", [switch]$SinAbrir)
Set-Location $PSScriptRoot
$env:PYTHONUTF8 = "1"
try { $host.UI.RawUI.WindowTitle = "YAN - produciendo videos ($Canales)" } catch {}
if (-not $SinAbrir) {
  New-Item -ItemType Directory -Force "listos" | Out-Null
  Start-Process explorer.exe (Resolve-Path "listos").Path
}
& .\.venv\Scripts\python.exe -m yan factory -c $Canales
exit $LASTEXITCODE
