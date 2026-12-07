"""Text normalisation for speech: what is WRITTEN ("369%", "GPU", "4:1", "Counterpoint") becomes what must
be SAID ("trescientos sesenta y nueve por ciento", "ge pe u", "cuatro a uno", "Cáunterpoint").

Voice-cloning models read digits, symbols, acronyms and foreign brand names unreliably; that was the
"no pronuncia bien" problem. Captions keep the written form; only the TTS engine gets the spoken form.

This module is self-contained on purpose (stdlib + optional num2words): the TTS worker loads it by file
path inside another virtualenv to score what the speech recogniser heard.

Lexicon: assets/lexicon/<lang>.toml   [words] written = "spoken"   (case-insensitive, whole words)
         plus [voice.lexicon] in channel.toml for channel-specific names.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

try:
    from num2words import num2words as _n2w
except ImportError:  # pragma: no cover
    _n2w = None

N2W = {"es": "es", "en": "en", "pt": "pt_BR", "de": "de", "it": "it", "fr": "fr"}

LETTERS = {
    "es": dict(a="a", b="be", c="ce", d="de", e="e", f="efe", g="ge", h="hache", i="i", j="jota", k="ka", l="ele",
               m="eme", n="ene", o="o", p="pe", q="cu", r="erre", s="ese", t="te", u="u", v="uve", w="uve doble",
               x="equis", y="i griega", z="zeta"),
    "en": dict(a="ay", b="bee", c="see", d="dee", e="ee", f="eff", g="jee", h="aitch", i="eye", j="jay", k="kay",
               l="el", m="em", n="en", o="oh", p="pee", q="cue", r="ar", s="ess", t="tee", u="you", v="vee",
               w="double you", x="ex", y="why", z="zee"),
    "pt": dict(a="a", b="bê", c="cê", d="dê", e="é", f="éfe", g="gê", h="agá", i="i", j="jota", k="cá", l="éle",
               m="eme", n="ene", o="ó", p="pê", q="quê", r="érre", s="ésse", t="tê", u="u", v="vê", w="dáblio",
               x="xis", y="ípsilon", z="zê"),
    "de": dict(a="a", b="be", c="tse", d="de", e="e", f="eff", g="ge", h="ha", i="i", j="jott", k="ka", l="ell",
               m="emm", n="enn", o="o", p="pe", q="ku", r="err", s="ess", t="te", u="u", v="fau", w="we", x="iks",
               y="üpsilon", z="tsett"),
    "it": dict(a="a", b="bi", c="ci", d="di", e="e", f="effe", g="gi", h="acca", i="i", j="i lunga", k="cappa",
               l="elle", m="emme", n="enne", o="o", p="pi", q="cu", r="erre", s="esse", t="ti", u="u", v="vu",
               w="doppia vu", x="ics", y="ipsilon", z="zeta"),
}
WORDS = {
    "es": dict(percent="por ciento", plus="más", minus="menos", ratio="a", times="veces", point="coma", euro="euros",
               dollar="dólares", arrow="a", vs="contra", and_="y", million="millones", billion="mil millones",
               q="trimestre"),
    "en": dict(percent="percent", plus="plus", minus="minus", ratio="to", times="times", point="point", euro="euros",
               dollar="dollars", arrow="to", vs="versus", and_="and", million="million", billion="billion",
               q="quarter"),
    "pt": dict(percent="por cento", plus="mais", minus="menos", ratio="para", times="vezes", point="vírgula",
               euro="euros", dollar="dólares", arrow="para", vs="contra", and_="e", million="milhões",
               billion="bilhões", q="trimestre"),
    "de": dict(percent="Prozent", plus="plus", minus="minus", ratio="zu", times="mal", point="Komma", euro="Euro",
               dollar="Dollar", arrow="auf", vs="gegen", and_="und", million="Millionen", billion="Milliarden",
               q="Quartal"),
    "it": dict(percent="per cento", plus="più", minus="meno", ratio="a", times="volte", point="virgola", euro="euro",
               dollar="dollari", arrow="a", vs="contro", and_="e", million="milioni", billion="miliardi",
               q="trimestre"),
}
UNITS = {
    "TB": dict(es="teras", en="terabytes", pt="teras", de="Terabyte", it="tera"),
    "GB": dict(es="gigas", en="gigabytes", pt="gigas", de="Gigabyte", it="giga"),
    "MB": dict(es="megas", en="megabytes", pt="megas", de="Megabyte", it="mega"),
    "km": dict(es="kilómetros", en="kilometers", pt="quilômetros", de="Kilometer", it="chilometri"),
    "kg": dict(es="kilos", en="kilograms", pt="quilos", de="Kilogramm", it="chili"),
    "mAh": dict(es="miliamperios hora", en="milliamp hours", pt="miliamperes hora", de="Milliamperestunden",
                it="milliampere ora"),
    "GHz": dict(es="gigahercios", en="gigahertz", pt="gigahertz", de="Gigahertz", it="gigahertz"),
    "Hz": dict(es="hercios", en="hertz", pt="hertz", de="Hertz", it="hertz"),
}
ORD_Q = {"es": ["primer", "segundo", "tercer", "cuarto"], "pt": ["primeiro", "segundo", "terceiro", "quarto"],
         "de": ["erstes", "zweites", "drittes", "viertes"], "it": ["primo", "secondo", "terzo", "quarto"]}


def _quarter(n: int, lang: str) -> str:
    w = WORDS[lang]["q"]
    return f"{w} {_num(n, lang)}" if lang == "en" else f"{ORD_Q[lang][n - 1]} {w}"


DEGREES = dict(es="grados", en="degrees", pt="graus", de="Grad", it="gradi", fr="degrés")
# "180ºC", "400 °C", "28°" (but not the ordinal "1º"): without this the voice said «ciento ochenta mucé» (23-11)
_DEG = re.compile("(?<=[0-9])[  ]?(?:[°º][ ]?([CF])(?![A-Za-z])|°)")


# "a las 18:24" is a time, not a 4:1 score: it was read «dieciocho a veinticuatro» (23-11)
_CLOCK_ES = re.compile("([Ll]as? |[Hh]ora[s]? )([01]?[0-9]|2[0-3])[:.]([0-5][0-9])(?![0-9:.]?[0-9])")


def clock(text: str, lang: str) -> str:
    if lang != "es":
        return text

    def say(m):
        h = {1: "una", 21: "veintiuna"}.get(int(m.group(2)), m.group(2).lstrip("0") or "0")
        mm = int(m.group(3))
        return m.group(1) + (f"{h} en punto" if mm == 0 else f"{h} y {mm}")
    return _CLOCK_ES.sub(say, text)


# "10 000 millones" (the Academy's thousands space) was read «diez cero millones» (owner, 24-11)
_SPACED = re.compile(r"(?<![\d.,:/-])(\d{1,3})((?:[ \u00a0\u202f\u2009]\d{3})+)(?![\d])")
# lexicon entries that are also common words: the brand needs its capital and cannot open a sentence («crucial» was read «crúshal»)
_AMBIGUOUS = {"crucial"}


def join_thousands(text: str, lang: str) -> str:
    sep = "." if lang in DECIMAL_COMMA else ","
    return _SPACED.sub(lambda m: m.group(1) + re.sub(r"\D", "", m.group(2)) if lang in ("zh", "ja") else
                       m.group(1) + "".join(sep + x for x in re.findall(r"\d{3}", m.group(2))), text)


def degrees(text: str, lang: str) -> str:
    w = DEGREES.get(lang, DEGREES["en"])
    return _DEG.sub(lambda m: f" {w}" + (" Fahrenheit" if m.group(1) == "F" else ""), text)


# ------------------------------------------------------------------ Roman numerals (owner, 24-11: «siglo equis equis», «Felipe i i»)
_ROMAN = r"(?:M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))"
_RTOK = rf"(?=[IVXLCDM])({_ROMAN})(?![\w'’|-]|\.\w)"
_UNITS_ES = ["", "un", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce", "trece", "catorce",
             "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve", "veinte", "veintiuno", "veintidós", "veintitrés",
             "veinticuatro", "veinticinco", "veintiséis", "veintisiete", "veintiocho", "veintinueve"]
_TENS_ES = {3: "treinta", 4: "cuarenta", 5: "cincuenta", 6: "sesenta", 7: "setenta", 8: "ochenta", 9: "noventa"}
_ORD1 = ["", "primer", "segund", "tercer", "cuart", "quint", "sext", "séptim", "octav", "noven"]
_ORD10 = {1: "décim", 2: "vigésim", 3: "trigésim", 4: "cuadragésim", 5: "quincuagésim", 6: "sexagésim", 7: "septuagésim",
          8: "octogésim", 9: "nonagésim"}
# Numbered sequels that keep roman→number (owner, 24-11-2026): GTA VI → seis.
# Same phrases also live in assets/lexicon/es.toml.
_SEQUEL_TITLES = ("Grand Theft Auto", "GTA")
# Kings, queens, popes, emperors: Felipe VI → sexto (ordinals to 10; cardinals from 11, e.g. Luis XIV).
# Plus «rey/reina/papa/emperador/zar/príncipe + Capitalized + I–XXX».
_QUEENS = ("Isabel María Juana Catalina Cristina Margarita Ana Cleopatra Urraca Berenice Arsínoe Arsinoe Leonor Victoria Beatriz "
           "Blanca Teresa Carlota Guillermina Amalia Zenobia Elizabeth Mary").split()
_KINGS = ("Felipe Carlos Fernando Alfonso Juan Jaime Pedro Sancho Ramiro Enrique Luis Napoleón Guillermo Jorge Eduardo Ricardo Jacobo "
          "Federico Francisco José Leopoldo Nicolás Alejandro Iván Pablo Pío León Benedicto Gregorio Clemente Urbano Inocencio Sixto "
          "Julio Bonifacio Celestino Martín Adriano Nicolás Calixto Eugenio Honorio Pascual Silvestre Víctor Lucio Anastasio Esteban "
          "Ramsés Ramses Tutmosis Amenhotep Amenofis Seti Ptolomeo Darío Jerjes Artajerjes Ciro Filipo Antíoco Seleuco Constantino "
          "Teodosio Valentiniano Justiniano Constancio Graciano Mehmed Mohamed Mohammed Murad Selim Solimán Bayaceto Abderramán "
          "Hisham Alhakén Balduino Haakon Olaf Harald Gustavo Cristián Canuto Otón Conrado Rodolfo Maximiliano Humberto Manuel García "
          "Ordoño Bermudo Fruela Alarico Teodorico Eurico Recaredo Pipino Clodoveo Hugo Roberto Boris Simeón Hassan Abdalá Shapur "
          "Sapor Mitrídates Nabucodonosor Tiglatpileser Sargón Salmanasar Psamético Necao Osorkon Sheshonq Mentuhotep Senusret "
          "Sesostris Pepi Ramón Berenguer Wifredo Teobaldo Vlad Bogdan Ladislao Casimiro Segismundo Miguel Andrés Basilio Romano León "
          "Alejo Teófilo Heraclio Tiberio Fadrique Rainiero Alberto Amadeo Carlomán Childerico Dagoberto Lotario Tolomeo Antígono "
          "Demetrio Átalo Eumenes Moctezuma Huáscar Pakal Charles Edward Henry Louis Philip George William Thutmose Pio Leon Napoleon").split()
_COMPOUND_RULERS = ("Juan Pablo", "Juan Carlos")
_RULER_TITLES = r"(?:[Rr]ey|[Rr]eina|[Pp]apa|[Ee]mperador|[Ee]mperatriz|[Zz]ar|[Zz]arina|[Pp]ríncipe|[Pp]rincesa)"
_FEM_TITLES = {"reina", "emperatriz", "zarina", "princesa"}
_RULER_MAX = 30  # I–XXX


def roman_value(tok: str) -> int | None:
    if not tok or not re.fullmatch(_ROMAN, tok):
        return None
    v, total = dict(I=1, V=5, X=10, L=50, C=100, D=500, M=1000), 0
    for a, b in zip(tok, tok[1:] + " "):
        total += -v[a] if v.get(b, 0) > v[a] else v[a]
    return total


def _card_es(n: int) -> str:
    if n == 1:
        return "uno"
    if n < 30:
        return _UNITS_ES[n]
    if n < 100:
        return _TENS_ES[n // 10] + (f" y {_card_es(n % 10)}" if n % 10 else "")
    return _num(n, "es")


def _ord_es(n: int, fem: bool = False, short: bool = False) -> str:
    """short: before a masculine noun (primer congreso, tercer Reich)."""
    end = "a" if fem else "o"
    if n >= 100 or n < 1:
        return _card_es(n)
    d, u = divmod(n, 10)
    cut = short and not fem and u in (1, 3)
    if n == 11:
        return "undécim" + end
    if n == 12:
        return "duodécim" + end
    unit = _ORD1[u] + ("" if cut else end) if u else ""
    if d == 0:
        return unit
    if d == 1 and u:
        return {3: "decimo", 4: "decimo", 5: "decimo", 6: "decimo", 7: "decimo", 8: "decim", 9: "decimo"}[u] + unit
    return (_ORD10[d] + end + (" " + unit if unit else "")).strip()


def _century(n: int) -> str:
    return _ord_es(n) if n <= 10 else _card_es(n)


def _regnal(n: int, fem: bool = False) -> str | None:
    """Ordinals through décimo; cardinals from 11 (Luis catorce). Only I–XXX."""
    if not n or n > _RULER_MAX:
        return None
    return _ord_es(n, fem) if n <= 10 else _card_es(n)


def roman(text: str, lang: str) -> str:
    """Roman numerals become numbers after «siglo(s)» (also s./ss. and lists like «siglos XIX y XX»),
    when the token is clearly a roman year (rare, large values such as MCMXC), after a
    capitalised title (Dawn of War IV → cuatro, Diablo IV → cuatro; GTA VI → seis), or in
    royal/papal names (Felipe VI → sexto; above X, cardinals: Luis XIV → catorce).
    A lone I/V/X after a title stays as a letter (Serie V). Everything else stays as written:
    Planeta X2, a lone X, cromosomas XX. «a. C.» / «d. C.» are still expanded. Owner, 24-11-2026 / 02-12-2026."""
    if lang != "es" or not re.search(r"[IVXLCDM]", text):
        return text
    t = text.replace("\u00a0", " ").replace("\u202f", " ")
    # a. C. / d. C. ; the point that also closes the sentence stays
    era = {"a": "antes de Cristo", "d": "después de Cristo"}
    t = re.sub(r"(?<=[\w.)]) ?(?<![\w])([ad])\.? ?(?:de )?(?:J\.? ?)?C(?:\.|(?=[\s,;:)?!]|$))(\s*$|(?=\s+[A-ZÁÉÍÓÚ¿¡«\"]))?",
               lambda m: (" " if not m.group(0).startswith(" ") else " ") + era[m.group(1)] + ("." if m.group(2) is not None else ""), t)

    # centuries, also in lists: siglos XVI y XVII, siglos III a V, entre el siglo II y el IV
    def centuries(m):
        # split ranges first («XV-XVI») so the first numeral is not glued to the hyphen
        rest = re.sub(r"\s?[-–—]\s?", " a ", m.group(0)[len(m.group(1)):])
        out = re.sub(_RTOK, lambda k: _century(roman_value(k.group(1))) if k.group(1) else k.group(0), rest)
        word = {"s.": "siglo", "ss.": "siglos"}.get(m.group(1), m.group(1))
        return word + out
    t = re.sub(rf"(?<![\w])([Ss]iglos?|ss?\.)((?:\s?(?:[-–—,]|y|e|o|u|a|al|hasta|el|del|los|antes de Cristo|después de Cristo)\s?|\s)+(?=[IVXLCDM])"
               rf"{_ROMAN}(?![\w'’|]))+", centuries, t)

    # numbered sequels (explicit list; lexicon has the same phrases)
    def sequel(m):
        n = roman_value(m.group(2))
        return m.group(0) if not n else f"{m.group(1)} {_card_es(n)}"
    titles = "|".join(re.escape(x) for x in sorted(_SEQUEL_TITLES, key=len, reverse=True))
    t = re.sub(rf"(?<![\w])({titles}) {_RTOK}", sequel, t)

    # kings, queens, popes, emperors: given-name list (Juan Pablo before Juan) + title + Name I–XXX
    names = (*_COMPOUND_RULERS, *_QUEENS, *_KINGS)
    name_re = "|".join(re.escape(x) for x in sorted(set(names), key=len, reverse=True))
    queens = set(_QUEENS)

    def named(m):
        n = roman_value(m.group(2))
        last = m.group(1).split()[-1]
        said = _regnal(n, last in queens or m.group(1) in queens)
        return m.group(0) if not said else f"{m.group(1)} {said}"
    t = re.sub(rf"(?<![\w])({name_re}) {_RTOK}", named, t)

    def titled(m):
        title, name, tok = m.group(1), m.group(2), m.group(3)
        fem = title.strip().lower() in _FEM_TITLES or name.split()[-1] in queens
        said = _regnal(roman_value(tok), fem)
        return m.group(0) if not said else f"{title}{name} {said}"
    cap = r"[A-ZÁÉÍÓÚÜÑ][\wáéíóúüñ'-]+"
    t = re.sub(rf"(?<![\w])({_RULER_TITLES}\s+)({cap}(?:\s+{cap})?) {_RTOK}", titled, t)


    # 02-12 (owner): roman numerals of two or more letters after a capitalised title
    # (Dawn of War IV, Diablo IV) are read as numbers, like GTA VI → seis.
    # Single I/V/X stay as letters (Serie V). Runs after siglo/rulers so those stay ordinal.
    _PARTICLE = r"(?:[Oo]f|[Tt]he|[Aa]nd|[Dd]e|[Dd]el|[Dd]e la|[Dd]e los|[Dd]e las|[Yy]|[Ee]|[Dd]a|[Dd]o|[Vv]s\.?|[Vv]ersus)"
    _TWORD = r"[A-ZÁÉÍÓÚÜÑ][\w'’.-]*"
    _TITLE = rf"(?:{_TWORD}(?:\s+{_PARTICLE}\s+{_TWORD}|\s+{_TWORD})*)"

    _SEQUEL_MAX = 30  # I–XXX; keeps «Universo DC» (600) from becoming a number
    _NOT_TITLE = {"Artículo", "Artículos", "Capítulo", "Capítulos", "Anexo", "Anexos",
                  "Título", "Títulos", "Sección", "Secciones", "Apartado", "Apartados",
                  "Párrafo", "Párrafos", "Tomo", "Volumen", "Ley", "Enmienda", "Directiva", "Tratado"}

    def titled_sequel(m):
        tok = m.group(2)
        n = roman_value(tok)
        first = m.group(1).split()[0]
        # lone I/V/X: model letter (Serie V); large values: acronyms like DC
        if not n or len(tok) < 2 or n > _SEQUEL_MAX or first in _NOT_TITLE:
            return m.group(0)
        return f"{m.group(1)} {_card_es(n)}"
    t = re.sub(rf"(?<![\w])({_TITLE}) {_RTOK}", titled_sequel, t)

    # explicit roman years: «año MCMXC», or a standalone numeral ≥ 1000 with at least 3 letters
    def say_year(tok: str, prefix: str = "") -> str:
        n = roman_value(tok)
        if not n or n < 1000:
            return prefix + tok
        return prefix + _card_es(n)
    t = re.sub(rf"(?<![\w])([Aa]ños?\s+)({_ROMAN})(?![\w'’|-]|\.\w)",
               lambda m: say_year(m.group(2), m.group(1)), t)
    t = re.sub(rf"(?<![\w.])((?=[MDCLXVI]{{3,}}){_ROMAN})(?![\w'’|-]|\.\w)",
               lambda m: say_year(m.group(1)), t)
    return t


# "5.000 m²" was read «cinco mil m²» and "120 km/h" «kilómetros/h» (24-11)
_MEASURES_ES = {"l/100 km": "litros cada cien kilómetros", "km/h": "kilómetros por hora", "km/s": "kilómetros por segundo", "m/s": "metros por segundo",
                "km²": "kilómetros cuadrados", "km2": "kilómetros cuadrados", "m²": "metros cuadrados", "m2": "metros cuadrados",
                "cm²": "centímetros cuadrados", "km³": "kilómetros cúbicos", "m³": "metros cúbicos", "m3": "metros cúbicos",
                "kWh": "kilovatios hora", "kW": "kilovatios", "cm": "centímetros", "mm": "milímetros", "ha": "hectáreas", "has": "hectáreas",
                # EERS-4 (24-11): units the voice read raw («diez MHz», «tres nm», «ce uve»)
                "MHz": "megahercios", "nm": "nanómetros", "µm": "micras", "μm": "micras", "mg": "miligramos", "g": "gramos",
                "ml": "mililitros", "mL": "mililitros", "l": "litros", "CV": "caballos", "cv": "caballos", "W": "vatios",
                "V": "voltios", "v": "voltios", "Nm": "newtons metro", "cc": "centímetros cúbicos", "CC": "centímetros cúbicos",
                "mAh": "miliamperios hora",
                "Wh": "vatios hora", "MW": "megavatios", "MWh": "megavatios hora", "GW": "gigavatios", "GWh": "gigavatios hora",
                "Gy": "grays", "mGy": "miligrays", "Sv": "sieverts", "mSv": "milisieverts", "dB": "decibelios",
                "ms": "milisegundos", "min": "minutos", "h": "horas", "Mbps": "megas por segundo", "Gbps": "gigas por segundo",
                "fps": "fotogramas por segundo", "UA": "unidades astronómicas", "ua": "unidades astronómicas"}
_MEASURE_RE = re.compile(r"(?<![\w])([0-9][0-9.,]*)[ \u00a0\u202f]?(" + "|".join(re.escape(k) for k in sorted(_MEASURES_ES, key=len, reverse=True)) + r")(?![\w/²³])")

# «ha»/«has» are also the verb haber: «el Tank 300 ha demostrado» was read «trescientas hectáreas» (28-11)
_AMBIGUOUS_MEASURES = {"ha", "has"}
_HA_FEM_AGR = (
    "hechas dichas vistas puestas vueltas escritas abiertas rotas muertas cubiertas resueltas "
    "impresas presas fritas satisfechas deshechas dispuestas expuestas impuestas propuestas "
    "opuestas supuestas previstas descubiertas envueltas devueltas absueltas disueltas "
    "provistas inscritas descritas suscritas"
).split()
_HABER_DE_INF = (
    "ser estar hacer haber ir ver dar poder querer deber tener salir llegar pasar "
    "demostrar competir cumplir ofrecer costar incluir mantener quedar resultar entrar "
    "presentar superar conseguir lograr partir seguir volver existir aparecer "
    "desaparecer comenzar empezar terminar acabar ponerse hacerse adaptarse "
    "convertirse mostrarse enfrentarse"
).split()
_HA_CLOSE_RE = re.compile(
    r"(?i)^\s*(?:$|[,.;:!?…()\[\]«»\"“”'’\-–—¿¡]|"
    r"(?:y|e|o|u|ni|pero|aunque|sino|que|cual|cuales|cuya|cuyo|cuyas|cuyos|donde|cuando|como|"
    r"de|en|con|por|para|entre|sobre|desde|hasta|según|mediante|durante|tras|bajo|ante|contra|"
    r"hacia|sin|las|los|el|la|un|una|unos|unas)\b|"
    r"(?:[a-záéíóúüñ]+(?:adas|idas)|" + "|".join(_HA_FEM_AGR) + r")\b)"
)
_HABER_DE_RE = re.compile(
    r"(?i)^\s*de\s+(?:" + "|".join(re.escape(w) for w in _HABER_DE_INF) + r"|"
    r"[a-záéíóúüñ]{4,}(?:ificar|izar|ecer))(?:se|te|le|lo|la|les|las|los|me|nos|os)?\b"
)
_HA_FEM_SG_RE = re.compile(
    r"(?i)^\s*(?:[a-záéíóúüñ]+(?:ada|ida)|" + "|".join(w[:-1] for w in _HA_FEM_AGR) + r")\b"
)


def _is_land_measure(text: str, m: re.Match) -> bool:
    """True when «N ha/has» is a land area, not the verb haber."""
    if not re.search(r"[\s\u00a0\u202f]", text[m.end(1):m.start(2)]):
        return True  # «300ha»: the verb is written with a space
    rest = text[m.end():]
    if _HABER_DE_RE.match(rest):
        return False
    return bool(_HA_CLOSE_RE.match(rest) or _HA_FEM_SG_RE.match(rest))


def measures(text: str, lang: str) -> str:
    if lang != "es":
        return text

    def say(m):
        if m.group(2) in _AMBIGUOUS_MEASURES and not _is_land_measure(text, m):
            return m.group(0)
        unit = _MEASURES_ES[m.group(2)]
        if m.group(1) == "1":
            first = unit.split()[0]
            fem = first in ("hectáreas", "horas", "micras", "unidades", "toneladas", "pulgadas")
            unit = " ".join(w if i and w in ("por", "hora", "segundo", "cada", "cien", "kilómetros") else _singular_es(w)
                            for i, w in enumerate(unit.split()))
            return ("una " if fem else "un ") + unit
        return f"{m.group(1)} {unit}"
    return _MEASURE_RE.sub(say, text)


def _singular_es(w: str) -> str:
    if w.endswith("ades"):                       # unidades → unidad
        return w[:-2]
    return w[:-1] if w.endswith("s") else w


# ------------------------------------------------------------------ Castilian pre-pass (EERS-4, owner 24-11-2026:
# «Revisa todas las pronunciaciones problemáticas para que hable bien todas las opciones en castellano»)
_SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")   # CO₂ → CO2 (superscript ²/³ stay for m²)
_ABBR_ES = [  # (regex, spoken) — order matters: longer first
    (r"\b[Pp]\.\s?ej\.", "por ejemplo"), (r"\b[Aa]prox\.", "aproximadamente"), (r"\betc\.(?=\s+[A-ZÁÉÍÓÚ¿¡])", "etcétera."), (r"\betc\.(?=\s*$)", "etcétera."), (r"\betc\.", "etcétera"),
    (r"\bSras\.", "señoras"), (r"\bSres\.", "señores"), (r"\bSra\.", "señora"), (r"\bSr\.", "señor"),
    (r"\bDra\.", "doctora"), (r"\bDr\.", "doctor"), (r"\bProf\.", "profesor"), (r"\bvs\.?(?=\s)", "contra"),
    (r"\bpágs\.", "páginas"), (r"\bpág\.", "página"), (r"\bnúm\.", "número"), (r"\b[Nn]\.?\s?º(?=\s?\d)", "número"),
    (r"\bAvda\.", "avenida"), (r"\bapdo\.", "apartado"), (r"\bUd\.", "usted"), (r"\bUds\.", "ustedes"),
]
_MASC_SHORT = {"er": True, "ro": False, "do": False, "to": False, "vo": False, "no": False, "mo": False}
_URL = re.compile(r"(?<![\w@./-])(?:https?://)?(?:www\.)?[A-Za-z0-9][\w-]*(?:\.[\w-]+)*\.(?:com|es|org|net|io|ai|gov|eu|tv|app|dev|gg|me|info)(?:/[\w./%-]*)?(?![\w])")
_EMAIL = re.compile(r"(?<![\w.])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_FRACTIONS = {"1/2": "un medio", "1/3": "un tercio", "2/3": "dos tercios", "1/4": "un cuarto", "3/4": "tres cuartos",
              "24/7": "veinticuatro siete", "50/50": "cincuenta cincuenta", "1/10": "una décima parte"}
_NOT_INITIAL = {"Plan", "Tipo", "Vitamina", "Grupo", "Clase", "Fase", "Serie", "Modelo", "Opción", "Parte", "Nivel",
                "Planeta", "Hepatitis", "Sector", "Puerta", "Terminal", "Zona", "Categoría", "Cara", "Lado", "Equipo"}


_SENT_START = re.compile(r"\s+(?:El|La|Los|Las|Lo|Un|Una|Unos|Unas|En|Este|Esta|Estos|Estas|Ese|Esa|Pero|Y|Así|Ahora|Hoy|Con|"
                         r"Por|Para|Su|Sus|Es|Se|No|Al|Del|Si|Ya|Cuando|Aunque|Además|Sin|Tras|Desde|Hay|Eso|Esto|Mientras)\b")


def _say_web(tok: str) -> str:
    t = re.sub(r"^https?://", "", tok)
    t = re.sub(r"^www\.", "uve doble uve doble uve doble punto ", t)
    t = t.replace("@", " arroba ").replace(".", " punto ").replace("/", " barra ").replace("-", " guion ").replace("_", " guion bajo ")
    return re.sub(r"\s+", " ", t).strip()


def castellano(text: str, lang: str) -> str:
    """Written Castilian → what the voice must say, for everything the old pre-pass missed: ordinals (1.º, 2.ª, 3er),
    nº, abbreviations, URLs/e-mails, @/#, «10 M€» / «$1000M», ranges «2027-28», seasons «2025/26», fractions, «3+2»,
    «x2», software versions («iOS 27.3» → punto), clock times without «las», initials («Vera C. Rubin»), subscripts."""
    if lang != "es":
        return text
    t = text.translate(_SUBSCRIPTS)
    t = _EMAIL.sub(lambda m: _say_web(m.group(0)), t)
    t = _URL.sub(lambda m: _say_web(m.group(0)), t)
    def _at_handle(m):
        h = m.group(1)
        # Short letter handles (@tdm) must be spelled: «arroba tdm» was heard as «arroba de DEP».
        if h.isalpha() and 2 <= len(h) <= 5:
            return "arroba " + spell(h, lang)
        return "arroba " + h
    t = re.sub(r"(?<![\w])@(\w+)", _at_handle, t)
    t = re.sub(r"(?<![\w&])#(?=[A-Za-zÁÉÍÓÚáéíóúÑñ])", "hashtag ", t)
    for pat, rep in _ABBR_ES:
        t = re.sub(pat, rep, t)
    # ordinals: 1.º 2.ª 1º 3er 1.er 2do
    # «de 178º», «giro de 90º» are degrees, not ordinals
    t = re.sub(r"\b(de|a|hasta|unos|entre|y|los|sus|giro|ángulo|ángulos|rotación|inclinación) (\d{1,3})\s?º(?![CF\w])", r"\1 \2 grados", t)
    t = re.sub(r"(?<![\w.,])(\d{3})\s?º(?![CF\w])", r"\1 grados", t)
    t = re.sub(r"(?<![\w.,])(\d{1,3})\.?\s?º(?![CF\w])(?=(\s+(?!(?:de|del|y|o|en|con|que|a|al|por)\b)[a-záéíóúñ])?)",
               lambda m: _ord_es(int(m.group(1)), short=bool(m.group(2))), t)
    t = re.sub(r"(?<![\w.,])(\d{1,3})\.?\s?ª", lambda m: _ord_es(int(m.group(1)), fem=True), t)
    t = re.sub(r"(?<![\w.,])(\d{1,3})\.?(er|ro|do|to|vo|no|mo)\b",
               lambda m: _ord_es(int(m.group(1)), short=_MASC_SHORT[m.group(2)]), t)
    # money: 10 M€ / 1.500 M$ / $1000M / 3.000 millones €
    t = re.sub(rf"({NUM})\s?(?:M|mill\.?)\s?€", r"\1 millones de euros", t)
    t = re.sub(rf"({NUM})\s?(?:M|mill\.?)\s?\$", r"\1 millones de dólares", t)
    t = re.sub(rf"\$\s?({NUM})\s?(?:M|mill\.?)(?![\w])", r"\1 millones de dólares", t)
    t = re.sub(rf"\$\s?({NUM})\s?(?:B|bn)(?![\w])", r"\1 mil millones de dólares", t)
    t = re.sub(rf"\$\s?({NUM})\s?((?:mil )?mill[oó]n(?:es)?|billón|billones)(?![\w])", r"\1 \2 de dólares", t)
    t = re.sub(rf"({NUM})\s?((?:mil )?mill[oó]n(?:es)?|billón|billones)\s?€", r"\1 \2 de euros", t)
    t = re.sub(rf"({NUM})\s?((?:mil )?mill[oó]n(?:es)?|billón|billones)\s?\$", r"\1 \2 de dólares", t)
    t = re.sub(r"(€|\$|euros|dólares)\s?/\s?(mes|año|hora|día|kWh|kg|litro)\b",
               lambda m: f"{m.group(1)} al {m.group(2)}" if m.group(2) in ("mes", "año", "día") else
               f"{m.group(1)} por {'kilovatio hora' if m.group(2) == 'kWh' else 'kilo' if m.group(2) == 'kg' else m.group(2)}", t)
    t = re.sub(r"\b((?:y \d{1,2})|(?:en punto))\s?h\b(?![\w/])", r"\1", t)
    # clock time without «las»: 15:30 (h) → 15 y 30 ; 9:00 → 9 en punto
    t = re.sub(r"(?<![\d.,:])([01]?\d|2[0-3]):([0-5]\d)(?:\s?h\b)?(?![\d:])",
               lambda m: ({1: "una", 21: "veintiuna"}.get(int(m.group(1)), str(int(m.group(1)))) +
                          (" en punto" if m.group(2) == "00" else f" y {int(m.group(2))}")), t)
    # seasons 2025/26 and year ranges 2027-28 / 1939-1945 / 10-15
    t = re.sub(r"(?<![\w/.,])((?:19|20)\d\d)/(\d\d)(?![\w/])", r"\1 \2", t)
    t = re.sub(r"(?<![\w/.,])1/2\s+([a-záéíóúñ]+)", lambda m: ("media " if m.group(1).endswith("a") else "medio ") + m.group(1), t)
    for k, v in _FRACTIONS.items():
        t = re.sub(rf"(?<![\w/.,]){re.escape(k)}(?![\w/])", v, t)
    t = re.sub(r"(?<![\w/.,])(\d{1,3})/(\d{1,3})(?![\w/])", r"\1 de cada \2", t)
    t = re.sub(r"(?<![\w.,/-])(\d+(?:,\d+)?)\s?[-–]\s?(\d+(?:,\d+)?)(?![\w-]|[.,]\d)", r"\1 a \2", t)
    t = re.sub(r"\b([Ee]ntre (?:el |los |las )?\d[\d.,]*) a (?=\d)", r"\1 y ", t)       # entre 1939 y 1945
    t = re.sub(r"(?<=\d)\s?\+\s?(?=\d)", " más ", t)
    t = re.sub(r"(?<![\w])[x×]\s?(\d+(?:,\d+)?)(?![\w])", r"por \1", t)
    # versions: iOS 27.3, Android 16.1, tiny 2.1 → punto (Spanish decimals use a comma)
    def _pt(d):                                   # 1.03 → uno punto cero tres
        return " ".join(["0"] * (len(d) - len(d.lstrip("0")))) + (" " + d.lstrip("0") if d.lstrip("0") else "") if d.startswith("0") else d

    def version(m):
        prev, a, b, c = m.group(1), m.group(2), m.group(3), m.group(4)
        cue = c or re.search(r"(?:^|\s)(?:[A-Z][\w+-]*|[a-z]+[A-Z][\w]*|v|versión|versiones|actualización|parche|beta|update|firmware)\s$", prev)
        if not cue:
            return m.group(0)
        return prev + f"{a} punto {_pt(b)}".strip() + (f" punto {_pt(c)}" if c else "")
    t = re.sub(rf"(^|[\s\S]{{0,20}}?)(?<![\d.,])(\d{{1,3}})\.(\d{{1,2}})(?:\.(\d{{1,2}}))?(?![\d]|\.\d)(?!\s?(?:%|por ciento|M\b|mill|bill|mil\b|€|\$|euros|dólares|(?:l|g|kg|mg|km|cm|mm|m|nm|ml|h|s|GB|TB|MB|W|kW|V|A)\b|litros|grados|veces|horas|años|metros|kilos|segundos|pulgadas))",
               version, t)
    # initials: «Vera C. Rubin», «E. coli», «George R. R. Martin» → letter names
    L = LETTERS["es"]

    def initial(m):
        if m.group(1).strip() in _NOT_INITIAL:
            return m.group(0)
        return m.group(1) + L[m.group(2).lower()] + ("." if _SENT_START.match(t[m.end():]) else "")   # «Gen Z. Los…»
    for _ in range(2):
        t = re.sub(r"(^|(?<=[^\sad.][.!?] )|(?<=[¿¡\"«(] )|[A-ZÁÉÍÓÚ][a-záéíóúñü]+ )([A-Z])\.(?=\s+(?:[A-ZÁÉÍÓÚ]\.|[A-ZÁÉÍÓÚ]?[a-záéíóúñü]{2,}))",
                   initial, t)
    # «La bacteria E. coli», «H. sapiens»: capital + dot + lowercase word is an initial, not a sentence end
    t = re.sub(r"(?<=\s)(?<![ad]\.\s)(?<!J\.\s)(?<!de\s)([A-Z])\.\s+(?=[a-záéíóúñ]{3,})", lambda m: L[m.group(1).lower()] + " ", t)
    # letter-digit hyphen: USB-C stays (lexicon), «Covid-19» → «Covid 19»
    t = re.sub(r"(?<=[A-Za-z])-(?=\d)", " ", t)
    return t


# Apocope before nouns: «21 personas» → veintiuna personas, «1 billón» → un billón, «31 años» → treinta y un años
_FEM_NOUNS = set(("unidades toneladas personas especies horas veces hectáreas calorías moléculas células "
                 "estrellas víctimas mujeres islas ciudades generaciones décadas semanas páginas piezas copias vidas plazas "
                 "empresas partidas temporadas escuelas casas leyes naciones regiones plantas galaxias lunas pulgadas misiones "
                 "muertes bajas cartas canciones películas series familias especies naves armas balas fuentes razones "
                 "unidad tonelada persona especie hora vez hectárea caloría molécula célula estrella víctima mujer isla "
                 "ciudad generación década semana página pieza copia vida plaza empresa partida temporada escuela casa ley "
                 "nación región planta galaxia luna pulgada misión muerte carta canción película serie familia nave arma "
                 "micra micras toneladas noche noches semana partes parte").split())
_MASC_AFTER_UNO = {"millón", "billón", "mil", "año", "día", "mes", "euro", "dólar", "kilo", "gramo", "metro", "kilómetro",
                   "grado", "minuto", "segundo", "siglo", "punto", "voto", "gol", "jugador", "país", "planeta", "satélite",
                   "modelo", "coche", "juego", "nivel", "título", "litro", "vatio", "caballo", "giga", "tera", "mega",
                   "centímetro", "milímetro", "kilovatio", "megapíxel", "por", "contra"}
_UNO_STOP = {"de", "del", "coma", "punto", "y", "o", "a", "al", "en", "es", "son", "que", "más", "menos", "entre", "por",
             "como", "con", "se", "le", "lo", "la", "el", "los", "las"}


def apocope(text: str, lang: str) -> str:
    if lang != "es":
        return text

    def fix(m):
        head, uno, nxt = m.group(1) or "", m.group(2), m.group(3)
        before = text[:m.start()]
        if re.search(r"\bcoma\s*$", before):          # «uno coma uno segundos»: the decimal tail keeps «uno»
            return m.group(0)
        compound = bool(head) or uno == "veintiuno" or re.search(r"\b(?:ciento|cientos|cientas|mil|millones|millón)\s*$", before)
        low = nxt.lower()
        fem = low in _FEM_NOUNS or re.search(r"(ción|ciones|dad|dades|tud|tudes)$", low)
        if low in _UNO_STOP or low in ("dos", "tres", "seis"):
            return m.group(0)
        plural = low.endswith("s") or low in ("mil", "millón", "billón")
        if uno == "uno" and not head and not plural:   # bare «uno» + singular word: only before a known noun
            if fem:
                return "una " + nxt
            if low in _MASC_AFTER_UNO - {"por", "contra"}:
                return "un " + nxt
            return m.group(0)
        if not plural:
            return m.group(0)
        if not compound and low not in ("mil", "millones", "billones"):   # «1 kilos» → un kilo
            nxt = _singular_es(nxt) if nxt.endswith("s") else nxt
        if fem and low != "mil":
            return head + ("veintiuna" if uno == "veintiuno" else "una") + " " + nxt
        return head + ("veintiún" if uno == "veintiuno" else "un") + " " + nxt
    return re.sub(r"(?<![\w])((?:treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa) y )?(veintiuno|uno)\s+([a-záéíóúñü]+)",
                  fix, text)


# lone capital X (Xbox Series X, «la X», generación X) → letter name; roman X is handled earlier only after siglo/rulers
def lone_letters(text: str, lang: str) -> str:
    if lang != "es":
        return text
    return re.sub(r"(?<![\w.\-|/+&])X(?![\w'’|+&]|\.\w|-\w)", "equis", text)


DECIMAL_COMMA = {"es", "pt", "de", "it", "fr"}
VOWELS = set("aeiouáéíóúäöü")


def load_lexicon(lang: str, root: Path | None = None, extra: dict | None = None) -> dict:
    lex = {}
    if root:
        p = Path(root) / "assets" / "lexicon" / f"{lang}.toml"
        if p.exists():
            import tomllib
            with open(p, "rb") as f:
                lex.update(tomllib.load(f).get("words", {}))
    lex.update(extra or {})
    return lex


def _num(n, lang, to="cardinal"):
    if _n2w is None:
        return str(n)
    try:
        return _n2w(n, lang=N2W.get(lang, "en"), to=to)
    except (NotImplementedError, OverflowError, ValueError):
        return str(n)


def _parse_number(tok: str, lang: str) -> float | int | None:
    """'200.000' (es) -> 200000 ; '1,9' (es) -> 1.9 ; '200,000' (en) -> 200000 ; '1.9' (en) -> 1.9"""
    t = tok
    if lang in DECIMAL_COMMA:
        if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", t):
            t = t.replace(".", "")
        t = t.replace(",", ".")
    else:
        if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", t):
            t = t.replace(",", "")
    try:
        return int(t) if re.fullmatch(r"\d+", t) else float(t)
    except ValueError:
        return None


def say_number(tok: str, lang: str) -> str:
    n = _parse_number(tok, lang)
    if n is None:
        return tok
    if isinstance(n, float):
        whole, frac = str(tok).replace(".", ",").split(",")[0], re.split(r"[.,]", tok)[-1]
        w = WORDS.get(lang, WORDS["en"])
        frac_words = _num(int(frac), lang) if len(frac) <= 2 and not frac.startswith("0") else \
            " ".join(_num(int(d), lang) for d in frac)
        return f"{_num(int(whole.replace('.', '')), lang)} {w['point']} {frac_words}"
    if lang == "en" and 1100 <= n <= 2099 and len(tok) == 4:
        return _num(n, lang, "year")
    return _num(n, lang)


NUM = r"\d+(?:[.,]\d+)*"


# Spanish letter-spelling is hyphenated («be-i-de») so the voice reads the letters
# in one breath. Commas (and long spaces) made the owner hear an unnatural pause.
SPELL_JOIN_ES = "-"


def join_spelled(parts: list[str], lang: str) -> str:
    """Join letter names. Spanish uses hyphens; never commas."""
    clean = [p.replace(",", "").strip() for p in parts if p and p.replace(",", "").strip()]
    if lang == "es":
        return SPELL_JOIN_ES.join(p.replace(" ", SPELL_JOIN_ES) for p in clean)
    return " ".join(clean)


def spell(token: str, lang: str) -> str:
    L = LETTERS.get(lang, LETTERS["en"])
    out = []
    for ch in token:
        if ch.isdigit():
            out.append(_num(int(ch), lang))
        elif ch.lower() in L:
            out.append(L[ch.lower()])
    return join_spelled(out, lang)



_FEM_HUNDREDS = {"doscientos": "doscientas", "trescientos": "trescientas", "cuatrocientos": "cuatrocientas",
                 "quinientos": "quinientas", "seiscientos": "seiscientas", "setecientos": "setecientas",
                 "ochocientos": "ochocientas", "novecientos": "novecientas"}
# Head noun of the number phrase; «millones» stays masculine (doscientos millones de personas).
_FEM_COUNT = (r"unidades|toneladas|personas|especies|horas|veces|hectáreas|calorías|moléculas|células|"
              r"estrellas|víctimas|mujeres|islas|ciudades|generaciones|décadas|semanas|páginas|piezas|"
              r"copias|vidas")
_HUND_MASC = "|".join(_FEM_HUNDREDS)
_NUM_TAIL = (r"(?:\s+(?:y|mil|veinti\w+|treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa|"
             r"cien|ciento|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|trece|"
             r"catorce|quince|dieci\w+|veinte))*")


def agree_hundreds(text: str, lang: str) -> str:
    """200–900 before a feminine noun: doscientos unidades → doscientas unidades (also doscientas mil unidades,
    and coordinated ranges: trescientas cincuenta y quinientas unidades)."""
    if lang != "es":
        return text

    def flip_span(s: str) -> str:
        for a, b in _FEM_HUNDREDS.items():
            s = re.sub(rf"\b{a}\b", b, s)
        return s

    def fem_coord(m):
        if re.search(r"\bmillones\b", m.group(0)):
            return m.group(0)
        return flip_span(m.group(0))

    # «entre 350 y 500 unidades» / «500 y 800 unidades»: every hundred in the range agrees
    t = re.sub(rf"\b(?:entre\s+)?(?:{_HUND_MASC}){_NUM_TAIL}(?:\s+y\s+(?:{_HUND_MASC}){_NUM_TAIL})+\s+(?:{_FEM_COUNT})\b",
               fem_coord, text)

    def fem(m):
        tail = m.group(2)
        if re.search(r"\bmillones\b", tail):
            return m.group(0)
        return _FEM_HUNDREDS[m.group(1)] + tail + " " + m.group(3)
    return re.sub(rf"\b({_HUND_MASC})({_NUM_TAIL})\s+({_FEM_COUNT})\b", fem, t)


def spoken(text: str, lang: str, lexicon: dict | None = None) -> str:
    """Written text -> text to send to the TTS engine."""
    text = roman(measures(castellano(clock(degrees(join_thousands(text, lang), lang), lang), lang), lang), lang)
    if lang not in WORDS:  # zh / ja ...: models read digits natively; only apply the lexicon
        t = text
        for k, v in (lexicon or {}).items():
            t = re.sub(re.escape(k), v, t, flags=re.I)
        return t
    w = WORDS[lang]
    lex = lexicon or {}
    t = text.replace("’", "'").replace("–", "-").replace("—", ", ")

    # 1. lexicon: longest entries first, whole words, case-insensitive
    for k in sorted(lex, key=len, reverse=True):
        if k.lower() in _AMBIGUOUS:
            t = re.sub(rf"(?<=[\w,;:)] ){re.escape(k)}(?![\w])", lambda m, v=lex[k]: v, t)
            continue
        flags = 0 if k.isupper() else re.I  # ALL-CAPS keys are case-sensitive ("US" must not hit "us")
        t = re.sub(rf"(?<![\w]){re.escape(k)}(?![\w])", lambda m, v=lex[k]: v, t, flags=flags)

    # 2. symbols around numbers
    t = re.sub(r"(?<![\d.,:])(\d{1,3}):(\d{1,3})(?![\d:])", lambda m: f"{m.group(1)} {w['ratio']} {m.group(2)}", t)  # 4:1
    t = re.sub(r"\s?(→|->|»|➜)\s?", f" {w['arrow']} ", t)
    t = re.sub(rf"(?<![\w])\+\s?(?={NUM})", f"{w['plus']} ", t)
    t = re.sub(rf"(?<![\w])[-−]\s?(?={NUM})", f"{w['minus']} ", t)
    t = re.sub(rf"({NUM})\s?%", lambda m: f"{m.group(1)} {w['percent']}", t)
    t = re.sub(rf"({NUM})\s?[xX×](?![\w])", lambda m: f"{m.group(1)} {w['times']}", t)
    t = re.sub(rf"({NUM})\s?€", lambda m: f"{m.group(1)} {w['euro']}", t)
    t = re.sub(rf"\$\s?({NUM})", lambda m: f"{m.group(1)} {w['dollar']}", t)
    t = re.sub(rf"({NUM})\s?\$", lambda m: f"{m.group(1)} {w['dollar']}", t)
    t = re.sub(r"\b[TQ]([1-4])\b", lambda m: _quarter(int(m.group(1)), lang), t)                       # T3 / Q3
    t = re.sub(rf"({NUM})\s?({'|'.join(UNITS)})\b",
               lambda m: f"{m.group(1)} {UNITS[m.group(2)].get(lang, UNITS[m.group(2)]['en'])}", t)      # 2TB
    t = re.sub(rf"({NUM})\s?(M|millones|million)\b", lambda m: f"{m.group(1)} {w['million']}", t)
    t = t.replace("&", f" {w['and_']} ").replace("%", f" {w['percent']}")

    # 3. alphanumerics like 5G, 4K, DDR5 -> spell letters, say digits
    t = re.sub(r"\b(\d+)([A-Za-z]{1,2})\b", lambda m: f"{m.group(1)} {spell(m.group(2), lang)}", t)
    t = re.sub(r"\b([A-Z]{1,5})(\d+)\b", lambda m: f"{_acronym(m.group(1), lang)} {m.group(2)}", t)

    # 4. numbers
    t = re.sub(NUM, lambda m: say_number(m.group(0), lang), t)
    t = agree_hundreds(apocope(t, lang), lang)
    t = lone_letters(t, lang)

    # 5. remaining all-caps acronyms
    t = re.sub(r"\b[A-ZÁÉÍÓÚÑ]{2,6}\b", lambda m: _acronym(m.group(0), lang), t)
    return re.sub(r"\s+", " ", t).strip()


def _acronym(tok: str, lang: str) -> str:
    """Spell unless it reads as a word (RAM, NASA, LED): needs a vowel and no 3-consonant run."""
    low = tok.lower()
    readable = any(c in VOWELS for c in low) and not re.search(r"[^aeiouáéíóú]{3,}", low) and len(tok) >= 3 \
        and not (lang == "es" and re.match(r"(?![bcdfgpt][lr]|ch|ll|qu)[^aeiouáéíóú]{2}", low))    # MPO -> eme pe o, not «mpo»
    return low if readable else spell(tok, lang)


def fold_homophones(tokens: list[str], lang: str) -> list[str]:
    """Spanish ASR (Whisper included) often confuses v/b and the conjunction y/i.
    Fold them so an acceptable homophone is not scored as a miss («i más de» vs «y más de»)."""
    if lang != "es":
        return tokens
    out = []
    for tok in tokens:
        t = tok.replace("v", "b")
        if t == "y":
            t = "i"
        out.append(t)
    return out


def comparable(text: str, lang: str, lexicon: dict | None = None) -> list[str]:
    """Tokens for comparing intended text with a speech-recognition transcript: spoken form, lowercase,
    no accents, no punctuation. Spanish tokens are folded for v/b and y/i homophones."""
    t = spoken(text, lang, lexicon) if lang in WORDS else text
    t = unicodedata.normalize("NFKD", t.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    if lang not in WORDS:
        return [c for c in re.sub(r"[\W_]+", "", t)]
    return fold_homophones(re.findall(r"[a-z0-9ñ]+", t), lang)


def similarity(expected: list[str], heard: list[str]) -> float:
    import difflib
    if not expected:
        return 1.0
    return difflib.SequenceMatcher(None, expected, heard, autojunk=False).ratio()


_NUM_WORDS = {
    "es": {"cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez",
           "once", "doce", "trece", "catorce", "quince", "dieciseis", "diecisiete", "dieciocho", "diecinueve",
           "veinte", "veintiuno", "veintidos", "veintitres", "veinticuatro", "veinticinco", "veintiseis",
           "veintisiete", "veintiocho", "veintinueve", "treinta", "cuarenta", "cincuenta", "sesenta",
           "setenta", "ochenta", "noventa", "cien", "ciento", "doscientos", "trescientos", "cuatrocientos",
           "quinientos", "seiscientos", "setecientos", "ochocientos", "novecientos", "mil", "millon", "millones"},
    "en": {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
           "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
           "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred", "thousand", "million"},
}


def _is_num_token(tok: str, lang: str) -> bool:
    return tok.isdigit() or tok in _NUM_WORDS.get(lang, _NUM_WORDS["en"])


def _key_tokens(display_text: str, lang: str, lexicon: dict | None) -> set[str]:
    """Brand names, lexicon entries, and proper/model words that must not silently turn into another word."""
    keys: set[str] = set()
    lex = lexicon or {}
    for k in lex:
        if re.search(rf"(?<![\w]){re.escape(k)}(?![\w])", display_text, flags=0 if k.isupper() else re.I):
            keys.update(comparable(lex[k], lang, {}))
    for i, raw in enumerate(re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]+", display_text)):
        if (i > 0 and raw[:1].isupper()) or (any(c.isdigit() for c in raw) and any(c.isalpha() for c in raw)):
            keys.update(comparable(raw, lang, lex))
    return keys


def qa_check(display_text: str, spoken_text: str, heard_text: str, lang: str,
             lexicon: dict | None = None, threshold: float = 0.86) -> tuple[bool, float, str | None]:
    """Verify ASR transcript against expected text: global similarity + critical number/brand mismatches."""
    import difflib
    lex = lexicon or {}
    h = comparable(heard_text, lang, lex)
    e_disp = comparable(display_text, lang, lex)
    e_spok = comparable(spoken_text, lang, {})
    s_disp = similarity(e_disp, h)
    s_spok = similarity(e_spok, h)
    if s_disp >= s_spok:
        e, best_score = e_disp, s_disp
    else:
        e, best_score = e_spok, s_spok
    score = round(float(best_score), 3)
    if best_score < threshold:
        return False, score, f"similarity {score:.3f} < {threshold}"

    keys = _key_tokens(display_text, lang, lex)
    sm = difflib.SequenceMatcher(None, e, h, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        eseg = e[i1:i2]
        hseg = h[j1:j2]
        if tag == "replace":
            # Number substitution or turning a non-number (e.g. "Air") into a number (e.g. "8")
            e_nums = [t for t in eseg if _is_num_token(t, lang)]
            h_nums = [t for t in hseg if _is_num_token(t, lang)]
            if e_nums != h_nums:
                return False, score, f"number mismatch: {' '.join(eseg)} -> {' '.join(hseg)}"
            # Brand / proper noun / model token distorted beyond minor spelling variation
            for et in eseg:
                if et in keys:
                    best_tok = max((difflib.SequenceMatcher(None, et, ht, autojunk=False).ratio() for ht in hseg), default=0.0)
                    if best_tok < 0.78:
                        return False, score, f"keyword mismatch: {et} -> {' '.join(hseg)}"
        elif tag == "delete":
            for et in eseg:
                if _is_num_token(et, lang) or et in keys:
                    return False, score, f"missing keyword/number: {et}"
    return True, score, None
