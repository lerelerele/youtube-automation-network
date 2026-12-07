"""23-11-2026: clean sources (no headlines of other stories, lists kept), no orphan sentences, a writer for long videos."""
from __future__ import annotations

from yan.content import budget, repair, script as scr
from yan.content.llm import LLM, long_writer
from yan.research import news

PAGE = """<html><body>
<div class="listado"><a href="/x">Análisis de Football Manager 27: La redención que la saga necesitaba desde hace años</a></div>
<div><a href="/y"><h3>13 años esperando a GTA VI parecían una eternidad, pero se quedan cortos al lado de estos 6 juegos</h3></a></div>
<div>Las imágenes de la filtración de 2022 vuelven a la luz para demostrar el salto gráfico en cuatro años</div>
<p>La gala de premios se celebra el 10 de diciembre y ya se conocen los juegos que compiten este año.</p>
<p>El jurado pesa un 90% y el público un 10%. A continuación os dejamos con la lista completa de 30 categorías.</p>
<ul><li><a href="#a">Mejor juego del año</a></li><li><a href="#b">Mejor narrativa</a></li><li><a href="#c">Mejor RPG</a></li></ul>
<h3>Mejor dirección artística</h3><ul><li>Control Resonant</li><li>Mouse: P.I. For Hire</li><li>Grand Theft Auto VI</li></ul>
<p>En 3DJuegos | <a href="/z">Rockstar no inventó los mundos abiertos, pero los cambió. 30 años de GTA, una saga sin reglas.</a></p>
</body></html>"""


def test_page_keeps_its_facts_and_lists_and_drops_other_stories():
    facts = news.facts_from_text(news.html_to_text(PAGE, min_block=60), max_facts=40)
    text = " | ".join(facts)
    assert "90%" in text and "10 de diciembre" in text
    assert "Mejor dirección artística: Control Resonant; Mouse: P.I. For Hire; Grand Theft Auto VI." in facts
    for other in ("Football Manager", "13 años", "filtración", "30 años", "os dejamos", "Mejor RPG"):
        assert other not in text


def test_stored_headlines_are_not_claims_any_more():
    sig = {"title": "t", "url": "https://a.example/1", "extra": {"claims": [
        "Análisis de Pikmin 4 Nintendo Switch 2 Edition: la academia justifica el salto",
        "¿Cuál es vuestro favorito para ganar el GOTY 2026?",
        "La gala se celebra el 10 de diciembre de 2026 en Los Ángeles."]}}
    out = budget.harvest([sig])
    assert out[0]["extra"]["claims"] == ["La gala se celebra el 10 de diciembre de 2026 en Los Ángeles."]


def test_same_fact_from_several_outlets_counts_once():
    sigs = [{"title": "t", "url": f"https://{d}.example/", "extra": {"claims": c}} for d, c in (
        ("a", ["Mejor narrativa: 007 First Light (IO Interactive); Control Resonant (Remedy); Grand Theft Auto VI (Rockstar).",
               "Nintendo suma 12 nominaciones en la edición de este año de los premios."]),
        ("b", ["Mejor narrativa: 007 First Light; Control Resonant; Grand Theft Auto VI.",
               "En la edición de este año de los premios, Nintendo suma 12 nominaciones.",
               "Capcom suma 11 nominaciones en la edición de este año de los premios."]))]
    facts = budget._unique_facts(sigs)
    assert len(facts) == 3 and sum("narrativa" in f for f in facts) == 1


def test_reading_a_list_of_names_is_not_copying():
    lst = "Mejor juego: Control Resonant; Grand Theft Auto VI; Phantom Blade Zero; Pragmata; Resident Evil Requiem; Saros Two."
    prose = "El estudio confirmó ayer que el juego llegará a las tiendas de toda Europa en la primavera del año próximo."
    sigs = [{"title": "t", "url": "https://a.example/", "extra": {"claims": [lst, prose], "article": lst + "\n" + prose}}]
    said = "Compiten Control Resonant, Grand Theft Auto VI, Phantom Blade Zero, Pragmata, Resident Evil Requiem y Saros Two."
    assert scr.copied_lines([said], sigs, "es") == [] and not repair.too_similar(said, repair.source_sentences(sigs))
    assert scr.copied_lines([prose], sigs, "es") == [prose]


def _beats(*voices, **kw):
    return [dict(voice=v, chapter=c) for v, c in voices]


