"""Respaldo del webhook: si el aviso de Pey tarda, la consulta de la venta le pregunta a Pey."""
import pytest

import api
import pey_client
import tienda
import webhook
from fakes import FakePey, aviso_qr, aviso_pn, cuerpo, evento, evento_webhook


@pytest.fixture
def pey(aws):
    fake = FakePey()
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=fake))
    return fake


def nueva_codi(items=None):
    r = api.handler(evento("POST", "/api/ventas", {"items": items or [{"id": "coca600", "cantidad": 1}],
                                                   "metodo": "codi"}), None)
    assert r["statusCode"] == 201, r["body"]
    return cuerpo(r)


def consultar(venta_id):
    return cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": venta_id}), None))


def consultas(fake):
    return [p for p in fake.peticiones if "/transaction/" in p["url"]]


def test_no_pregunta_a_pey_en_los_primeros_segundos(pey, aws):
    v = nueva_codi()
    pey.pagados["QR0001"] = [{"id": "TX9", "amount": 22.0}]
    assert consultar(v["id"])["estado"] == "pendiente"
    assert consultas(pey) == []


def test_aplica_el_pago_del_qr_si_el_aviso_no_llego(pey, aws):
    v = nueva_codi()
    pey.pagados["QR0001"] = [{"id": "TX9", "amount": 22.0}]
    aws["reloj"]["t"] += tienda.VERIFICAR_TRAS
    assert consultar(v["id"])["estado"] == "pagada"
    # El aviso llega después con el mismo transactionId: no se cuenta dos veces.
    r = webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0, tx="TX9")), None)
    assert cuerpo(r)["resultado"] == "duplicado"
    res = cuerpo(api.handler(evento("GET", "/api/resumen"), None))
    assert res["num_ventas"] == 1


def test_monto_distinto_por_consulta_queda_por_revisar(pey, aws):
    v = nueva_codi()
    pey.pagados["QR0001"] = [{"id": "TX9", "amount": 2.0}]
    aws["reloj"]["t"] += tienda.VERIFICAR_TRAS
    assert consultar(v["id"])["estado"] == "revisar_monto"


def test_cobro_al_celular_se_confirma_por_consulta(pey, aws):
    v = nueva_codi()
    r = api.handler(evento("POST", "/api/ventas/{id}/celular", {"telefono": "5512345678"},
                           params={"id": v["id"]}), None)
    assert r["statusCode"] == 200, r["body"]
    pey.pagados["PN0002"] = [{"id": "PN0002", "amount": 22.0}]
    aws["reloj"]["t"] += tienda.VERIFICAR_TRAS
    assert consultar(v["id"])["estado"] == "pagada"
    assert cuerpo(webhook.handler(evento_webhook(aviso_pn("PN0002", 22.0)), None))["resultado"] == "duplicado"


def test_no_consulta_seguido_ni_ventas_ya_pagadas(pey, aws):
    v = nueva_codi()
    aws["reloj"]["t"] += tienda.VERIFICAR_TRAS
    consultar(v["id"]); consultar(v["id"])           # la segunda llega antes de VERIFICAR_CADA
    assert len(consultas(pey)) == 1
    webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0, tx="TX1")), None)
    aws["reloj"]["t"] += tienda.VERIFICAR_CADA
    assert consultar(v["id"])["estado"] == "pagada"
    assert len(consultas(pey)) == 1


def test_si_pey_falla_la_consulta_sigue_respondiendo(aws):
    fake = FakePey()
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=fake))
    v = nueva_codi()
    fake.falla = 500
    aws["reloj"]["t"] += tienda.VERIFICAR_TRAS
    assert consultar(v["id"])["estado"] == "pendiente"


def test_efectivo_nunca_consulta(pey, aws):
    r = api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 1}],
                                                  "metodo": "efectivo"}), None)
    aws["reloj"]["t"] += tienda.VERIFICAR_TRAS
    consultar(cuerpo(r)["id"])
    assert consultas(pey) == []
