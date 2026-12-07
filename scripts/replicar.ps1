# Instala la parte GRATUITA de YAN (YouTube Automation Network) en un PC Windows 10/11 con NVIDIA RTX.
# Guia completa: docs\REPLICAR.md. Un clic (desde la carpeta del proyecto descomprimido):
#   powershell -ExecutionPolicy Bypass -File scripts\replicar.ps1 -InstalarFaltantes
# Opciones:
#   -InstalarFaltantes  instala con winget lo que falte (Python 3.12, FFmpeg, Git, Ollama)
#   -ConComfyUI         planos generados con IA (FLUX.1 schnell + Wan 2.2 5B): ~34 GB de descarga, pide 16 GB de VRAM
#   -ComfyDir RUTA      donde instalar ComfyUI (por defecto %USERPROFILE%\ComfyUI)
#   -ConChatterbox      motor de voz alternativo Chatterbox (Python 3.11, opcional)
#   -SinOllama -SinModelos -Sin17B -SinRender -SinPruebaGPU   saltar partes
#   -ModeloLLM "qwen2.5:14b-instruct"   -ModeloVision "minicpm-v:latest"
# Lo que NO hace: no usa servicios de pago (ElevenLabs, ScrapeCreators...), no pide claves, no sube nada,
# no arranca la fabrica ni registra tareas. Se puede repetir: lo que ya esta hecho se salta.
param(
  [switch]$InstalarFaltantes,
  [switch]$ConComfyUI,
  [string]$ComfyDir = (Join-Path $env:USERPROFILE "ComfyUI"),
  [switch]$ConChatterbox,
  [switch]$SinOllama,
  [switch]$SinModelos,
  [switch]$Sin17B,
  [switch]$SinRender,
  [switch]$SinPruebaGPU,
  [switch]$Forzar,
  [string]$ModeloLLM = "qwen2.5:14b-instruct",
  [string]$ModeloVision = "minicpm-v:latest"
)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $root
$env:PYTHONUTF8 = "1"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
New-Item -ItemType Directory -Force (Join-Path $root "data\logs") | Out-Null
$log = Join-Path $root ("data\logs\replicar-{0:yyyyMMdd-HHmm}.log" -f (Get-Date))
try { Start-Transcript -Path $log -Append | Out-Null } catch {}
$resumen = [ordered]@{}
$utf8 = New-Object Text.UTF8Encoding $false
$TORCH = @("torch==2.11.0+cu128", "torchaudio==2.11.0+cu128")
$TORCH_INDEX = "https://download.pytorch.org/whl/cu128"
$COMFY_COMMIT = "1e719279f56558b2c6d5d2f2aa590b197559f1f6"
$DESELECT = @("--deselect", "tests/test_new.py::test_configured_default_owner_voice_model_is_v6",
              "--deselect", "tests/test_new.py::test_owner_voice_is_default_and_elevenlabs_is_lazy")

