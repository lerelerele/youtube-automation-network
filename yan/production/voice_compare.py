"""Side-by-side voice test: the same sentences through every available engine and preset, with the
speech-recognition match for each take, in one HTML page you can listen to.

    python -m yan compare-voices -c tech-es ["frase propia" ...]
"""
from __future__ import annotations

import html
import time
from pathlib import Path

from ..config import data_dir
from .tts import ENGINES, normalize, synth_all

SENTENCES = {
    "es": ["Hace cinco meses, la cerveza y el azúcar costaban diez céntimos menos en cada ciudad.",
           "Según Counterpoint, los ingresos por memoria DRAM subieron un 369% en el tercer trimestre de 2026.",
           "Antes había una CPU por cada cuatro GPU; ahora, una por cada dos. La IA lo cambia todo.",
           "¿Ampliarías ahora el SSD de tu PC o esperarías hasta 2028? Te leo en comentarios."],
    "en": ["According to Counterpoint, DRAM revenue jumped 369% in Q3 2026.",
           "There used to be one CPU for every four GPUs; now it's one for every two.",
           "Would you upgrade your SSD now, or wait until 2028? Tell me in the comments."],
}
PRESETS = [
    ("owner_voice (tu voz fine-tuned 0.6B)", "owner_voice", {}),
    ("castellano (pronunciación de España, tu voz)", "castellano", {}),
    ("chatterbox · equilibrado", "chatterbox", {}),
    ("chatterbox · pausado y claro", "chatterbox", {"exaggeration": 0.35, "cfg_weight": 0.3}),
    ("chatterbox · expresivo", "chatterbox", {"exaggeration": 0.65, "cfg_weight": 0.4}),
    ("qwen3-tts", "qwen", {}),
    ("elevenlabs (de pago)", "elevenlabs", {}),
    ("kokoro (voz de serie)", "kokoro", {}),
]


def run(channel, sentences: list[str] | None = None) -> Path:
    lang = channel.language
    texts = sentences or SENTENCES.get(lang, SENTENCES["en"])
    base = channel.voice_cfg()
    spoken = [normalize.spoken(t, lang, base["_lexicon"]) for t in texts]
    out = data_dir() / "voice_tests" / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, (label, name, over) in enumerate(PRESETS):
        if name == "elevenlabs" and "elevenlabs" not in channel.get("voice", "engines", []):
            continue  # never spend credits unless the channel opted in
        eng = ENGINES[name]({**base, **over})
        ok, why = eng.available()
        if not ok:
            rows.append((label, None, why))
            continue
        try:
            chunks = synth_all(eng, spoken, out / f"{i}_{name}", display=texts)
            rows.append((label, chunks, ""))
        except Exception as e:  # one engine failing must not hide the others
            rows.append((label, None, f"{type(e).__name__}: {e}"[:400]))
    h = ["<!DOCTYPE html><meta charset=utf-8><title>Comparativa de voces</title><style>body{font:15px system-ui;margin:24px;"
         "max-width:900px}td,th{padding:8px;border-bottom:1px solid #ddd;text-align:left;vertical-align:top}"
         ".bad{color:#b3261e}.ok{color:#137333}.muted{color:#666}</style><h1>Comparativa de voces</h1>"
         "<p class=muted>«Coincidencia» = cuánto de la frase entendió el reconocedor de voz (1.0 = todo). "
         "Elige de oído y pon tu preferida en channel.toml [voice].</p>"]
    for k, (t, sp) in enumerate(zip(texts, spoken)):
        h.append(f"<h3>{html.escape(t)}</h3><p class=muted>Se envía al motor: {html.escape(sp)}</p><table>"
                 "<tr><th>Motor</th><th>Audio</th><th>Coincidencia</th><th>Lo que se entendió</th></tr>")
        for label, chunks, why in rows:
            if chunks is None:
                h.append(f"<tr><td>{html.escape(label)}</td><td colspan=3 class=muted>no disponible: {html.escape(why)}</td></tr>")
                continue
            c = chunks[k]
            sc = c.meta.get("score")
            cls = "" if sc is None else ("ok" if sc >= 0.86 else "bad")
            h.append(f"<tr><td>{html.escape(label)}</td><td><audio controls src='{c.path.relative_to(out).as_posix()}'></audio></td>"
                     f"<td class={cls}>{'—' if sc is None else sc}</td><td>{html.escape(c.meta.get('heard') or '')}</td></tr>")
        h.append("</table>")
    (out / "index.html").write_text("".join(h), encoding="utf-8")
    return out / "index.html"
