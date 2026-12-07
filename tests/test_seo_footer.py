"""The Álvaro CTA line must appear in descriptions for owner_voice (v5/v6) as well as ElevenLabs."""
from yan.config import load_channel

FOOTER = "¿Te gusta la voz del vídeo? Es «Álvaro Sereno» en ElevenLabs: búscala en su biblioteca de voces o entra desde el enlace de mi perfil."
SPANISH_CHANNELS = [
    "ciencia-es", "games-es", "historia-es", "motor-es", "naturaleza-es", "tech-es", "tech-es-largo",
]


def test_owner_voice_description_footer_is_alvaro_affiliate():
    """pipeline.s_seo looks up seo.description_footer_<engine>. Since 21-11-2026 the factory
    uses owner_voice, so description_footer_owner_voice must exist and match the current ElevenLabs footer."""
    for slug in SPANISH_CHANNELS:
        ch = load_channel(slug)
        for engine in ("owner_voice", "elevenlabs"):
            got = ch.get("seo", f"description_footer_{engine}", "")
            assert got == FOOTER, (slug, engine, got)