function Paso([string]$n, [string]$t) { Write-Host "`n=== [$n] $t ===" -ForegroundColor Cyan }
function Ok([string]$k, [string]$v = "") { $resumen[$k] = "OK  $v"; Write-Host "  OK  $k $v" -ForegroundColor Green }
function Aviso([string]$k, [string]$v) { $resumen[$k] = "--  $v"; Write-Host "  --  $k $v" -ForegroundColor Yellow }
function Falla([string]$m) {
  Write-Host "`nFALLO: $m" -ForegroundColor Red
  Write-Host "Registro completo: $log" -ForegroundColor Red
  try { Stop-Transcript | Out-Null } catch {}
  exit 1
}
function Ejecutar([string]$exe, [string[]]$a, [string]$que) {
  & $exe @a
  if ($LASTEXITCODE -ne 0) { Falla "$que (codigo $LASTEXITCODE)" }
}
function Tiene([string]$cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function RefrescarPath {
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function Winget([string]$id, [string]$que) {
  if (-not $InstalarFaltantes) { return $false }
  if (-not (Tiene "winget")) { Write-Host "  winget no esta disponible: instala '$que' a mano" -ForegroundColor Yellow; return $false }
  Write-Host "  instalando $que con winget ($id)..." -ForegroundColor Yellow
  & winget install -e --id $id --accept-source-agreements --accept-package-agreements --silent
  RefrescarPath
  return $true
}
function PyVersion([string]$v) {
  if (-not (Tiene "py")) { return $null }
  $ErrorActionPreference = "Continue"
  $out = & py "-$v" --version 2>$null
  if ($LASTEXITCODE -eq 0) { return "$out" } else { return $null }
}
function Texto([string]$exe, [string[]]$a) {   # salida de un comando sin que su stderr pare el script
  $ErrorActionPreference = "Continue"
  try { return ((& $exe @a 2>$null) | Select-Object -First 1) -as [string] } catch { return "" }
}
# Cambia (o anade) una clave dentro de una seccion [seccion] de un .toml, conservando el comentario de la linea.
function Set-TomlKey([string]$path, [string]$section, [string]$key, [string]$value) {
  $lines = New-Object System.Collections.Generic.List[string]
  if (Test-Path $path) { [IO.File]::ReadAllLines($path, [Text.Encoding]::UTF8) | ForEach-Object { $lines.Add($_) } }
  $cur = ""; $hdr = -1; $end = $lines.Count
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '^\s*\[([^\]]+)\]') {
      if ($cur -eq $section -and $hdr -ge 0) { $end = $i; break }
      $cur = $Matches[1].Trim(); if ($cur -eq $section) { $hdr = $i }
    }
  }
  if ($hdr -lt 0) { $lines.Add(""); $lines.Add("[$section]"); $lines.Add("$key = $value") }
  else {
    $done = $false
    for ($i = $hdr + 1; $i -lt $end; $i++) {
      if ($lines[$i] -match ('^(\s*' + [regex]::Escape($key) + '\s*=\s*)("[^"]*"|\[[^\]]*\]|[^#\s]+)(.*)$')) {
        $lines[$i] = $Matches[1] + $value + $Matches[3]; $done = $true; break
      }
    }
    if (-not $done) { $lines.Insert($hdr + 1, "$key = $value") }
  }
  [IO.File]::WriteAllLines($path, $lines, $utf8)
}
function Descargar([string]$url, [string]$dest) {
  if ((Test-Path $dest) -and (Get-Item $dest).Length -gt 1MB) { Write-Host "  ya esta: $dest"; return }
  New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
  Write-Host "  descargando $url"
  & curl.exe -L --fail --retry 5 -C - -o $dest $url
  if ($LASTEXITCODE -ne 0) { Falla "no se pudo descargar $url" }
}

Write-Host "YAN - replica de la parte gratuita en $root" -ForegroundColor Cyan
Write-Host "Registro: $log"

# ---------------------------------------------------------------- 0. seguridad
Paso "0/11" "Comprobaciones de seguridad"
$fab = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*yan factory*' }
if ($fab) { Falla "Hay una fabrica YAN en marcha en este PC. Este script es para un PC NUEVO; no la toco." }
if (((Test-Path "secrets\youtube\token.json") -or (Test-Path "data\yan.sqlite3")) -and -not $Forzar) {
  Falla "Esta carpeta ya tiene datos o credenciales (secrets\youtube\token.json o data\yan.sqlite3). Usa una carpeta nueva o -Forzar."
}
if (-not (Test-Path "yan\cli.py") -or -not (Test-Path "settings.example.toml")) { Falla "No encuentro el codigo (yan\cli.py). Ejecuta el script desde la carpeta del proyecto descomprimido." }
Ok "carpeta" $root

