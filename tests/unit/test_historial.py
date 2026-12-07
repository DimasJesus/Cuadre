"""Historial de ventas del día: solo ventas cobradas, la más reciente primero."""
import pytest

import api
import pey_client
import webhook
from fakes import FakePey, aviso_qr, cuerpo, evento, evento_webhook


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
    vender([{"id": "coca600", "cantidad": 1}], metodo="codi")            # QR sin pagar: no sale
    vs = cuerpo(historial())["ventas"]
    assert [v["numero"] for v in vs] == [3, 2, 1]
    codi, deshecha, efectivo = vs
    assert codi["metodo"] == "codi" and codi["total"] == 22 and not codi["anulada"]
    assert deshecha["anulada"] is True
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
