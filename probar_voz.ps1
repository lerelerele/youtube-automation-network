# Genera una frase de prueba y el video completo CON TU VOZ (Chatterbox en tu GPU).
#   powershell -ExecutionPolicy Bypass -File probar_voz.ps1
Set-Location $PSScriptRoot
$env:PYTHONUTF8 = "1"
$py = ".\.venv\Scripts\python.exe"

Write-Host "`n[1/4] Instalando lo que falta..." -ForegroundColor Cyan
& $py -m pip install -q num2words
& .\.venv-tts\Scripts\python.exe -m pip install -q num2words

Write-Host "`n[2/4] Motor de voz:" -ForegroundColor Cyan
& $py -m yan doctor | Select-String "tech-es:tts|tech-es:pronunciation"

Write-Host "`n[3/4] Frase de prueba con tu voz (la primera vez descarga Whisper, ~1,6 GB)..." -ForegroundColor Cyan
& $py -m yan say -c tech-es "Según Counterpoint, la DRAM subió un 369% en 2026 y la GPU manda"
if ($LASTEXITCODE -ne 0) { Write-Host "La frase de prueba ha fallado. Copia el texto de arriba y pegalo en el chat." -ForegroundColor Red; exit 1 }
if (Test-Path data\say\chunk_000.wav) { Start-Process (Resolve-Path data\say\chunk_000.wav) }

Write-Host "`n[4/4] Video completo (varios minutos)..." -ForegroundColor Cyan
& $py -m yan make -c tech-es --opportunity 1 --llm-file channels\tech-es\research\2026-11-15_ram.script.json
if ($LASTEXITCODE -ne 0) { Write-Host "El video ha fallado. Copia el texto de arriba y pegalo en el chat." -ForegroundColor Red; exit 1 }
$v = Get-ChildItem data\runs\tech-es -Recurse -Filter final.mp4 | Sort-Object LastWriteTime | Select-Object -Last 1
Write-Host "`nVideo: $($v.FullName)" -ForegroundColor Green
Start-Process $v.FullName
