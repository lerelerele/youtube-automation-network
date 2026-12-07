# Arranca ComfyUI (planos IA de genclips) en http://127.0.0.1:8188, solo accesible desde este PC.
#   powershell -ExecutionPolicy Bypass -File comfyui.ps1
# Dejalo abierto mientras la fabrica produce con [genclips] enabled = true. Para pararlo: cierra la ventana o Ctrl+C.
# La salida (stdout/stderr) se guarda en C:\Users\TU_USUARIO\ComfyUI\logs\comfyui-YYYYMMDD.log (un archivo por dia).
param([string]$Dir = "C:\Users\TU_USUARIO\ComfyUI")
try { $host.UI.RawUI.WindowTitle = "ComfyUI - planos IA (127.0.0.1:8188)" } catch {}
$logDir = Join-Path $Dir "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
Get-ChildItem $logDir -Filter "comfyui-*.log" -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
    Remove-Item -ErrorAction SilentlyContinue
$log = Join-Path $logDir ("comfyui-{0:yyyyMMdd}.log" -f (Get-Date))
$stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"==== $stamp arranque ComfyUI ====" | Out-File -FilePath $log -Append -Encoding utf8
Set-Location $Dir
$env:PYTHONUNBUFFERED = "1"
& .\.venv\Scripts\python.exe main.py --listen 127.0.0.1 --port 8188 --disable-auto-launch *>> $log
$code = $LASTEXITCODE
$stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"==== $stamp ComfyUI termino (codigo $code) ====" | Out-File -FilePath $log -Append -Encoding utf8
exit $code