def test_removing_a_sentence_takes_what_leaned_on_it():
    beats = _beats(("Nintendo lidera con 12 nominaciones. Troy Baker compite otra vez. Su interpretación añade peso. "
                    "Capcom llega con 11.", "Uno"), ("Además, el público vota.", ""))
    s = {}
    out = repair.remove_sentences(beats, {(0, 1): None}, s)
    assert out[0]["voice"] == "Nintendo lidera con 12 nominaciones. Capcom llega con 11."
    assert out[1]["voice"] == "Además, el público vota." and s["repairs"][0]["kind"] == "orphan"


def test_connective_is_dropped_and_next_beat_of_the_chapter_is_checked():
    out = repair.remove_sentences(_beats(("Uno dos tres. Se cae esto.", "A"), ("Además, el público vota hoy.", "")), {(0, 1): None})
    assert out[1]["voice"] == "El público vota hoy."
    out = repair.remove_sentences(_beats(("Uno dos tres. Se cae esto.", "A"), ("Esta decisión sorprende mucho.", "B")), {(0, 1): None})
    assert out[1]["voice"] == "Esta decisión sorprende mucho."      # a new chapter does not lean on the last one
    assert not repair.leans_on_previous("Este año compiten seis juegos.")


def test_replaced_sentence_leaves_no_orphan():
    out = repair.remove_sentences(_beats(("Copia literal larga. Su efecto fue enorme.", "A")), {(0, 0): "Texto nuevo propio."})
    assert out[0]["voice"] == "Texto nuevo propio. Su efecto fue enorme."


def test_long_writer_only_when_configured_and_installed():
    base = LLM({"model": "a", "num_ctx": 8192, "long": {"model": "b", "think": False, "num_ctx": 12288, "keep_alive": "10m"}})
    w = long_writer(base, installed=lambda self=None: ["a", "b"])
    assert w.cfg["model"] == "b" and w._ollama_body("p", "", True)["think"] is False
    assert base.cfg["model"] == "a" and "think" not in base._ollama_body("p", "", True)
    assert long_writer(base, installed=lambda self=None: ["a"]) is base
    assert long_writer(LLM({"model": "a"})).cfg["model"] == "a"


def test_outline_uses_fact_numbers():
    from yan.content import longform
    facts = ["Hecho uno largo de verdad.", "Hecho dos largo de verdad.", "Hecho tres largo."]
    o = longform.resolve_facts({"chapters": [{"title": "A", "facts": [1, "3", 99]}, {"title": "B", "facts": [facts[1]]}]}, facts)
    assert o["chapters"][0]["facts"] == [facts[0], facts[2]] and o["chapters"][1]["facts"] == [facts[1]]


def _lists(*claims):
    return [{"title": "t", "url": f"https://s{i}.example/", "extra": {"claims": [c]}} for i, c in enumerate(claims)]


def test_two_categories_with_shared_nominees_are_two_facts():
    goty = "Mejor juego del año: 007 First Light; Control Resonant; Grand Theft Auto VI; Phantom Blade Zero; Resident Evil Requiem; The Legend of Zelda."
    adv = "Mejor juego de acción y aventuras: 007 First Light; Control Resonant; Grand Theft Auto VI; Pragmata; Resident Evil Requiem; The Legend of Zelda."
    assert len(budget._unique_facts(_lists(goty, adv))) == 2
    assert budget.ranked_facts(_lists(adv, goty))[0] == goty
    same = ("Mejor juego en activo: Arc Raiders; Fortnite; No Man's Sky; Warframe.", "Mejor juego en curso: Arc Raiders; Fortinte; No Man’s Sky; Warframe.")
    assert len(budget._unique_facts(_lists(*same))) == 1


def test_names_with_hyphen_or_apostrophe_are_grounded():
    sigs = _lists("Mejor juego: Counter-Strike 2; No Man's Sky; Sant’Albano RPG.")
    for line in ("Ahí compite Counter-Strike 2.", "Vuelve No Man's Sky otra vez.", "Los mejores RPGs del año."):
        assert scr.ungrounded_names([line], sigs, set(), "es") == []
    assert scr.ungrounded_names(["Ahí compite Zarathustra."], sigs, set(), "es") == ["Zarathustra"]


class _Judge:
    def __init__(self, labels, fixes=None):
        self.out = {"labels": labels, "fixes": fixes or {}}

    def complete(self, prompt, system=None):
        import json
        return json.dumps(self.out)


