"""Vender: el carrito acepta varios productos con cantidades y el servidor calcula el total."""
from decimal import Decimal
from pathlib import Path

import api
import tienda
from fakes import cuerpo, evento

RAIZ = Path(__file__).resolve().parents[2]


def vender(items, **extra):
    return api.handler(evento("POST", "/api/ventas", {"items": items, "metodo": "efectivo", **extra}), None)


def test_varios_productos_con_cantidades(aws):
    r = vender([{"id": "coca600", "cantidad": 3}, {"id": "papas45", "cantidad": 2}, {"id": "coca600", "cantidad": 1}],
               total=1)                                           # un total del navegador se ignora
    assert r["statusCode"] == 201, r["body"]
    v = cuerpo(r)
    cant = {i["id"]: i["cantidad"] for i in v["items"]}
    assert cant == {"coca600": 4, "papas45": 2}
    precios = {p["sk"]: p["precio"] for p in tienda.productos(aws["tabla"])}
    assert Decimal(str(v["total"])) == 4 * precios["coca600"] + 2 * precios["papas45"]


def test_limites_iguales_en_la_pagina_y_el_servidor():
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    assert f"var MAX_DISTINTOS = {tienda.MAX_LINEAS};" in src
    assert f"Math.min(c, {tienda.MAX_CANTIDAD})" in src
    # Agregar desde la rejilla, el buscador, la cantidad escrita y el «Deshacer» pasan por el mismo límite.
    assert src.count("if (!cabe(id, n)) return;") == 3


def test_cantidad_fuera_de_rango(aws):
    assert vender([{"id": "coca600", "cantidad": 1000}])["statusCode"] == 400
    assert vender([{"id": "coca600", "cantidad": 0}])["statusCode"] == 400
