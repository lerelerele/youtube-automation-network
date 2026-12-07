"""EERS-4 (dueño, 24-11-2026): «Revisa todas las pronunciaciones problemáticas para que hable bien todas las opciones
en castellano». One block per category; spoken() without lexicon unless the case is a respelling."""
from pathlib import Path

import pytest

from yan.production.tts.normalize import load_lexicon, spoken

ROOT = Path(__file__).resolve().parents[1]
LEX = load_lexicon("es", ROOT)


def S(x):
    return spoken(x, "es", {})


def SL(x):
    return spoken(x, "es", LEX)


NUMEROS = {  # género y apócope ante sustantivo; escala larga (billón = 10^12)
    "21 personas": "veintiuna personas", "1 persona": "una persona", "31 unidades": "treinta y una unidades",
    "41 especies": "cuarenta y una especies", "21 años": "veintiún años", "101 años": "ciento un años",
    "1 millón": "un millón", "1 billón de euros": "un billón de euros", "21 mil años": "veintiún mil años",
    "1 de enero": "uno de enero", "Fórmula 1 tiene": "Fórmula uno tiene", "uno de ellos": "uno de ellos",
    "200 unidades": "doscientas unidades", "3,5 por ciento": "tres coma cinco por ciento", "-5": "menos cinco",
    "1.500.000": "un millón quinientos mil", "25%": "veinticinco por ciento",
    "0,9 y 1,1 segundos": "cero coma nueve y uno coma uno segundos", "de 6,1 pulgadas": "de seis coma uno pulgadas",
    "de 1 kg cada uno": "de un kilo cada uno", "a 1 litro por hora": "a un litro por hora", "1001 noches": "mil una noches",
}
MONEDA = {
    "10 M€": "diez millones de euros", "$1000M": "mil millones de dólares", "$1500M": "mil quinientos millones de dólares",
    "3.000 millones €": "tres mil millones de euros", "20 €/mes": "veinte euros al mes",
    "0,15 €/kWh": "cero coma quince euros por kilovatio hora", "valorada en 131.6M$": "valorada en ciento treinta y uno coma seis millones de dólares",
}
UNIDADES = {
    "500 MHz": "quinientos megahercios", "3 nm": "tres nanómetros", "1 g de sal": "un gramo de sal", "200 ml": "doscientos mililitros",
    "1,5 l": "uno coma cinco litros", "300 CV": "trescientos caballos", "1 CV": "un caballo", "100 W": "cien vatios",
    "5 Gy": "cinco grays", "1 h": "una hora", "24 h": "veinticuatro horas", "60 fps": "sesenta fotogramas por segundo",
    "1 Gbps": "un giga por segundo", "120 km/h": "ciento veinte kilómetros por hora", "mide 1 m²": "mide un metro cuadrado",
    "a 400 ºC": "a cuatrocientos grados", "de 178º.": "de ciento setenta y ocho grados.", "giro de 90º": "giro de noventa grados",
    # 26-11-2026: number + unit, with or without a space (48V / 150 CV in motor-es)
    "48V": "cuarenta y ocho voltios", "48 V": "cuarenta y ocho voltios", "1V": "un voltio", "1 V": "un voltio",
    "150CV": "ciento cincuenta caballos", "150 CV": "ciento cincuenta caballos",
    "La versión de acceso ofrece 150 CV y es más que suficiente para divertirse":
        "La versión de acceso ofrece ciento cincuenta caballos y es más que suficiente para divertirse",
    "¿Sabes por qué es tan eficiente? Gracias al sistema de 48V MHEV":
        "¿Sabes por qué es tan eficiente? Gracias al sistema de cuarenta y ocho voltios eme-hache-e-uve",
    "90 kW": "noventa kilovatios", "1 kW": "un kilovatio", "50 kWh": "cincuenta kilovatios hora", "1 kWh": "un kilovatio hora",
    "400 Nm": "cuatrocientos newtons metro", "1 Nm": "un newton metro",
    "2000 cc": "dos mil centímetros cúbicos", "1 cc": "un centímetro cúbico",
    "5000 mAh": "cinco mil miliamperios hora", "1 mAh": "un miliamperio hora",
    "Un motor de 150CV con sistema de 48V": "Un motor de ciento cincuenta caballos con sistema de cuarenta y ocho voltios",
}