def test_verify_corrects_wrong_sentences_and_keeps_empty_ones_without_room():
    from yan.config import load_channel
    from yan.content import longform
    sigs = _lists("Nintendo suma 12 nominaciones en la edición de este año.")
    g = [{"voice": "La gala es en la madrugada del 12. Será en nochebuena. Pragmata lidera la lista.", "chapter": "Uno"},
         {"voice": "Solo el tiempo dirá. Nintendo arrasa con 12.", "chapter": ""}]
    out = longform.verify_groups([g], {"chapters": [{"title": "Uno", "facts": ["x"]}]}, sigs,
                                 _Judge(["ok", "wrong", "ok", "empty", "wrong"], {"5": "Nintendo suma 12 candidaturas."}),
                                 lang="es", channel=load_channel("games-es"))
    text = " ".join(b["voice"] for b in out[0])
    assert "nochebuena" not in text and "lidera" not in text             # nobody ranked it
    assert "Nintendo suma 12 candidaturas." in text and "Solo el tiempo dirá" in text
    assert out[0][0]["chapter"] == "Uno"


def test_verify_wrap_drops_wrong_hooks_and_tonight():
    from yan.config import load_channel
    from yan.content import longform
    w = {"hooks": ["A uno dos", "B uno dos", "C uno dos", "D uno dos"], "cta": "¿Quién gana esta noche?",
         "titles": ["GTA VI domina la gala", "Los nominados"]}
    out = longform.verify_wrap(w, load_channel("games-es"), _lists("Hecho de doce nominaciones de verdad."),
                               _Judge(["ok", "wrong", "ok", "ok", "ok", "ok", "ok"]), "es")
    assert out["titles"] == ["Los nominados"]
    assert out["hooks"] == ["A uno dos", "C uno dos", "D uno dos"] and "esta noche" not in out["cta"]


def test_names_with_full_stops_are_not_cut():
    s = repair.split_sentences("Compite Mouse: P.I. For Hire. También Manni L. Perez. Y Warner Bros. Pictures. Fin.")
    assert s == ["Compite Mouse: P.I. For Hire.", "También Manni L. Perez.", "Y Warner Bros. Pictures.", "Fin."]


def test_title_keeps_the_name_when_the_rest_says_nothing():
    from yan.content import quality
    assert quality.polish_titles(["The Game Awards 2026: Lista Completa"], "es") == ["The Game Awards 2026: Lista Completa"]


def test_relative_dates_are_caught_and_fixed_expressions_are_not():
    from yan.content import longform
    for bad in ("El próximo sábado, día 21, llega la nave.", "Hoy, la nave llega a Mercurio.", "A partir de hoy hay naves allí.",
                "La gala es esta noche."):
        assert longform._RELATIVE.search(bad), bad
    for ok in ("Hoy en día quedan pocas.", "Es el mayor hallazgo hasta la fecha.", "El 21 de noviembre llegó la nave.", "Mañana y tarde."):
        assert not longform._RELATIVE.search(ok), ok
    assert "already" in longform.date_rule([{"published_at": "2026-11-20"}]).lower()


def test_copy_across_two_sentences_is_repaired():
    src = "La separación de las naves será en diciembre. El módulo japonés quedará en esa órbita."
    sigs = [{"title": "t", "url": "https://a.es/", "extra": {"claims": [src.replace(". El", ", el")]}}]
    s = {"beats": [{"voice": "Todo listo. La separación de las naves será en diciembre. El módulo japonés quedará en esa órbita.", "chapter": "A"}],
         "hooks": [], "cta": ""}
    assert scr.copied_lines([s["beats"][0]["voice"]], sigs, "es")
    repair.repair_gate_copies(s, sigs, None, "es")
    assert not scr.copied_lines([s["beats"][0]["voice"]], sigs, "es") and s["beats"][0]["voice"].startswith("Todo listo.")


def test_outline_with_small_defects_is_repaired_not_rejected():
    from yan.content import longform
    o = longform.repair_outline({"chapters": [
        {"title": "Uno", "facts": ["a", "b"]}, {"title": "Dos", "facts": ["b", "c"]},          # b reused -> thin -> joins Uno
        {"title": "Tres", "facts": ["d", "e"]}, {"title": "Tres", "facts": ["f", "g"]},        # repeated title
        {"title": "Cuatro", "facts": ["h", "i", "j"]}]})
    got = [(c["title"], c["facts"]) for c in o["chapters"]]
    assert got == [("Uno", ["a", "b", "c"]), ("Tres", ["d", "e", "f", "g"]), ("Cuatro", ["h", "i", "j"])]
    o = longform.repair_outline({"chapters": [{"title": "Largo", "facts": list("abcdef")}]})
    assert [c["facts"] for c in o["chapters"]] == [["a", "b", "c"], ["d", "e", "f"]]


