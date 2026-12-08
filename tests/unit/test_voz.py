"""Venta por voz: del texto dictado a líneas de la cuenta, sin adivinar ni cobrar."""
import json
from pathlib import Path

import api
import voz
from fakes import cuerpo, evento

CAT = [{"id": p["id"], "nombre": p["nombre"]}
       for p in json.loads((Path(__file__).resolve().parents[2] / "scripts" / "catalogo_ejemplo.json")
                           .read_text(encoding="utf-8"))["productos"]]


def lineas(texto):
    return {l["id"]: l["cantidad"] for l in voz.interpretar(texto, CAT)["lineas"]}


def test_frases_de_mostrador():
    assert lineas("dos cocas de seiscientos y unas papas") == {"coca600": 2, "papas45": 1}
    assert lineas("una coca de dos litros, tres gansitos") == {"coca2l": 1, "gansito": 3}
    assert lineas("dame un agua de litro y un jabón") == {"agua1l": 1, "jabon": 1}
    assert lineas("2 frituras de maíz y una bolsa de hielo") == {"frituras": 2, "hielo5kg": 1}
    assert lineas("Coca-Cola 600 ml, coca de 600") == {"coca600": 2}


def test_si_dos_productos_encajan_igual_pregunta():
    r = voz.interpretar("dos cocas", CAT)
    assert r["lineas"] == [] and r["dudas"][0]["cantidad"] == 2
    assert set(r["dudas"][0]["opciones"]) == {"coca600", "coca2l"}


def test_lo_que_no_esta_en_el_catalogo_no_se_inventa():
    r = voz.interpretar("cuatro chicles y una coca de seiscientos", CAT)
    assert r["no_entendido"] == ["chicles"] and r["lineas"] == [{"id": "coca600", "cantidad": 1}]


def test_una_docena_de_huevos_no_son_doce_kilos():
    r = voz.interpretar("una docena de huevos", CAT)
    assert r["lineas"] == [] and r["no_entendido"]


def test_api_interpreta_y_no_crea_ventas(aws):
    r = api.handler(evento("POST", "/api/voz", {"texto": "tres papas"}), None)
    assert r["statusCode"] == 200 and cuerpo(r)["lineas"] == [{"id": "papas45", "cantidad": 3}]
    res = cuerpo(api.handler(evento("GET", "/api/resumen"), None))
    assert res["num_ventas"] == 0
    assert api.handler(evento("POST", "/api/voz", {"texto": ""}), None)["statusCode"] == 400
    assert api.handler(evento("POST", "/api/voz", {"texto": "x"}, clave="mala"), None)["statusCode"] == 401
