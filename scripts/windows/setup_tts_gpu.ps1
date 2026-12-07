# Owner-voice engine (Chatterbox Multilingual, MIT) in its own venv: .venv-tts
# Why separate: chatterbox-tts 0.1.7 pins torch==2.6.0, which has no CUDA kernels for RTX 50xx
# (Blackwell, sm_120). We install a newer CUDA 12.8 torch first and chatterbox without its pins.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\setup_tts_gpu.ps1 [-Gpu rtx50|older|cpu]
param([ValidateSet("rtx50", "older", "cpu")] [string]$Gpu = "rtx50")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))

if (-not (Test-Path .venv-tts)) { py -3.11 -m venv .venv-tts }
$py = ".\.venv-tts\Scripts\python.exe"
& $py -m pip install --upgrade pip

switch ($Gpu) {
  "rtx50" { & $py -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128 }
  "older" { & $py -m pip install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124 }
  "cpu"   { & $py -m pip install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cpu }
}
# chatterbox without its torch pin, then its other dependencies
& $py -m pip install chatterbox-tts==0.1.7 --no-deps
& $py -m pip install "numpy>=1.24" librosa==0.11.0 s3tokenizer "transformers==5.2.0" "diffusers==0.29.0" `
    "resemble-perth>=1.0.0" "conformer==0.3.2" "safetensors==0.5.3" spacy-pkuseg "pykakasi==2.3.0" pyloudnorm `
    omegaconf soundfile num2words   # gradio (web demo) deliberately not installed

& $py -c "import torch; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else '')"
& $py -c "import chatterbox.mtl_tts; print('chatterbox import ok')"

$full = (Resolve-Path $py).Path.Replace("\", "/")
Write-Host "`nSet this in settings.toml  ->  [tts] tts_python = `"$full`"" -ForegroundColor Cyan
Write-Host "First synthesis downloads the model from Hugging Face (several GB, once)." -ForegroundColor Cyan
