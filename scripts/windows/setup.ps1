# YouTube Automation Network - Windows setup (run from the repo root in PowerShell)
#   powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
# Everything here is free. Nothing is uploaded anywhere.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))

function Need($cmd, $hint) {
  if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { Write-Host "MISSING $cmd -> $hint" -ForegroundColor Yellow; return $false }
  Write-Host "ok  $cmd" -ForegroundColor Green; return $true
}

$okPy = Need "py" "winget install Python.Python.3.12"
$okFf = Need "ffmpeg" "winget install Gyan.FFmpeg   (then open a new terminal)"
$okGit = Need "git" "winget install Git.Git"
$okOl = Need "ollama" "winget install Ollama.Ollama  (free local LLM)"
if (-not ($okPy -and $okFf -and $okGit)) { throw "Install the missing tools above and run again." }

# 1. venv + deps
if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. settings
if (-not (Test-Path settings.toml)) { Copy-Item settings.example.toml settings.toml; Write-Host "created settings.toml" }

# 3. last30days research engine (MIT)
if (-not (Test-Path vendor\last30days-skill)) {
  git clone --depth 1 https://github.com/mvanhorn/last30days-skill vendor\last30days-skill
}

# 4. Kokoro stock-voice model files (~330 MB, Apache-2.0)
New-Item -ItemType Directory -Force models\kokoro | Out-Null
$base = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
foreach ($f in @("kokoro-v1.0.onnx", "voices-v1.0.bin")) {
  if (-not (Test-Path "models\kokoro\$f")) { Invoke-WebRequest "$base/$f" -OutFile "models\kokoro\$f" }
}

# 5. local LLM
if ($okOl) { ollama pull qwen2.5:14b-instruct }

# 6. self-check
& .\.venv\Scripts\python.exe -m yan doctor
& .\.venv\Scripts\python.exe -m pytest -m "not slow"
Write-Host "`nNext: record your voice (docs\VOICE.md) and run scripts\windows\setup_tts_gpu.ps1" -ForegroundColor Cyan