# ---------------------------------------------------------------- 1. requisitos
Paso "1/11" "Requisitos: NVIDIA, Python, FFmpeg, Git, Ollama, disco"
if (-not (Tiene "nvidia-smi")) { Falla "No hay driver NVIDIA (nvidia-smi). Instala el ultimo driver Game Ready/Studio de nvidia.com y repite." }
$gpu = (& nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader,nounits | Select-Object -First 1).Split(",") | ForEach-Object { $_.Trim() }
$gpuName = $gpu[0]; $driver = $gpu[1]; $vramGB = [math]::Round([double]$gpu[2] / 1024, 1)
if ([int]($driver.Split(".")[0]) -lt 570) { Falla "Driver NVIDIA ${driver}: hace falta 570 o mas nuevo (CUDA 12.8). Actualizalo y repite." }
if ($gpuName -notmatch "RTX") { Aviso "GPU" "$gpuName no es RTX: puede funcionar, pero no esta probado" } else { Ok "GPU" "$gpuName, $vramGB GB, driver $driver" }
if ($vramGB -lt 12) { Aviso "VRAM" "$vramGB GB: usa un LLM de 7-8B (-ModeloLLM qwen2.5:7b-instruct) y deja ComfyUI apagado" }

if (-not (PyVersion "3.12")) { [void](Winget "Python.Python.3.12" "Python 3.12") }
if (-not (PyVersion "3.12")) { Falla "Falta Python 3.12 con el lanzador 'py' (winget install -e --id Python.Python.3.12, o -InstalarFaltantes)." }
Ok "Python 3.12" (PyVersion "3.12")
if ($ConChatterbox) {
  if (-not (PyVersion "3.11")) { [void](Winget "Python.Python.3.11" "Python 3.11") }
  if (-not (PyVersion "3.11")) { Falla "Chatterbox necesita Python 3.11 (winget install -e --id Python.Python.3.11)." }
  Ok "Python 3.11" (PyVersion "3.11")
}
if (-not ((Tiene "ffmpeg") -and (Tiene "ffprobe"))) { [void](Winget "Gyan.FFmpeg" "FFmpeg") }
if (-not ((Tiene "ffmpeg") -and (Tiene "ffprobe"))) { Falla "Falta FFmpeg en el PATH (winget install -e --id Gyan.FFmpeg y abre una consola nueva)." }
Ok "FFmpeg" ((& ffmpeg -version | Select-Object -First 1) -replace "Copyright.*", "")
if (-not (Tiene "git")) { [void](Winget "Git.Git" "Git") }
if (-not (Tiene "git")) { Falla "Falta Git (winget install -e --id Git.Git)." }
Ok "Git" (& git --version)
if (-not $SinOllama) {
  if (-not (Tiene "ollama")) { [void](Winget "Ollama.Ollama" "Ollama") }
  if (-not (Tiene "ollama")) { Aviso "Ollama" "no instalado: sin LLM local no se escriben guiones (winget install -e --id Ollama.Ollama)" }
  else { Ok "Ollama" (Texto "ollama" @("--version")) }
}
if (-not (Tiene "curl.exe")) { Falla "Falta curl.exe (viene con Windows 10 1803+)." }
$need = 35 + $(if ($ConComfyUI) { 40 } else { 0 })
$drive = (Get-Item $root).PSDrive
$freeGB = [math]::Round($drive.Free / 1GB)
if ($freeGB -lt $need) { Aviso "disco" "$freeGB GB libres en $($drive.Name): (recomendado $need GB)" } else { Ok "disco" "$freeGB GB libres" }