HABER_VS_HECTAREAS = {
    # 28-11-2026: «300 ha demostrado» is the verb haber, not hectáreas (motor-es, Tank 300)
    "Durante un día lluvioso, el Tank 300 ha demostrado una facilidad pasmosa para circular por el barro.":
        "Durante un día lluvioso, el Tank trescientos ha demostrado una facilidad pasmosa para circular por el barro.",
    "el Tank 300 ha demostrado una facilidad pasmosa": "el Tank trescientos ha demostrado una facilidad pasmosa",
    "2020 ha sido un año": "dos mil veinte ha sido un año",
    "el Tank 300 ha sido presentado": "el Tank trescientos ha sido presentado",
    "el Tank 300 ha hecho un buen papel": "el Tank trescientos ha hecho un buen papel",
    "PlayStation 5 ha vendido 38 millones": "PlayStation cinco ha vendido treinta y ocho millones",
    "el Renault 5 ha matriculado 4.666 unidades": "el Renault cinco ha matriculado cuatro mil seiscientas sesenta y seis unidades",
    "el modelo 300 has demostrado": "el modelo trescientos has demostrado",
    "el Tank 300 ha de demostrar su valía": "el Tank trescientos ha de demostrar su valía",
    # real hectares must keep working
    "una finca de 300 ha": "una finca de trescientas hectáreas",
    "300 ha de viñedo": "trescientas hectáreas de viñedo",
    "300 ha de solar": "trescientas hectáreas de solar",
    "300 ha.": "trescientas hectáreas.",
    "300ha": "trescientas hectáreas",
    "1 ha": "una hectárea",
    "1 ha de bosque": "una hectárea de bosque",
    "300 has de viñedo": "trescientas hectáreas de viñedo",
    "300 ha, según el catastro": "trescientas hectáreas, según el catastro",
    "300 ha dedicadas al olivo": "trescientas hectáreas dedicadas al olivo",
    "1 ha dedicada al olivo": "una hectárea dedicada al olivo",
    "300 ha cubiertas de nieve": "trescientas hectáreas cubiertas de nieve",
}

