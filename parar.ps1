# Pide a la fabrica que se detenga cuando termine el video que esta haciendo.
#   powershell -ExecutionPolicy Bypass -File parar.ps1
Set-Location $PSScriptRoot
$env:PYTHONUTF8 = "1"
& .\.venv\Scripts\python.exe -m yan stop
Write-Host "La fabrica se detendra al terminar el video en curso." -ForegroundColor Yellow
