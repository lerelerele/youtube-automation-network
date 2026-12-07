"""The same story in other sites (23-11-2026): candidates, confirmation, fact filter. No network, no model."""
from __future__ import annotations

import json
from datetime import date

from yan.research import moresources as m

TODAY = date.today().isoformat()
TOPIC = "La sonda BepiColombo llega a Mercurio tras ocho años de viaje"
SIG = [{"collector": "news", "title": TOPIC, "url": "https://www.a.es/1", "published_at": TODAY, "extra": {"claims": [
    "La sonda BepiColombo entró en la órbita de Mercurio el 21 de noviembre."]}}]


def _item(url, title, lead=""):
    return {"url": url, "title": title, "lead": lead, "published": TODAY}


POOL = [_item("https://b.es/x", "BepiColombo entra en la órbita de Mercurio"), _item("https://c.es/x", "Mercurio y Venus, el mapa del cielo de noviembre"),
        _item("https://www.a.es/2", "BepiColombo llega a Mercurio"),
        *[_item(f"https://n{i}.es/x", f"Las mejores ofertas en televisores número {i} para la casa del viaje") for i in range(40)]]
PAGE = ("<article><p>La sonda BepiColombo frenó con sus motores junto a Mercurio y quedó en órbita el 21 de noviembre de 2026.</p>"
        "<p>La nave BepiColombo separará sus dos orbitadores en Mercurio el 9 de diciembre, según el plan de vuelo previsto.</p>"
        "<p>El radar meteorológico de otro satélite detectó 45 tormentas el mismo día en el océano Atlántico norte.</p></article>" + "<p>x</p>" * 3)


class LLM:
    """same: does the page report the same event?; about: numbers of the facts about the story."""

    def __init__(self, same, about):
        self.same, self.about = bool(same), about

    def complete(self, prompt, system=None):
        if prompt.startswith("SAME_EVENT"):
            return json.dumps({"story": "s", "page": "p", "answer": "same" if self.same and "Venus" not in prompt.split("PAGE:")[1] else "other"})
        return json.dumps({"about": self.about})


def test_candidates_come_from_other_sites_and_share_rare_words():
    got = m.candidates(TOPIC, SIG, POOL)
    assert got[0]["url"] == "https://b.es/x"
    assert not any("a.es" in c["url"] or c["url"].startswith("https://n") for c in got)


def test_expand_keeps_only_facts_about_the_story_and_counts_the_site():
    from yan.content import budget
    out, notes = m.expand(TOPIC, SIG, LLM([1], [1, 2]), c=m.DEFAULTS, pool=POOL, get_html=lambda u: PAGE, allowed=lambda u: True)
    assert len(out) == 2 and len(out[1]["extra"]["claims"]) == 2
    assert not any("tormentas" in c for c in out[1]["extra"]["claims"])
    assert budget.independent_sources(out) == 2
    again = budget.harvest(out, fetch=lambda u: PAGE)          # the filtered page is not read whole again
    assert len(again[1]["extra"]["claims"]) == 2


def test_page_about_something_else_is_not_a_source():
    out, notes = m.expand(TOPIC, SIG, LLM([1], [3]), c=m.DEFAULTS, pool=POOL, get_html=lambda u: PAGE, allowed=lambda u: True)
    assert len(out) == 1 and "descartada" in notes[0]


def test_robots_and_failures_never_stop_the_video():
    out, _ = m.expand(TOPIC, SIG, LLM([1], [1, 2]), c=m.DEFAULTS, pool=POOL, get_html=lambda u: PAGE, allowed=lambda u: False)
    assert len(out) == 1

    def boom(u):
        raise OSError("red caída")
    out, _ = m.expand(TOPIC, SIG, LLM([1], [1, 2]), c=m.DEFAULTS, pool=POOL, get_html=boom, allowed=lambda u: True)
    assert len(out) == 1


def test_outbound_links_skip_own_site_shops_and_social():
    html = ('<p><a href="https://www.esa.int/nota">nota</a> <a href="https://a.es/otra">otra</a> <a href="https://www.amazon.es/x">x</a>'
            '<a href="https://x.com/y">y</a></p><footer><p><a href="https://z.com/q">q</a></p></footer>')
    assert m.outbound_links(html, "https://www.a.es/1") == ["https://www.esa.int/nota"]


def test_pool_remembers_and_survives_dead_feeds(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "all_feeds", lambda c: ["https://f.es/rss", "https://dead.es/rss"])

    def get(u):
        if "dead" in u:
            raise OSError("x")
        return (f"<rss><channel><item><title>Noticia</title><link>https://f.es/{n[0]}</link></item></channel></rss>").encode()
    n = [1]
    c = {**m.DEFAULTS, "refresh_minutes": 0}
    path = tmp_path / "pool.json"
    m.load_pool(c, path, get, with_db=False)
    n[0] = 2
    assert {i["url"] for i in m.load_pool(c, path, get, with_db=False)} == {"https://f.es/1", "https://f.es/2"}


def test_resume_uses_the_saved_evidence(tmp_path):
    f = tmp_path / "opportunity.json"
    f.write_text(json.dumps({"sources": [{"url": "https://saved.es"}]}), encoding="utf-8")
    assert m.for_long("x", {"topic": TOPIC}, SIG, None, f) == [{"url": "https://saved.es"}]


