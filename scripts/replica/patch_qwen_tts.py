"""Parche necesario para ENTRENAR Qwen3-TTS con qwen-tts==0.1.1 (ejecutar con el python de .venv-voicetrain).

Sin el, la perdida del fine-tune ignora un codigo del sub-talker (upstream QwenLM/Qwen3-TTS PR #278).
Idempotente: si ya esta aplicado no hace nada. Deja copia *.py.bak_replica la primera vez.
El otro parche (text_projection del 0.6B, PR #336) ya va dentro de training/voice/Qwen3-TTS/finetuning/sft_12hz_v2.py.
"""
import importlib.util
import sys
from pathlib import Path

spec = importlib.util.find_spec("qwen_tts")
if spec is None or not spec.submodule_search_locations:
    sys.exit("qwen_tts no esta instalado en este python")
p = Path(list(spec.submodule_search_locations)[0]) / "core" / "models" / "modeling_qwen3_tts.py"
text = p.read_text(encoding="utf-8")
if "shift_labels=labels.contiguous()" in text:
    print("ya parcheado:", p)
    sys.exit(0)
old = "            loss = self.loss_function(logits=logits, labels=labels, vocab_size=self.config.vocab_size, **kwargs)\n"
new = ("            # PR #278: pass labels as shift_labels so ForCausalLMLoss does not drop a sub-talker code.\n"
       "            loss = self.loss_function(logits=logits, labels=None, shift_labels=labels.contiguous(), "
       "vocab_size=self.config.vocab_size, **kwargs)\n")
idx = text.find("def forward_finetune(")
if idx < 0 or old not in text[idx:]:
    sys.exit("no se encuentra la linea a parchear (version de qwen-tts distinta de 0.1.1?)")
bak = p.with_suffix(".py.bak_replica")
if not bak.exists():
    bak.write_text(text, encoding="utf-8")
p.write_text(text[:idx] + text[idx:].replace(old, new, 1), encoding="utf-8")
print("parcheado:", p)