HORAS_FECHAS = {
    "Empieza a las 15:30 h.": "Empieza a las quince y treinta.", "Abre a las 9:00": "Abre a las nueve en punto",
    "Cierra 21:45": "Cierra veintiuna y cuarenta y cinco", "relación 16:9": "relación dieciséis a nueve",
    "marcador 4:1": "marcador cuatro a uno", "la temporada 2025/26": "la temporada dos mil veinticinco veintiséis",
    "en 2027-28": "en dos mil veintisiete a veintiocho",
    "entre 1939-1945": "entre mil novecientos treinta y nueve y mil novecientos cuarenta y cinco",
    "ganó 2-1": "ganó dos a uno",
}
SIMBOLOS = {
    "1/2 taza": "media taza", "24/7": "veinticuatro siete", "9/10 casos": "nueve de cada diez casos", "3+2": "tres más dos",
    "x2 más rápido": "por dos más rápido", "@tdm": "arroba te-de-eme", "#ciencia": "hashtag ciencia",
    "www.nasa.gov": "uve doble uve doble uve doble punto nasa punto gov", "info@yan.es": "info arroba yan punto es",
    "CO₂": "ce-o dos", "Covid-19": "Covid diecinueve",
}
ORDINALES = {
    "el 1.º puesto": "el primer puesto", "la 2.ª guerra": "la segunda guerra", "el 3er puesto": "el tercer puesto",
    "el 1er día": "el primer día", "la 5ª edición": "la quinta edición", "quedó 5º en": "quedó quinto en",
    "nº 1": "número uno", "n.º 5": "número cinco",
}
VERSIONES = {
    "versión 2.1": "versión dos punto uno", "El parche 1.03 introdujo": "El parche uno punto cero tres introdujo",
    "One UI 9.5.": "One u-i nueve punto cinco.", "El 29.3% de": "El veintinueve coma tres por ciento de",
    "motor de 2.4 litros": "motor de dos coma cuatro litros",
    "iOS 27.3 y el parche": "iOS veintisiete punto tres y el parche", "valorada en 89.9 millones": "valorada en ochenta y nueve coma nueve millones",
}
ABREVIATURAS = {
    "aprox. 30": "aproximadamente treinta", "p. ej. el": "por ejemplo el", "Sr. López": "señor López",
    "Dra. Pérez": "doctora Pérez", "perros, gatos, etc. Y luego": "perros, gatos, etcétera. Y luego",
    "PSG vs. Madrid": "pe-ese-ge contra Madrid",
}
LETRAS = {
    "Vera C. Rubin acaba": "Vera ce Rubin acaba", "E. coli es": "e coli es", "la Gen Z. Los hombres": "la Gen zeta. Los hombres",
    "George R. R. Martin": "George erre erre Martin", "La bacteria E. coli.": "La bacteria e coli.", "Aprox. 30 kilos": "aproximadamente treinta kilos", "Plan B. Luego": "Plan B. Luego", "la generación X": "la generación equis",
    "Planeta X2": "Planeta equis dos", "En el siglo III a. C. llegaron.": "En el siglo tercero antes de Cristo llegaron.",
}
SIGLAS_Y_NOMBRES = {  # con el léxico de assets/lexicon/es.toml
    "la NASA": "la nasa", "la OTAN": "la otan", "la DGT": "la de-ge-te", "EE. UU.": "Estados Unidos", "SEAT": "séat",
    "PSOE": "pesóe", "ONG": "o-ene-ge", "ADN": "a-de-ene", "ARN": "a-erre-ene", "H2O": "hache-dos-o", "I+D": "i más de",
    "USB-C": "u-ese-be-ce", "iOS 27.3": "ái-o-ese veintisiete punto tres", "Face ID": "féis ai di",
    "3DJuegos": "tres de juegos", "PcComponentes": "pe-cé componentes", "Huawei": "juawéi", "Wallapop": "guálapop",
    "Patryk": "Pátrik", "Jensen Huang": "Yénsen Juang", "Geoff Keighley": "Yef Kíli", "Xbox Series X": "éx box síries éx",
    "GTA VI": "ge-te-a seis", "Felipe VI": "Felipe sexto", "siglo XXI": "siglo veintiuno",
    "Nvidia": "envidia", "una IA": "una i-a", "Claude": "clod", "un SUV": "un súf", "BYD": "be-i-de",
    "Volkswagen": "folksvaguen", "Peugeot": "péyot", "Weyler": "Véiler", "Lykawka": "Likafka",
    "The Witcher": "da Güícher", "Edgerunners": "Édchráners", "Leapmotor": "Líp mótor", "Xbox": "éx box",
}


@pytest.mark.parametrize("a,b", list(NUMEROS.items()))
def test_numeros(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(MONEDA.items()))
def test_moneda(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(UNIDADES.items()))
def test_unidades(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(HABER_VS_HECTAREAS.items()))
def test_haber_vs_hectareas(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(HORAS_FECHAS.items()))
def test_horas_y_fechas(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(SIMBOLOS.items()))
def test_simbolos(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(ORDINALES.items()))
def test_ordinales(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(VERSIONES.items()))
def test_versiones(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(ABREVIATURAS.items()))
def test_abreviaturas(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(LETRAS.items()))
def test_letras_sueltas(a, b):
    assert S(a) == b