def test_merge_drops_repeated_old_and_noise_but_never_lists():
    a = ["La nave recorrió millones de kilómetros en años de viaje.", "La nave recorrió 10.000 millones de kilómetros en 8 años de viaje.",
         "El planeta tiene un núcleo enorme de hierro.", "El despegue ocurrirá el 3 de enero de 2020 desde Kurú.",
         "Será un momento de enorme suspense para todos.", "La agencia europea construyó uno de los orbitadores.",
         "Los paneles solares fallaron durante la primavera de 2024.", "La superficie alcanza 430 grados según la agencia."]
    lst = "Mejor RPG: Uno; Dos; Tres."
    sigs = [{"url": "https://a.es/1", "title": "t", "extra": {"claims": [*a, lst]}}]

    class Fake:
        def complete(self, prompt, system=None):
            assert "Mejor RPG" not in prompt
            return json.dumps({"same": [[1, 2], [3], [6, 7, 8]], "old": [4], "noise": ["5"]})
    out, note = m.merge_facts("t", sigs, Fake())
    left = out[0]["extra"]["claims"]
    assert a[1] in left and lst in left and not {a[0], a[3], a[4]} & set(left) and len(left) == 6
    assert "8 datos -> 5" in note and out[0]["extra"]["harvested"]


def test_merge_ignores_nonsense():
    words = ("alfa pino", "beta roca", "gamma mesa", "delta tren", "kappa flor", "sigma nube", "omega reloj", "theta barco")
    sigs = [{"url": "https://a.es/1", "title": "t", "extra": {"claims": [f"{w.title()} {w[::-1]} {w[2:]} va." for w in words]}}]

    class Fake:
        def complete(self, prompt, system=None):
            return json.dumps({"noise": list(range(1, 9))})
    assert m.merge_facts("t", sigs, Fake()) == (sigs, "")


def test_list_description_is_text():
    from yan.content import script as scr
    assert scr.sanitize({"description": ["Uno.", "https://a.es"], "beats": []})["description"] == "Uno.\nhttps://a.es"


def test_another_study_is_not_a_source_even_if_the_headline_passed():
    class Two(LLM):
        def complete(self, prompt, system=None):      # the headline looks the same, the page is about something else
            if prompt.startswith("SAME_EVENT") and "45 tormentas" in prompt:
                return json.dumps({"answer": "other", "page": "un estudio de tormentas"})
            return super().complete(prompt, system)
    out, notes = m.expand(TOPIC, SIG, Two([1], [1, 2]), c=m.DEFAULTS, pool=POOL, get_html=lambda u: PAGE, allowed=lambda u: True)
    assert len(out) == 1 and any("otra noticia" in n for n in notes)


def test_a_failed_judgement_is_a_no():
    class Bad:
        def complete(self, *a, **k):
            return "no sé"
    assert not m.same_event(TOPIC, SIG, "BepiColombo entra en órbita", ["x"], Bad())


def test_facts_that_lean_on_their_page_stay_out():
    assert m.loose("Después dejó correr esas órbitas en el ordenador, primero durante 10 millones de años y luego a lo largo de 1.000 millones.")
    assert m.loose("Esa coincidencia podría apuntar a una zona estable en torno a los 30 grados.")
    assert not m.loose("Los dos troyanos presentan inclinaciones cercanas a los 29 grados.")
    assert not m.loose("Después del despegue, la sonda BepiColombo pasó dos veces por Venus.")


def test_teaser_takes_the_moving_shots_of_its_long_video(tmp_path):
    from yan import teaser
    for d in ("v-L", "v-T"):
        (tmp_path / d).mkdir()
    for n in ("a.mp4", "b.mp4"):
        (tmp_path / n).write_bytes(b"x")
    (tmp_path / "v-T/pair.json").write_text(json.dumps({"long": "v-L"}), encoding="utf-8")
    (tmp_path / "v-L/script.json").write_text(json.dumps({"narration": ["La sonda despega", "El planeta Neptuno se mueve", "Foto fija"]}), encoding="utf-8")
    (tmp_path / "v-L/visuals.json").write_text(json.dumps({"media": [
        {"kind": "video", "path": str(tmp_path / "a.mp4"), "credit": "c"}, {"kind": "video", "path": str(tmp_path / "b.mp4"), "credit": "c"},
        {"kind": "image", "path": str(tmp_path / "a.mp4")}]}), encoding="utf-8")
    got = teaser.media_from_long(tmp_path / "v-T", ["Neptuno cambió de sitio", "Y la sonda", "Otra"])
    assert [g["path"][-5:] for g in got] == ["b.mp4", "a.mp4"]
    assert teaser.media_from_long(tmp_path / "v-L", ["x"]) == []


def test_pages_in_latin1_keep_their_accents():
    from yan.research import news
    s = "La hipótesis de Riemann: ¿qué regla siguen los números? " * 5
    assert news.decode_page(s.encode("utf-8")) == s
    assert news.decode_page(('<meta charset="iso-8859-15">' + s).encode("cp1252")).endswith(s)
    assert news.decode_page(s.encode("cp1252")) == s
    cut = s.encode("utf-8") + b"\xc3"
    assert news.decode_page(cut).startswith(s)
