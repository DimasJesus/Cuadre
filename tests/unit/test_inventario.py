"""Inventario: alta y edición de productos desde la app."""
from decimal import Decimal

import pytest

import api
import tienda
from fakes import cuerpo, evento

NUEVO = {"nombre": "Sabritas Adobadas 45 g", "precio": 20, "costo": "15.50", "existencia": 12,
         "categoria": "Botanas", "codigo": "7501011143098", "proveedor": "Sabritas", "unidades_por_caja": 10}


def alta(datos):
    return api.handler(evento("POST", "/api/productos", datos), None)


def editar(pid, datos):
    return api.handler(evento("POST", "/api/productos/{id}", datos, params={"id": pid}), None)


def test_alta_de_producto_con_codigo_y_se_vende(aws):
    r = alta(NUEVO)
    assert r["statusCode"] == 201, r["body"]
    p = cuerpo(r)
    assert p["id"].startswith("sabritas-adobadas-45-g-") and p["precio"] == 20 and p["costo"] == 15.5
    assert p["codigo"] == "7501011143098" and p["categoria"] == "Botanas" and p["existencia"] == 12
    v = api.handler(evento("POST", "/api/ventas", {"items": [{"id": p["id"], "cantidad": 2}], "metodo": "efectivo"}), None)
    assert v["statusCode"] == 201 and cuerpo(v)["total"] == 40
    assert tienda.producto_por_codigo(aws["tabla"], "7501011143098")["existencia"] == 10
    ids = [x["id"] for x in cuerpo(api.handler(evento("GET", "/api/productos"), None))["productos"]]
    assert p["id"] in ids


def test_alta_minima_usa_valores_por_defecto(aws):
    p = cuerpo(alta({"nombre": "Jugo de mango 1 L", "precio": 28, "costo": 21}))
    assert p["existencia"] == 0 and p["proveedor"] == "Sin proveedor" and p["categoria"] == "Bebidas"
    assert p["unidades_por_caja"] == 1 and p["codigo"] is None


@pytest.mark.parametrize("cambio, mensaje", [
    ({"nombre": ""}, "nombre"),
    ({"nombre": "x" * 61}, "60"),
    ({"precio": 0}, "mayor a $0"),
    ({"precio": -5}, "precio"),
    ({"precio": "abc"}, "precio"),
    ({"costo": -1}, "negativo"),
    ({"existencia": -1}, "Existencias"),
    ({"existencia": 2.5}, "Existencias"),
    ({"categoria": ""}, "categoría"),
    ({"categoria": "x" * 31}, "categoría"),
    ({"categoria": 5}, "categoría"),
    ({"codigo": "7500000000001"}, "Coca-Cola 600 ml"),   # ya es de otro producto
    ({"codigo": "<x>"}, "inválido"),
    ({"nombre": "coca-cola 600 ML"}, "Ya existe"),
])
def test_alta_invalida_no_guarda_nada(aws, cambio, mensaje):
    antes = len(tienda.productos(aws["tabla"]))
    r = alta({**NUEVO, **cambio})
    assert r["statusCode"] == 400 and mensaje in cuerpo(r)["error"]
    assert len(tienda.productos(aws["tabla"])) == antes


def test_precio_menor_al_costo_se_permite(aws):
    assert alta({**NUEVO, "precio": 15, "costo": 16})["statusCode"] == 201   # la app solo avisa


def test_editar_precio_existencias_y_quitar_codigo(aws):
    r = editar("coca600", {"precio": 23, "existencia": 35, "codigo": ""})
    assert r["statusCode"] == 200, r["body"]
    p = cuerpo(r)
    assert p["precio"] == 23 and p["existencia"] == 35 and p["codigo"] is None and p["nombre"] == "Coca-Cola 600 ml"
    item = aws["tabla"].get_item(Key={"pk": "PROD", "sk": "coca600"})["Item"]
    assert item["costo"] == Decimal("19.25") and item["proveedor"] == "Coca-Cola"


def test_editar_validaciones(aws):
    assert editar("coca600", {})["statusCode"] == 400
    assert editar("coca600", {"precio": 0})["statusCode"] == 400
    assert editar("papas45", {"codigo": "7500000000001"})["statusCode"] == 400
    assert editar("papas45", {"nombre": "Coca-Cola 600 ml"})["statusCode"] == 400
    assert editar("coca600", {"nombre": "Coca-Cola 600 ml"})["statusCode"] == 200   # su propio nombre
    assert editar("noexiste", {"precio": 10})["statusCode"] == 400
    assert editar("../x", {"precio": 10})["statusCode"] == 404


def test_el_negocio_crea_sus_propias_categorias(aws):
    p = cuerpo(alta({"nombre": "Tornillo 1/4 x 2", "precio": 3, "costo": 1.2, "categoria": "  Tornillería "}))
    assert p["categoria"] == "Tornillería"
    q = cuerpo(alta({"nombre": "Tuerca 1/4", "precio": 2, "costo": 0.8, "categoria": "tornillería"}))
    assert q["categoria"] == "Tornillería"                       # no se duplica con otras mayúsculas
    r = cuerpo(alta({"nombre": "Refresco de prueba", "precio": 2, "costo": 1, "categoria": "bebidas"}))
    assert r["categoria"] == "Bebidas"
    cats = {x["categoria"] for x in cuerpo(api.handler(evento("GET", "/api/productos"), None))["productos"]}
    assert "Tornillería" in cats
    assert cuerpo(editar(p["id"], {"categoria": "Ferretería"}))["categoria"] == "Ferretería"


def test_servicio_sin_existencias_no_se_surte(aws):
    sv = cuerpo(alta({"nombre": "Corte de cabello", "precio": 120, "costo": 0, "categoria": "Servicios",
                      "servicio": True, "existencia": 5}))
    assert sv["servicio"] is True and sv["existencia"] == 0
    for metodo in ("efectivo",):
        r = api.handler(evento("POST", "/api/ventas", {"items": [{"id": sv["id"], "cantidad": 3}], "metodo": metodo}), None)
        assert r["statusCode"] == 201 and cuerpo(r)["ganancia"] == 360
    item = aws["tabla"].get_item(Key={"pk": "PROD", "sk": sv["id"]})["Item"]
    assert int(item["existencia"]) == 0                       # no se mueve
    plan = cuerpo(api.handler(evento("GET", "/api/surtir"), None))
    assert sv["id"] not in [p["id"] for p in plan["productos"]]
    r = api.handler(evento("POST", "/api/compras", {"proveedor": "x", "items": [{"id": sv["id"], "cantidad": 1}]}), None)
    assert r["statusCode"] == 400 and "servicios" in cuerpo(r)["error"]
    v = cuerpo(api.handler(evento("POST", "/api/ventas", {"items": [{"id": sv["id"], "cantidad": 1}], "metodo": "efectivo"}), None))
    assert api.handler(evento("POST", "/api/ventas/{id}/anular", params={"id": v["id"]}), None)["statusCode"] == 200
    res = cuerpo(api.handler(evento("GET", "/api/resumen"), None))
    assert res["ganancia_bruta"] == 360 and res["top"][0]["nombre"] == "Corte de cabello"


def test_convertir_en_servicio_y_valor_invalido(aws):
    assert cuerpo(editar("papas45", {"servicio": True}))["existencia"] == 0
    assert editar("coca600", {"servicio": "si"})["statusCode"] == 400
