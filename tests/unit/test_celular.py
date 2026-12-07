"""Cobro al celular (/codi/pn) sobre una venta CoDi pendiente: mismas garantías que el QR,
y el teléfono nunca se guarda ni se loguea."""
import json
from decimal import Decimal

import pytest

import api
import pey_client
import tienda
import webhook
from fakes import FakePey, aviso_pn, aviso_qr, cuerpo, evento, evento_webhook

TEL = "5512345678"


@pytest.fixture
def pey(aws):
    fake = FakePey()
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=fake))
    return fake


def existencia(t, pid):
    return int(t.get_item(Key={"pk": "PROD", "sk": pid})["Item"]["existencia"])


def vender_codi(items=None):
    r = api.handler(evento("POST", "/api/ventas", {"items": items or [{"id": "coca600", "cantidad": 1}],
                                                   "metodo": "codi"}), None)
    assert r["statusCode"] == 201, r["body"]
    return cuerpo(r)


def al_celular(venta_id, telefono=TEL):
    return api.handler(evento("POST", "/api/ventas/{id}/celular", {"telefono": telefono},
                              params={"id": venta_id}), None)


def todo_lo_guardado(t) -> str:
    return json.dumps(t.scan()["Items"], default=str)


def test_envia_el_cobro_al_celular_con_monto_vigencia_y_metadata(pey, aws, capsys):
    v = vender_codi()
    r = al_celular(v["id"], "+52 55 1234 5678")
    assert r["statusCode"] == 200, r["body"]
    p = pey.peticiones[-1]
    assert p["url"] == "https://api.pey.mx/codi/pn"
    d = p["datos"]
    assert d["phoneNumber"] == TEL and d["amount"] == 22.0
    assert d["expiration"] == 360 and d["concept"] == v["concepto"]
    assert d["metadata"] == {"venta": v["id"], "origen": "cuadre"}
    vista = cuerpo(r)
    assert vista["estado"] == "pendiente" and vista["envios_pn"] == 1
    assert vista["pn_vence"] == tienda.ahora() + 360
    t = aws["tabla"]
    assert tienda.venta_por_pn(t, "PN0002") == v["id"]
    # El teléfono no queda en la tabla, ni en la respuesta, ni en los logs.
    assert TEL not in todo_lo_guardado(t) and TEL not in r["body"]
    assert TEL not in capsys.readouterr().out


def test_pago_al_celular_se_aplica_una_sola_vez(pey, aws):
    t = aws["tabla"]
    v = vender_codi()
    al_celular(v["id"])
    ev = evento_webhook(aviso_pn("PN0002", 22.0))           # sin metadata: lo encuentra por REF
    assert json.loads(webhook.handler(ev, None)["body"])["resultado"] == "aplicado"
    assert json.loads(webhook.handler(ev, None)["body"])["resultado"] == "duplicado"
    venta = tienda.obtener_venta(t, v["id"])
    assert venta["estado"] == "pagada" and existencia(t, "coca600") == 19
    assert t.get_item(Key={"pk": "DIA", "sk": "2026-12-06"})["Item"]["ahorro_comisiones"] == Decimal("1.02")
    assert "5512345678" not in todo_lo_guardado(t)           # tampoco el del aviso de pey


def test_tambien_se_encuentra_por_metadata(pey, aws):
    v = vender_codi()
    al_celular(v["id"])
    r = webhook.handler(evento_webhook(aviso_pn("OTRO-TX", 22.0, venta=v["id"])), None)
    assert json.loads(r["body"])["resultado"] == "aplicado"


@pytest.mark.parametrize("monto", [21.99, 0, None, "abc"])
def test_monto_distinto_o_no_confiable_queda_por_revisar(pey, aws, monto):
    t = aws["tabla"]
    v = vender_codi()
    al_celular(v["id"])
    r = webhook.handler(evento_webhook(aviso_pn("PN0002", monto)), None)
    assert json.loads(r["body"])["resultado"] == "revisar_monto"
    assert tienda.obtener_venta(t, v["id"])["estado"] == "revisar_monto"
    assert existencia(t, "coca600") == 20


def test_si_pagan_por_qr_y_por_celular_el_segundo_es_pago_extra(pey, aws):
    t = aws["tabla"]
    v = vender_codi()
    al_celular(v["id"])
    webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0, tx="TX-QR")), None)
    r = webhook.handler(evento_webhook(aviso_pn("PN0002", 22.0)), None)
    assert json.loads(r["body"])["resultado"] == "pago_extra"
    assert existencia(t, "coca600") == 19
    assert int(t.get_item(Key={"pk": "DIA", "sk": "2026-12-06"})["Item"]["alertas"]) == 1