@pytest.mark.parametrize("a,b", list(SIGLAS_Y_NOMBRES.items()))
def test_siglas_y_nombres(a, b):
    assert SL(a) == b


def test_lexicon_has_no_junk_auto_entries():
    for bad in ("400ºC", "3djuegós", "geóff"):
        assert bad not in LEX and bad not in LEX.values()


def test_other_languages_untouched():
    assert spoken("21 personas", "en", {}) != "veintiuna personas"


def test_arroba_handle_is_spelled():
    assert S("@tdm") == "arroba te-de-eme"
    assert "arroba yan punto es" in S("info@yan.es")  # emails stay un-spelled


def test_whisper_homophones_v_b_and_y_i():
    from yan.production.tts.normalize import comparable, qa_check, fold_homophones
    assert fold_homophones(["veiler"], "es") == ["beiler"]
    assert fold_homophones(["y", "mas", "de"], "es") == ["i", "mas", "de"]
    assert comparable("i más de", "es", {}) == comparable("y más de", "es", {})
    # I+D: Whisper heard «y más de»; that is correct to the Spanish ear.
    ok, score, reason = qa_check("Inversión en I+D", "Inversión en i más de", "inversión en y más de", "es", LEX)
    assert ok and score >= 0.86 and reason is None
    # v/b: «Véiler» heard as «Beiler» must not be penalised (same phoneme in Spanish).
    ok_v, score_v, reason_v = qa_check("El general Weyler", "El general Véiler", "el general Beiler", "es", LEX)
    assert ok_v and score_v >= 0.86 and reason_v is None


def test_spanish_acronyms_are_hyphenated_without_commas():
    from yan.production.tts.normalize import join_spelled, spell
    assert "," not in spell("BYD", "es")
    assert spell("CPU", "es") == "ce-pe-u"
    assert join_spelled(["be", "i", "de"], "es") == "be-i-de"
    assert join_spelled(["be", "i", "de"], "en") == "be i de"
    assert SL("BYD") == "be-i-de"
    assert SL("una IA") == "una i-a"
    assert "," not in SL("BYD")

def test_units_do_not_steal_roman_v_or_letters():
    """A lone V (letter or Roman) and sequel titles stay as they are; only a number+V is voltios."""
    assert S("siglo V") == "siglo quinto"
    assert S("entre los siglos III y V") == "entre los siglos tercero y quinto"
    assert S("Felipe V") == "Felipe quinto"
    assert SL("GTA V") == "ge-te-a cinco"
    assert SL("GTA VI") == "ge-te-a seis"
    assert S("la V de Vendetta") == "la V de Vendetta"
    assert S("Serie V") == "Serie V"
    # 02-12: roman numerals of two or more letters after a capitalised title (like GTA VI)
    assert S("Dawn of War IV") == "Dawn of War cuatro"
    assert S("Diablo IV") == "Diablo cuatro"
    assert S("Warhammer 40,000: Dawn of War IV") == "Warhammer cuarenta coma cero cero cero: Dawn of War cuatro"
    assert S("Final Fantasy XVI") == "Final Fantasy dieciséis"
    assert S("Civilization VI") == "Civilization seis"
    assert S("48 V") == "cuarenta y ocho voltios"
    assert S("150CV") == "ciento cincuenta caballos"

    # 02-12: roman numerals of two or more letters after a capitalised title (like GTA VI)
    assert S("Dawn of War IV") == "Dawn of War cuatro"
    assert S("Diablo IV") == "Diablo cuatro"
    assert S("Warhammer 40,000: Dawn of War IV") == "Warhammer cuarenta coma cero cero cero: Dawn of War cuatro"
    assert S("Final Fantasy XVI") == "Final Fantasy dieciséis"
    assert S("Civilization VI") == "Civilization seis"
    assert S("48 V") == "cuarenta y ocho voltios"
    assert S("150CV") == "ciento cincuenta caballos"