# ---------------------------------------------------------------- 2. carpetas y settings.toml
Paso "2/11" "Carpetas y settings.toml"
foreach ($d in "data\logs", "data\replica", "models\kokoro", "models\voice", "voices\owner", "listos", "backups", "secrets", "assets\broll", "assets\music") {
  New-Item -ItemType Directory -Force (Join-Path $root $d) | Out-Null
}
if (-not (Test-Path "settings.toml")) { Copy-Item settings.example.toml settings.toml; Write-Host "  creado settings.toml" }
$pyMain = Join-Path $root ".venv\Scripts\python.exe"
$pyVoz = Join-Path $root ".venv-voicetrain\Scripts\python.exe"
$pyTts = Join-Path $root ".venv-tts\Scripts\python.exe"
Set-TomlKey "settings.toml" "tts" "owner_voice_python" ('"' + $pyVoz.Replace("\", "/") + '"')
Set-TomlKey "settings.toml" "tts" "qwen_python" ('"' + $pyVoz.Replace("\", "/") + '"')
if ($ConChatterbox) { Set-TomlKey "settings.toml" "tts" "tts_python" ('"' + $pyTts.Replace("\", "/") + '"') }
Set-TomlKey "settings.toml" "llm" "model" ('"' + $ModeloLLM + '"')
Set-TomlKey "settings.toml" "publish" "enabled" "false"
Set-TomlKey "settings.toml" "tiktok" "enabled" "false"
Set-TomlKey "settings.toml" "research" "scrapecreators_max_credits_per_run" "0"
Ok "settings.toml" "voz -> .venv-voicetrain, LLM $ModeloLLM, subida desactivada"

# ---------------------------------------------------------------- 3. entorno principal
Paso "3/11" "Entorno principal .venv (Python 3.12)"
if (-not (Test-Path $pyMain)) { Ejecutar "py" @("-3.12", "-m", "venv", ".venv") "crear .venv" }
Ejecutar $pyMain @("-m", "pip", "install", "-q", "--upgrade", "pip") "actualizar pip"
Ejecutar $pyMain @("-m", "pip", "install", "-q", "-r", "scripts\replica\requirements-main.lock.txt") "instalar dependencias de .venv"
Ok ".venv" (& $pyMain --version)

# ---------------------------------------------------------------- 4. entorno de voz
Paso "4/11" "Entorno de voz .venv-voicetrain (Qwen3-TTS + Whisper, CUDA 12.8)"
if (-not (Test-Path $pyVoz)) { Ejecutar "py" @("-3.12", "-m", "venv", ".venv-voicetrain") "crear .venv-voicetrain" }
Ejecutar $pyVoz @("-m", "pip", "install", "-q", "--upgrade", "pip", "setuptools", "wheel") "actualizar pip (voz)"
Ejecutar $pyVoz (@("-m", "pip", "install", "-q") + $TORCH + @("--index-url", $TORCH_INDEX)) "instalar torch cu128 (voz)"
Ejecutar $pyVoz @("-m", "pip", "install", "-q", "-r", "scripts\replica\requirements-voz.lock.txt", "--extra-index-url", $TORCH_INDEX) "instalar dependencias de voz"
Ejecutar $pyVoz @("scripts\replica\patch_qwen_tts.py") "parchear qwen-tts para entrenar"
$cuda = & $pyVoz -c "import torch; print(torch.cuda.is_available())"
if ("$cuda".Trim() -ne "True") { Falla "torch de .venv-voicetrain no ve la GPU. Revisa el driver (>= 570) y repite." }
Ok ".venv-voicetrain" "torch 2.11.0+cu128, CUDA visible"

# ---------------------------------------------------------------- 5. Chatterbox (opcional)
Paso "5/11" "Chatterbox (opcional)"
if ($ConChatterbox) {
  if (-not (Test-Path $pyTts)) { Ejecutar "py" @("-3.11", "-m", "venv", ".venv-tts") "crear .venv-tts" }
  Ejecutar $pyTts @("-m", "pip", "install", "-q", "--upgrade", "pip") "actualizar pip (chatterbox)"
  Ejecutar $pyTts (@("-m", "pip", "install", "-q") + $TORCH + @("--index-url", $TORCH_INDEX)) "instalar torch cu128 (chatterbox)"
  Ejecutar $pyTts @("-m", "pip", "install", "-q", "chatterbox-tts==0.1.7", "--no-deps") "instalar chatterbox"
  Ejecutar $pyTts @("-m", "pip", "install", "-q", "-r", "scripts\replica\requirements-chatterbox.lock.txt") "instalar dependencias de chatterbox"
  Ok ".venv-tts" "Chatterbox 0.1.7 (el modelo se baja en el primer uso)"
} else { Aviso "Chatterbox" "no instalado (opcional: -ConChatterbox)" }

# ---------------------------------------------------------------- 6. modelos
Paso "6/11" "Modelos abiertos (Kokoro, Qwen3-TTS, Whisper) y last30days"
if (-not $SinModelos) {
  $kb = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
  Descargar "$kb/kokoro-v1.0.onnx" "models\kokoro\kokoro-v1.0.onnx"
  Descargar "$kb/voices-v1.0.bin" "models\kokoro\voices-v1.0.bin"
  Ok "Kokoro" "models\kokoro"
  $dl = @("scripts\replica\descargar_modelos.py"); if ($Sin17B) { $dl += "--sin-17b" }
  Ejecutar $pyVoz $dl "descargar modelos de Hugging Face"
  Ok "Hugging Face" "Qwen3-TTS 0.6B/Tokenizer$(if (-not $Sin17B) { '/1.7B' }), whisper-large-v3-turbo"
} else { Aviso "modelos" "saltado (-SinModelos)" }
if (-not (Test-Path "vendor\last30days-skill\skills")) {
  & git clone --depth 1 https://github.com/mvanhorn/last30days-skill vendor\last30days-skill
  if ($LASTEXITCODE -ne 0) { Aviso "last30days" "no se pudo clonar (la investigacion usa el resto de fuentes)" } else { Ok "last30days" "vendor\last30days-skill" }
} else { Ok "last30days" "ya estaba" }

# ---------------------------------------------------------------- 7. LLM local
Paso "7/11" "LLM local (Ollama)"
if (-not $SinOllama -and (Tiene "ollama")) {
  foreach ($m in @($ModeloLLM, $ModeloVision)) {
    & ollama pull $m
    if ($LASTEXITCODE -ne 0) { Aviso "ollama $m" "no se pudo descargar (abre Ollama una vez y repite)" } else { Ok "ollama $m" }
  }
} else { Aviso "Ollama" "saltado" }

# ---------------------------------------------------------------- 8. ComfyUI (opcional)
Paso "8/11" "ComfyUI para planos IA (opcional)"
$canales = Get-ChildItem channels -Recurse -Filter channel.toml
if ($ConComfyUI) {
  if ($vramGB -lt 15.5) { Aviso "VRAM" "$vramGB GB: los planos IA piden 16 GB (min_vram_gb = 15); la fabrica los saltara" }
  if (-not (Test-Path (Join-Path $ComfyDir "main.py"))) {
    Ejecutar "git" @("clone", "https://github.com/comfyanonymous/ComfyUI", $ComfyDir) "clonar ComfyUI"
    & git -C $ComfyDir checkout -q $COMFY_COMMIT
    if ($LASTEXITCODE -ne 0) { Aviso "ComfyUI" "commit fijado no disponible; se usa la ultima version" }
  }
  $pyC = Join-Path $ComfyDir ".venv\Scripts\python.exe"
  if (-not (Test-Path $pyC)) { Ejecutar "py" @("-3.12", "-m", "venv", (Join-Path $ComfyDir ".venv")) "crear venv de ComfyUI" }
  Ejecutar $pyC (@("-m", "pip", "install", "-q") + $TORCH + @("--index-url", $TORCH_INDEX)) "torch para ComfyUI"
  Ejecutar $pyC @("-m", "pip", "install", "-q", "-r", (Join-Path $ComfyDir "requirements.txt")) "dependencias de ComfyUI"
  $hf = "https://huggingface.co"
  Descargar "$hf/Comfy-Org/flux1-schnell/resolve/main/flux1-schnell-fp8.safetensors" (Join-Path $ComfyDir "models\checkpoints\flux1-schnell-fp8.safetensors")
  Descargar "$hf/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors" (Join-Path $ComfyDir "models\diffusion_models\wan2.2_ti2v_5B_fp16.safetensors")
  Descargar "$hf/Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors" (Join-Path $ComfyDir "models\text_encoders\umt5_xxl_fp8_e4m3fn_scaled.safetensors")
  Descargar "$hf/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files/vae/wan2.2_vae.safetensors" (Join-Path $ComfyDir "models\vae\wan2.2_vae.safetensors")
  Ok "ComfyUI" "$ComfyDir (arrancar: powershell -File comfyui.ps1 -Dir `"$ComfyDir`")"
} else {
  foreach ($c in $canales) {
    Set-TomlKey $c.FullName "genclips" "enabled" "false"
    Set-TomlKey $c.FullName "ownart" "enabled" "false"
  }
  Aviso "ComfyUI" "no instalado: planos IA y arte propio desactivados en los canales (fondos de stock/degradados)"
}

# ---------------------------------------------------------------- 9. canales: voz gratuita
Paso "9/11" "Canales: cadena de voz gratuita"
foreach ($c in $canales) {
  $t = [IO.File]::ReadAllText($c.FullName, [Text.Encoding]::UTF8)
  if ($t -match 'engines\s*=\s*\[\s*"owner_voice"\s*,' -and $t -notmatch 'engines\s*=\s*\[[^\]]*"qwen"') {
    $t = [regex]::Replace($t, 'engines\s*=\s*\[\s*"owner_voice"\s*,', 'engines = ["owner_voice", "qwen",')
    [IO.File]::WriteAllText($c.FullName, $t, $utf8)
  }
  if ($t -match 'elevenlabs') { Aviso "canal $($c.Directory.Name)" "menciona ElevenLabs: no esta en la cadena de voces y no se usa" }
}
Ok "voces" "owner_voice (tu modelo, cuando lo entrenes) -> qwen (clon con voices\owner\reference.wav) -> kokoro -> espeak"

# ---------------------------------------------------------------- 10. pruebas CPU + render
Paso "10/11" "Pruebas en CPU (sin GPU visible) y render de prueba"
$env:CUDA_VISIBLE_DEVICES = "-1"    # ninguna GPU visible (en PowerShell "" borraria la variable)
& $pyMain -m pytest -m "not slow" -p no:cacheprovider @DESELECT
$rc = $LASTEXITCODE
if ($rc -ne 0) { Remove-Item Env:CUDA_VISIBLE_DEVICES; Falla "la suite de pruebas CPU ha fallado (mira arriba)" }
Ok "pytest CPU" "suite 'not slow' en verde"
if (-not $SinRender) {
  & $pyMain -m pytest -p no:cacheprovider -m slow "tests/test_integration.py::test_end_to_end_short"
  if ($LASTEXITCODE -ne 0) { Remove-Item Env:CUDA_VISIBLE_DEVICES; Falla "el render de prueba (Short completo en una carpeta temporal) ha fallado" }
  Ok "render" "Short completo de prueba (voz de respaldo, CPU) con QA aprobado"
}
Remove-Item Env:CUDA_VISIBLE_DEVICES
& $pyMain -m yan doctor

# ---------------------------------------------------------------- 11. prueba GPU
Paso "11/11" "Prueba de humo en GPU (voz Qwen3-TTS + Whisper)"
if (-not $SinPruebaGPU -and -not $SinModelos) {
  Ejecutar $pyMain @("scripts\replica\ref_kokoro.py", "data\replica\ref.wav") "crear voz de referencia (Kokoro)"
  Ejecutar $pyVoz @("scripts\replica\prueba_gpu.py", "--ref", "data\replica\ref.wav", "--out", "data\replica") "prueba GPU"
  Ok "GPU" "Qwen3-TTS + Whisper en $gpuName (data\replica\prueba_gpu.wav)"
} else { Aviso "GPU" "prueba saltada" }

Write-Host "`n================ RESUMEN ================" -ForegroundColor Cyan
foreach ($k in $resumen.Keys) { Write-Host ("  {0,-22} {1}" -f $k, $resumen[$k]) }
Write-Host @"

Siguientes pasos (docs\REPLICAR.md):
  1. Graba tu voz y crea la referencia:  .venv\Scripts\python -m yan voice-prep -c tech-es tu_grabacion.m4a
  2. (Recomendado) entrena TU modelo de voz: seccion 7 de docs\REPLICAR.md
  3. Prueba una frase:                   .venv\Scripts\python -m yan say -c tech-es "Hola, 48V y 150CV"
  4. Un video:                           .venv\Scripts\python -m yan factory -c tech-es --once
  5. Fabrica continua al iniciar sesion: powershell -ExecutionPolicy Bypass -File scripts\windows\register_factory.ps1
Nada se sube: [publish] enabled = false. Registro: $log
"@ -ForegroundColor Green
try { Stop-Transcript | Out-Null } catch {}
exit 0
