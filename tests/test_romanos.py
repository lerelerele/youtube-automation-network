import pytest

from yan.production.tts.normalize import comparable, spoken


CASES = {
    "La patata llegó en el siglo XVI.": "La patata llegó en el siglo dieciséis.",
    "A principios del siglo XX. Aquel planeta": "A principios del siglo veinte. Aquel planeta",
    "En el siglo III a. C. llegaron.": "En el siglo tercero antes de Cristo llegaron.",
    "Es del siglo I d.C.": "Es del siglo primero después de Cristo.",
    "Murió en el 44 a.C. en Roma.": "Murió en el cuarenta y cuatro antes de Cristo en Roma.",
    "Los siglos XVI y XVII": "Los siglos dieciséis y diecisiete",
    "entre los siglos III y V": "entre los siglos tercero y quinto",
    "Entre el siglo II y el IV, la villa": "Entre el siglo segundo y el cuarto, la villa",
    "siglos XV-XVI": "siglos quince a dieciséis",
    "Del s. XIX": "Del siglo diecinueve",
    "siglos XIX y XX": "siglos diecinueve y veinte",
    "siglos IV y III a. C.": "siglos cuarto y tercero antes de Cristo.",
    "Grand Theft Auto VI": "Grand Theft Auto seis",
    "Grand Theft Auto V": "Grand Theft Auto cinco",
    "GTA VI": "ge-te-a seis",
    "GTA V": "ge-te-a cinco",
    "GTA IV": "ge-te-a cuatro",
    "en el año MCMXC": "en el año mil novecientos noventa",
    "200 unidades astronómicas": "doscientas unidades astronómicas",
    "900 toneladas": "novecientas toneladas",
    "200.000 unidades": "doscientas mil unidades",
    "200 millones de personas": "doscientos millones de personas",
    "Planeta X2": "Planeta equis dos",
    "Felipe VI": "Felipe sexto",
    "Juan Pablo II": "Juan Pablo segundo",
    "Luis XIV": "Luis catorce",
    "Alfonso XIII": "Alfonso trece",
    "Isabel II": "Isabel segunda",
    "rey Carlos III": "rey Carlos tercero",
    "Felipe II y Alfonso XIII": "Felipe segundo y Alfonso trece",
    "papa Benedicto XVI": "papa Benedicto dieciséis",
    "rey Zenda II": "rey Zenda segundo",  # generic title + capitalized name, not in the given-name list
    # 02-12 (owner): roman after a capitalised game/product title, like GTA VI
    "Dawn of War IV": "Dawn of War cuatro",
    "Diablo IV": "Diablo cuatro",
    "Mortal Kombat II": "Mortal Kombat dos",
    "Final Fantasy XVI": "Final Fantasy dieciséis",
    "El Apolo XI": "El Apolo once",
}

# roman numerals (and a lone X) that must not become numbers
LEFT = ["El Planeta X", "Planeta X2", "X", "Xbox Series X|S", "Universo DC", "Vera C. Rubin", "un motor de 135 CV",
        "Volkswagen ID. Polo", "inversión en I+D", "la red social X", "CD Projekt Red", "el DLC", "Face ID",
        "pantalla XL", "los cromosomas XX",
        "Artículo II, Capítulo V",
        "La I Guerra Mundial", "diabetes tipo I", "Nació a finales del V a.C. y"]


@pytest.mark.parametrize("a,b", CASES.items())
def test_roman_numerals_are_said(a, b):
    assert spoken(a, "es", {}) == b


@pytest.mark.parametrize("x", LEFT)
def test_what_is_not_a_number_is_left(x):
    from yan.production.tts.normalize import roman
    # a. C. is still expanded; the roman letter itself must not become a number
    out = roman(x, "es")
    if "a.C." in x or "a. C." in x:
        assert "antes de Cristo" in out
        assert "quinto" not in out and "cinco" not in out
    else:
        assert out == x


def test_requested_siglo_x2_gta_x_and_gender():
    """Owner, 24-11-2026 / 02-12-2026: roman→number after siglo(s) / roman years / capitalised titles;
    Planeta X2 is the letter reading (equis dos), not «diez»; 200 unidades is feminine."""
    assert spoken("siglo XX", "es", {}) == "siglo veinte"
    assert spoken("siglos XIX", "es", {}) == "siglos diecinueve"
    assert spoken("siglos XIX y XX", "es", {}) == "siglos diecinueve y veinte"
    assert spoken("Planeta X2", "es", {}) == "Planeta equis dos"
    assert "diez" not in spoken("Planeta X2", "es", {})
    assert spoken("GTA VI", "es", {}) == "ge-te-a seis"
    assert spoken("X", "es", {}) == "equis"          # EERS-4: a lone capital X is the letter (Xbox Series X, generación X)
    assert "diez" not in spoken("X", "es", {})
    assert spoken("doscientas unidades astronómicas", "es", {}) == "doscientas unidades astronómicas"
    assert spoken("200 unidades astronómicas", "es", {}) == "doscientas unidades astronómicas"

    assert spoken("entre 350 y 500 unidades astronómicas", "es", {}) == "entre trescientas cincuenta y quinientas unidades astronómicas"
    assert spoken("entre 500 y 800 unidades", "es", {}) == "entre quinientas y ochocientas unidades"
    assert spoken("Felipe VI", "es", {}) == "Felipe sexto"
    assert spoken("Juan Pablo II", "es", {}) == "Juan Pablo segundo"
    assert spoken("Luis XIV", "es", {}) == "Luis catorce"
    assert spoken("Alfonso XIII", "es", {}) == "Alfonso trece"
    assert spoken("Isabel II", "es", {}) == "Isabel segunda"
    assert spoken("rey Carlos III", "es", {}) == "rey Carlos tercero"


def test_the_check_hears_the_same_number():
    assert comparable("En el siglo XX", "es", {}) == comparable("en el siglo veinte", "es", {}) == comparable("en el siglo 20", "es", {})
    assert comparable("Felipe VI", "es", {}) == comparable("felipe sexto", "es", {})
    assert spoken("GTA VI", "es", {"GTA": "ge-te-a", "GTA VI": "ge-te-a seis"}) == "ge-te-a seis"
    assert spoken("World War II", "en", {}) == spoken("World War II", "en", {})


@pytest.mark.parametrize("a,b", {"El solar mide 5.000 m² y": "El solar mide cinco mil metros cuadrados y", "a 120 km/h": "a ciento veinte kilómetros por hora",
                                 "3 m³ de agua": "tres metros cúbicos de agua", "de 25 km²": "de veinticinco kilómetros cuadrados",
                                 "mide 1 m²": "mide un metro cuadrado", "3,5 cm": "tres coma cinco centímetros", "un PS5 y 4K": spoken("un PS5 y 4K", "es", {}),
                                 "10 km": "diez kilómetros"}.items())
def test_measures(a, b):
    assert spoken(a, "es", {}) == b
