# Optional second voice engine: Qwen3-TTS (Apache-2.0) in its own venv .venv-qwen
# (qwen-tts pins transformers 4.57.3, which conflicts with Chatterbox's version).
#   powershell -ExecutionPolicy Bypass -File scripts\windows\setup_qwen_tts.ps1
# First use downloads Qwen/Qwen3-TTS-12Hz-1.7B-Base (~4.5 GB) from Hugging Face.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
if (-not (Test-Path .venv-qwen)) { py -3.12 -m venv .venv-qwen }
$py = ".\.venv-qwen\Scripts\python.exe"
& $py -m pip install --upgrade pip
& $py -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
& $py -m pip install qwen-tts soundfile num2words
& $py -c "import torch; print('torch', torch.__version__, 'cuda', torch.cuda.is_available())"
& $py -c "import qwen_tts; print('qwen_tts import ok')"
$full = (Resolve-Path $py).Path.Replace("\", "/")
$txt = Get-Content settings.toml -Raw
if ($txt -match 'qwen_python') { $txt = $txt -replace 'qwen_python = ".*?"', "qwen_python = `"$full`"" }
else { $txt = $txt -replace '(\[tts\]\r?\n)', "`$1qwen_python = `"$full`"`n" }
[IO.File]::WriteAllText("$PWD\settings.toml", $txt, (New-Object Text.UTF8Encoding $false))
Write-Host "`nsettings.toml -> [tts] qwen_python = $full" -ForegroundColor Cyan
Write-Host "Compare it with your current voice:  python -m yan compare-voices -c tech-es" -ForegroundColor Cyan