def test_degrees_are_spoken():
    from yan.production.tts.normalize import spoken
    assert spoken("Entre 180ºC bajo cero y 400 °C.", "es") == "Entre ciento ochenta grados bajo cero y cuatrocientos grados."
    assert "grados" not in spoken("Quedó 1º en la lista.", "es") and "veintiocho grados" in spoken("A 28° del Sol.", "es")


def test_times_are_not_scores():
    from yan.production.tts.normalize import spoken
    assert spoken("A las 18:24 horas y a la 1:30.", "es") == "A las dieciocho y veinticuatro horas y a la una y treinta."
    assert "diecinueve y veinticuatro" in spoken("Prevista para las 19.24 horas.", "es")
    assert "cuatro a uno" in spoken("Ganó 4:1 en casa.", "es") and "en punto" in spoken("A las 20:00.", "es")
    assert "y" not in spoken("Las 3.500 casas.", "es").split() and "coma" not in spoken("Las 18:24.", "es")


def test_owner_pronunciations_24_11():
    from yan.config import load_channel
    from yan.production.tts.normalize import spoken
    lex = load_channel("ciencia-es").voice_cfg()["_lexicon"]
    say = lambda t: spoken(t, "es", lex)  # noqa: E731
    assert "diez mil millones" in say("Casi 10 000 millones de km.") and "diez mil millones" in say("Casi 10\u00a0000 millones.")
    assert "eme-pe-o" in say("La sonda MPO llega.") and "nasa" in say("La NASA.") and "jaxa" in say("La JAXA.")
    assert "crucial" in say("Un componente crucial.") and "Crucial" in say("Crucial para todos.") and "crúshal" in say("La marca Crucial sube.")
    assert "mésenyer" in say("La sonda Messenger.") and "mésenyer" in say("La MESSENGER llegó.")
    assert say("Mariner 10 voló en 1974.") == "Mariner diez voló en mil novecientos setenta y cuatro."


def test_sentence_that_repeats_the_one_before():
    s = {"beats": [{"voice": "La agencia confirmó que la maniobra tuvo éxito. La maniobra tuvo éxito, aunque falta la órbita definitiva.", "chapter": "A"}]}
    repair.drop_echoes(s)
    assert s["beats"][0]["voice"] == "La agencia confirmó que la maniobra tuvo éxito. Eso sí, falta la órbita definitiva."
    assert repair.echo_fix("Nintendo suma doce nominaciones.", "Capcom suma once nominaciones.") == "Capcom suma once nominaciones."
    assert repair.echo_fix("Dijo que la nave llegó bien.", "La nave llegó bien.") is None


def test_past_date_told_as_future():
    from datetime import date, timedelta
    from yan.content import longform
    d = date.today() - timedelta(days=20)
    month = list(longform._MONTHS)[d.month - 1]
    assert longform.stale_future(f"El {d.day} de {month} de {d.year}, el módulo se separará.")
    assert not longform.stale_future(f"El {d.day} de {month} de {d.year}, el módulo se separó.")
    f = date.today() + timedelta(days=20)
    assert not longform.stale_future(f"El {f.day} de {list(longform._MONTHS)[f.month - 1]} de {f.year} se separará.")


def test_catalan_and_english_do_not_get_into_a_spanish_script():
    from yan.content.quality import foreign_lines
    bad = ["Aquesta atracció gravitatòria va marcar el segon gran pas dins la fase d'arribada.",
           "Durant els últims 4.500 milions d'anys, Mercuri hauria perdut uns 23 km de diàmetre, molt més del que es creia.",
           "The probe was launched from Kourou and they have been waiting for this moment."]
    for x in bad:
        assert foreign_lines([x], "es") == [x], x
    ok = ["El premio se lo disputan The Legend of Zelda: Ocarina of Time y Marvel's Wolverine, de Insomniac.",
          "Big Walk y Life is Strange: Reunion compiten con This War of Mine.", "La nave Messenger llegó a Mercurio en 2011 y fue la primera.",
          "Gears of War: E-Day, Sea of Thieves, Horizon y God of War Laufey son los favoritos de los usuarios."]
    assert foreign_lines(ok, "es") == []
    assert foreign_lines(["Europa i el Japó arriben avui a Mercuri, el planeta més esquiu del sistema solar"], "es", least=2)
    assert not foreign_lines(["Once coches utilitarios para los conductores que todavía no contemplan comprar un eléctrico"], "es", least=2)
    assert foreign_lines(bad, "en") == []
