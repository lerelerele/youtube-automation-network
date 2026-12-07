# 0.6B v5: four real recordings, v4 recipe (lr 5e-6)
$ErrorActionPreference = 'Continue'
$root = 'C:\ruta\youtube-automation-network'
$py = Join-Path $root '.venv-voicetrain\Scripts\python.exe'
$ft = Join-Path $root 'training\voice\Qwen3-TTS\finetuning'
$jsonl = Join-Path $root 'data\voice_dataset_v5\train_with_codes.jsonl'
$init = 'C:\Users\TU_USUARIO\.cache\huggingface\hub\models--Qwen--Qwen3-TTS-12Hz-0.6B-Base\snapshots\5d83992436eae1d760afd27aff78a71d676296fc'
$out = Join-Path $root 'models\voice\owner-v5-06b-lr5e-6'
$log = Join-Path $root 'training\voice\logs\sft_v5_06b-lr5e-6.log'
$env:PYTHONUNBUFFERED = '1'; $env:TQDM_DISABLE = '1'; $env:CUDA_VISIBLE_DEVICES = '0'; $env:PYTHONUTF8 = '1'
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = '1'
New-Item -ItemType Directory -Force -Path $out | Out-Null
Set-Location $ft
Write-Output "RUN_START v5-06b-lr5e-6 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
& $py -u sft_12hz_v2.py --init_model_path $init --output_model_path $out --train_jsonl $jsonl --batch_size 2 --lr 5e-6 --num_epochs 6 --save_every 1 --speaker_name owner 1> $log 2>&1
Write-Output "RUN_DONE v5-06b-lr5e-6 exit=$LASTEXITCODE $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
