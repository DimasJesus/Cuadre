"""Corte de caja: fondo + ventas en efectivo − compras pagadas con efectivo = esperado."""
import pytest

import api
from fakes import cuerpo, evento


def vender(items, **extra):
    r = api.handler(evento("POST", "/api/ventas", {"items": items, "metodo": "efectivo", **extra}), None)
    assert r["statusCode"] == 201, r["body"]
    return cuerpo(r)


def comprar(pagado_con=None, cantidad=10):
    datos = {"proveedor": "Coca-Cola", "items": [{"id": "coca600", "cantidad": cantidad, "costo_unitario": 18}]}
    if pagado_con:
        datos["pagado_con"] = pagado_con
    return api.handler(evento("POST", "/api/compras", datos), None)


def corte(fondo, contado):
    return api.handler(evento("POST", "/api/cortes", {"fondo": fondo, "contado": contado}), None)


def test_cuadra_con_ventas_cambio_compras_y_venta_deshecha(aws):
    vender([{"id": "coca600", "cantidad": 2}], recibido=100)            # entran 44 (el cambio no se queda)
    v = vender([{"id": "papas45", "cantidad": 1}])                        # entran 19…
    api.handler(evento("POST", "/api/ventas/{id}/anular", params={"id": v["id"]}), None)   # …y se deshacen
    assert comprar("efectivo", cantidad=1)["statusCode"] == 201          # salen 18 de la caja
    assert comprar("otro", cantidad=5)["statusCode"] == 201              # transferencia: no cuenta
    d = cuerpo(api.handler(evento("GET", "/api/cortes"), None))
    assert d["ventas_efectivo"] == 44 and d["compras_efectivo"] == 18 and d["fondo_sugerido"] == 0
    r = cuerpo(corte(500, "526"))
    assert r["esperado"] == 526 and r["diferencia"] == 0 and r["resultado"] == "cuadra"


def test_faltan_y_sobran_y_queda_historial(aws):
    vender([{"id": "coca600", "cantidad": 1}])
    assert cuerpo(corte(300, 300))["resultado"] == "faltan"
    f = cuerpo(corte(300, 277))
    assert f["diferencia"] == -45 and f["resultado"] == "faltan"
    aws["reloj"]["t"] += 60
    s = cuerpo(corte(300, 330.5))
    assert s["diferencia"] == 8.5 and s["resultado"] == "sobran"
    d = cuerpo(api.handler(evento("GET", "/api/cortes"), None))
    assert [c["resultado"] for c in d["cortes"]] == ["faltan", "faltan", "sobran"]
    assert d["fondo_sugerido"] == 300                                   # el siguiente corte propone el mismo fondo


@pytest.mark.parametrize("fondo, contado", [(None, 10), (10, None), (-1, 10), (10, "abc"), (True, 10), (10, 1000001)])
def test_corte_invalido(aws, fondo, contado):
    r = corte(fondo, contado)
    assert r["statusCode"] == 400
    assert cuerpo(api.handler(evento("GET", "/api/cortes"), None))["cortes"] == []


def test_compra_sin_forma_de_pago_cuenta_como_efectivo_y_forma_invalida(aws):
    comprar(None, cantidad=1)
    assert cuerpo(api.handler(evento("GET", "/api/cortes"), None))["compras_efectivo"] == 18
    r = comprar("tarjeta")
    assert r["statusCode"] == 400 and "efectivo" in cuerpo(r)["error"]


def test_cortes_de_otro_dia(aws):
    r = api.handler(evento("GET", "/api/cortes", query={"fecha": "2026-12-05"}), None)
    assert cuerpo(r)["cortes"] == [] and cuerpo(r)["fecha"] == "2026-12-05"
    assert api.handler(evento("GET", "/api/cortes", query={"fecha": "ayer"}), None)["statusCode"] == 400


def exportar(dias, fecha=None):
    q = {"dias": dias, **({"fecha": fecha} if fecha else {})}
    return api.handler(evento("GET", "/api/cortes", query=q), None)


def test_exportar_el_dia_y_la_semana(aws):
    t = aws["tabla"]
    vender([{"id": "coca600", "cantidad": 1}])                            # 2026-12-06: 22 en efectivo
    cuerpo(corte(100, 122))
    t.update_item(Key={"pk": "DIA", "sk": "2026-12-03"}, UpdateExpression="ADD ventas_codi :v, ventas_efectivo :e",
                  ExpressionAttributeValues={":v": 50, ":e": 10})
    t.update_item(Key={"pk": "DIA", "sk": "2026-11-29"}, UpdateExpression="ADD ventas_efectivo :e",
                  ExpressionAttributeValues={":e": 999})                  # 8 días antes: fuera de la semana
    d = cuerpo(exportar("1"))
    assert [x["fecha"] for x in d["dias"]] == ["2026-12-06"]
    assert d["dias"][0]["ventas_efectivo"] == 22 and d["dias"][0]["cortes"][0]["resultado"] == "cuadra"
    s = cuerpo(exportar("7"))
    assert s["desde"] == "2026-11-30" and s["hasta"] == "2026-12-06"
    assert [x["fecha"] for x in s["dias"]] == [f"2026-11-30"] + [f"2026-12-0{k}" for k in range(1, 7)]
    tres = next(x for x in s["dias"] if x["fecha"] == "2026-12-03")
    assert tres["ventas_codi"] == 50 and tres["ventas_efectivo"] == 10 and tres["cortes"] == []
    assert sum(x["ventas_efectivo"] for x in s["dias"]) == 32


@pytest.mark.parametrize("dias, fecha", [("3", None), ("0", None), ("semana", None), ("7", "ayer")])
def test_exportar_invalido(aws, dias, fecha):
    assert exportar(dias, fecha)["statusCode"] == 400


def test_exportar_no_cambia_nada(aws):
    antes = aws["tabla"].scan()["Items"]
    exportar("7")
    assert aws["tabla"].scan()["Items"] == antes


def test_codi_se_muestra_aparte_y_no_entra_en_la_caja(aws):
    t = aws["tabla"]
    t.update_item(Key={"pk": "DIA", "sk": "2026-12-06"}, UpdateExpression="ADD ventas_codi :v",
                  ExpressionAttributeValues={":v": 150})
    vender([{"id": "coca600", "cantidad": 1}])
    d = cuerpo(api.handler(evento("GET", "/api/cortes"), None))
    assert d["ventas_codi"] == 150 and d["ventas_efectivo"] == 22
    assert cuerpo(corte(0, 22))["resultado"] == "cuadra"
