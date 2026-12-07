"""Fechas caducadas en el guion (dueño, 25-11-2026): un vídeo decía «pasará el 19 de noviembre»
cuando ya era día 25. La fecha de hoy entra en los prompts; un anuncio de un evento ya pasado
sin resultado se descarta; QA/repair reescribe o quita las frases en futuro."""
from datetime import date

from yan.content import longform, repair
from yan.content.script import build_prompt, _repair_prompt
from yan import pipeline


TODAY = date(2026, 11, 25)


def test_stale_future_catches_present_and_slash_dates():
    assert longform.stale_future("¿Qué pasará el 19 de noviembre en las oficinas?", today=TODAY)
    assert longform.stale_future("Se espera que el próximo 19 de noviembre sea el día con más bajas.", today=TODAY)
    assert longform.stale_future("La franquicia estrena una nueva versión el jueves 19 de noviembre.", today=TODAY)
    assert longform.stale_future("El lanzamiento el 19/11 promete romper récords.", today=TODAY)
    assert longform.stale_future("GTA VI saldrá el 2026-11-19.", today=TODAY)
    assert not longform.stale_future("El 19 de noviembre se esperaba un 32% más de bajas.", today=TODAY)
    assert not longform.stale_future("El lanzamiento de Grand Theft Auto VI el 19 de noviembre provocó un aumento.", today=TODAY)
    assert not longform.stale_future("El 30 de noviembre se estrenará la expansión.", today=TODAY)


def test_relative_mañana_at_sentence_start_but_not_mañana_y_tarde():
    assert longform._RELATIVE.search("Mañana sale el parche.")
    assert longform._RELATIVE.search("A partir de mañana hay cola.")
    assert not longform._RELATIVE.search("Mañana y tarde.")
    assert not longform._RELATIVE.search("Hoy en día quedan pocas.")
    assert longform._RELATIVE.search("Este martes hay gala.")
    assert longform._RELATIVE.search("Esta semana llega el parche.")


def test_date_rule_includes_today():
    t = longform.date_rule([{"published_at": "2026-11-17"}], today=TODAY)
    assert "2026-11-25" in t and "already" in t.lower()
    assert "2026-11-17" in t


def test_stale_announcement_drops_preview_without_result():
    opp = {
        "topic": "Miles de españoles faltarán al trabajo por culpa de GTA 6 el 19 de noviembre",
        "angle": "Un estudio revela más permisos para el estreno",
        "sources": [
            {"title": "GTA 6 hará que miles falten al trabajo el 19 de noviembre",
             "published_at": "2026-11-17", "url": "https://ejemplo.es/a"},
        ],
    }
    why = longform.stale_announcement(opp, today=TODAY)
    assert why and "2026-11-19" in why
    assert pipeline.check_freshness(opp, today=TODAY) == why
    # post-event coverage: keep the topic, it will be written in the past
    opp2 = {**opp, "sources": opp["sources"] + [
        {"title": "Así fue el día de GTA 6: menos bajas de las previstas", "published_at": "2026-11-20"}
    ]}
    assert longform.stale_announcement(opp2, today=TODAY) is None


def test_stale_announcement_keeps_future_dates():
    opp = {"topic": "El 30 de noviembre se estrena la expansión", "sources": [
        {"title": "Expansión el 30 de noviembre", "published_at": "2026-11-24"}
    ]}
    assert longform.stale_announcement(opp, today=TODAY) is None


def test_hoy_plus_past_date_is_stale_announcement():
    opp = {"topic": "Precios de la gasolina hoy, 19 de noviembre", "sources": [
        {"title": "Precios de la gasolina hoy, 19 de noviembre", "published_at": "2026-11-19"}
    ]}
    assert longform.stale_announcement(opp, today=TODAY)


def test_short_and_repair_prompts_carry_today():
    class Channel:
        language = "es"
        name = "Games"
        def get(self, *parts, default=None):
            if parts[0] == "format":
                fmt = {"kind": "short", "min_seconds": 30, "max_seconds": 55, "target_seconds": 45}
                return fmt if len(parts) == 1 else fmt.get(parts[1], default)
            if parts[:2] == ("style", "banned_words"):
                return []
            return default or ""
    text = build_prompt(Channel(), {"topic": "GTA 6", "angle": ""}, [{"published_at": "2026-11-17", "title": "t", "url": "https://a.es", "extra": {"claims": ["un 32%"]}}])
    assert "Today is " in text and "already happened" in text
    assert "pasará" in text
    rp = _repair_prompt({"hook": "x"}, "too short", Channel(), figures=["32%"], signals=[{"published_at": "2026-11-17"}])
    assert "Today is " in rp


def test_repair_drops_or_rewrites_stale_future_sentences():
    class LLM:
        def complete(self, prompt, system):
            return '{"1": "El 19 de noviembre, España tuvo un 32% más de bajas laborales."}'
    s = {
        "hook": "¿Qué pasará el 19 de noviembre en las oficinas?",
        "hooks": ["¿Qué pasará el 19 de noviembre en las oficinas?", "España fue cuarta en ausencias por GTA VI."],
        "beats": [
            {"voice": "Se espera que el próximo 19 de noviembre sea el día con más bajas del año. Remote publicó el estudio."},
            {"voice": "Un análisis sitúa a España en el cuarto puesto mundial."},
        ],
        "cta": "¿Y tú qué opinas?",
    }
    out = repair.repair_stale_dates(s, [], llm=LLM(), lang="es", today=TODAY)
    assert "pasará" not in (out.get("hook") or "").lower()
    assert "pasará" not in " ".join(out.get("hooks") or []).lower()
    assert "próximo 19" not in (out["beats"][0]["voice"]).lower()
    assert "se espera" not in (out["beats"][0]["voice"]).lower()
    assert "cuarto puesto" in out["beats"][-1]["voice"]
    # without LLM, the stale sentence is dropped and the factual one stays
    s2 = {"hook": "España fue cuarta en ausencias por GTA VI.",
          "hooks": ["España fue cuarta en ausencias por GTA VI."],
          "beats": [
              {"voice": "La franquicia estrena una nueva versión el jueves 19 de noviembre."},
              {"voice": "Un análisis sitúa a España en el cuarto puesto mundial."},
          ]}
    out2 = repair.repair_stale_dates(s2, [], llm=None, lang="es", today=TODAY)
    assert out2["beats"][0]["voice"].startswith("Un análisis")
    assert not any(longform.stale_future(b["voice"], today=TODAY) for b in out2["beats"])
