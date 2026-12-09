"""Historial de ventas del día: la más reciente primero, cada una con su estado."""
import pytest

import api
import pey_client
import webhook
from fakes import FakePey, aviso_pn, aviso_qr, cuerpo, evento, evento_webhook


@pytest.fixture
def pey(aws):
    fake = FakePey()
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=fake))
    return fake


def vender(items, metodo="efectivo", **extra):
    r = api.handler(evento("POST", "/api/ventas", {"items": items, "metodo": metodo, **extra}), None)
    assert r["statusCode"] == 201, r["body"]
    return cuerpo(r)


def historial(fecha=None):
    q = {"fecha": fecha} if fecha else None
    return api.handler(evento("GET", "/api/ventas", query=q), None)


def test_historial_trae_efectivo_codi_cobrado_y_deshecha(pey, aws):
    a = vender([{"id": "coca600", "cantidad": 2}], recibido=100)
    aws["reloj"]["t"] += 60
    b = vender([{"id": "papas45", "cantidad": 1}])
    api.handler(evento("POST", "/api/ventas/{id}/anular", params={"id": b["id"]}), None)
    aws["reloj"]["t"] += 60
    vender([{"id": "coca600", "cantidad": 1}], metodo="codi")            # cobrada por CoDi
    webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None)
    vender([{"id": "coca600", "cantidad": 1}], metodo="codi")            # QR sin pagar: sale pendiente
    vs = cuerpo(historial())["ventas"]
    assert [v["numero"] for v in vs] == [4, 3, 2, 1]
    pendiente, codi, deshecha, efectivo = vs
    assert pendiente["estado"] == "pendiente" and pendiente["metodo"] == "codi"
    assert codi["metodo"] == "codi" and codi["total"] == 22 and not codi["anulada"]
    assert codi["estado"] == "pagada" and "canal" not in codi
    assert deshecha["anulada"] is True and deshecha["estado"] == "anulada"
    assert efectivo["estado"] == "pagada"
    assert efectivo["venta"] == a["id"] and efectivo["recibido"] == 100 and efectivo["cambio"] == 56
    assert efectivo["items"] == [{"nombre": efectivo["items"][0]["nombre"], "cantidad": 2}]
    assert efectivo["ganancia"] == a["ganancia"]
    assert "pk" not in efectivo and "costo" not in str(efectivo["items"])


def test_historial_vacio_otro_dia_y_fecha_invalida(aws):
    vender([{"id": "coca600", "cantidad": 1}])
    assert cuerpo(historial("2026-01-01"))["ventas"] == []
    assert historial("ayer")["statusCode"] == 400


def test_historial_pide_clave(aws):
    ev = evento("GET", "/api/ventas")
    ev["headers"] = {}
    assert api.handler(ev, None)["statusCode"] == 401


def test_codi_pendiente_cancelada_vencida_y_por_revisar(pey, aws):
    a = vender([{"id": "coca600", "cantidad": 1}], metodo="codi")
    b = vender([{"id": "coca600", "cantidad": 1}], metodo="codi")
    c = vender([{"id": "coca600", "cantidad": 1}], metodo="codi")
    api.handler(evento("POST", "/api/ventas/{id}/cancelar", params={"id": a["id"]}), None)
    webhook.handler(evento_webhook(aviso_qr("QR0002", 99.0, tx="TX9")), None)   # monto distinto
    estados = {v["venta"]: v["estado"] for v in cuerpo(historial())["ventas"]}
    assert estados == {a["id"]: "cancelada", b["id"]: "revisar_monto", c["id"]: "pendiente"}
    aws["reloj"]["t"] += 600 + 31
    assert cuerpo(historial())["ventas"][0]["estado"] == "vencida"


def test_pagada_con_el_celular_se_marca(pey, aws):
    v = vender([{"id": "coca600", "cantidad": 1}], metodo="codi")
    r = api.handler(evento("POST", "/api/ventas/{id}/celular", {"telefono": "5512345678"},
                           params={"id": v["id"]}), None)
    assert r["statusCode"] == 200, r["body"]
    assert cuerpo(historial())["ventas"][0]["canal"] == "celular"         # esperando en el celular
    assert webhook.handler(evento_webhook(aviso_pn("PN0002", 22.0)), None)["statusCode"] == 200
    fila = cuerpo(historial())["ventas"][0]
    assert fila["estado"] == "pagada" and fila["canal"] == "celular" and fila["numero"] == v["numero"]


def test_el_renglon_se_escribe_en_la_misma_transaccion_que_la_venta(pey, aws, monkeypatch):
    t = aws["tabla"]
    cliente = t.meta.client
    llamadas = []
    original = cliente.transact_write_items
    monkeypatch.setattr(cliente, "transact_write_items",
                        lambda **kw: (llamadas.append(kw["TransactItems"]), original(**kw))[1])
    vender([{"id": "coca600", "cantidad": 1}], metodo="codi")
    puts = [a["Put"]["Item"]["pk"] for a in llamadas[0] if "Put" in a]
    assert len(llamadas) == 1 and puts[0].startswith("VENTA#") and puts[1] == "VD#2026-12-06"