@pytest.mark.parametrize("telefono", ["123", "55123456789", "", None, True, "abcdefghij", 5.5])
def test_telefono_invalido_no_llama_a_pey(pey, aws, telefono):
    v = vender_codi()
    llamadas = len(pey.peticiones)
    r = al_celular(v["id"], telefono)
    assert r["statusCode"] == 400 and "10 dígitos" in cuerpo(r)["error"]
    assert len(pey.peticiones) == llamadas


def test_solo_ventas_codi_pendientes(pey, aws):
    r = api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 1}],
                                                   "metodo": "efectivo"}), None)
    assert al_celular(cuerpo(r)["id"])["statusCode"] == 400
    v = vender_codi()
    api.handler(evento("POST", "/api/ventas/{id}/cancelar", params={"id": v["id"]}), None)
    r = al_celular(v["id"])
    assert r["statusCode"] == 400 and "ya no está esperando" in cuerpo(r)["error"]
    assert al_celular("f" * 32)["statusCode"] == 404


def test_venta_vencida_no_se_cobra_al_celular(pey, aws):
    v = vender_codi()
    aws["reloj"]["t"] += 600 + 31
    assert al_celular(v["id"])["statusCode"] == 400


def test_maximo_tres_envios_por_venta(pey, aws):
    v = vender_codi()
    for _ in range(3):
        assert al_celular(v["id"])["statusCode"] == 200
    r = al_celular(v["id"])
    assert r["statusCode"] == 400 and "3 solicitudes" in cuerpo(r)["error"]


def test_si_pey_falla_la_venta_sigue_esperando_por_qr(aws, capsys):
    fake = FakePey()
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=fake))
    v = vender_codi()
    fake.falla = 500
    r = al_celular(v["id"])
    assert r["statusCode"] == 502 and "muestra el QR" in cuerpo(r)["error"]
    t = aws["tabla"]
    venta = tienda.obtener_venta(t, v["id"])
    assert venta["estado"] == "pendiente" and venta.get("qr_id") == "QR0001" and "envios_pn" not in venta
    assert TEL not in capsys.readouterr().out


def test_el_celular_extiende_la_vigencia_de_la_venta(pey, aws):
    t = aws["tabla"]
    v = vender_codi()                        # vence en 600 + 30 s
    aws["reloj"]["t"] += 500
    al_celular(v["id"])                      # la solicitud vive 360 s más
    aws["reloj"]["t"] += 200                 # 700 s: el QR ya venció, el celular no
    r = cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": v["id"]}), None))
    assert r["estado"] == "pendiente"
    aws["reloj"]["t"] += 200                 # 900 s: ya venció todo
    r = cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": v["id"]}), None))
    assert r["estado"] == "vencida"
    webhook.handler(evento_webhook(aviso_pn("PN0002", 22.0)), None)   # el banco avisó tarde
    assert tienda.obtener_venta(t, v["id"])["estado"] == "pagada"


def test_si_ya_la_pagaron_mientras_se_enviaba_no_truena(pey, aws, monkeypatch):
    t = aws["tabla"]
    v = vender_codi()
    real = tienda.guardar_pn

    def pagada_antes(tt, vid, tx, vence):
        webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0, tx="TX-QR")), None)
        return real(tt, vid, tx, vence)
    monkeypatch.setattr(tienda, "guardar_pn", pagada_antes)
    r = al_celular(v["id"])
    assert r["statusCode"] == 200 and cuerpo(r)["estado"] == "pagada"
    assert tienda.venta_por_pn(t, "PN0002") == v["id"]       # si pagan también, será pago extra


def test_el_producto_de_prueba_no_se_cobra_en_efectivo(aws):
    for items in ([{"id": "prueba", "cantidad": 1}], [{"id": "prueba", "cantidad": 1}, {"id": "coca600", "cantidad": 1}]):
        r = api.handler(evento("POST", "/api/ventas", {"items": items, "metodo": "efectivo"}), None)
        assert r["statusCode"] == 400 and "solo se cobra con CoDi" in cuerpo(r)["error"]
    assert existencia(aws["tabla"], "prueba") == 1000


def test_el_producto_de_prueba_si_se_cobra_con_codi(pey, aws):
    v = vender_codi([{"id": "prueba", "cantidad": 1}])
    assert v["total"] == 0.01 and v["items"][0]["prueba"] is True
    assert al_celular(v["id"])["statusCode"] == 200
