"""Resumen: un día con solo ventas de prueba no dice «Sin ventas este día»."""
from pathlib import Path

import api
import pey_client
import webhook
from fakes import FakePey, aviso_qr, cuerpo, evento, evento_webhook

RAIZ = Path(__file__).resolve().parents[2]


def resumen():
    return cuerpo(api.handler(evento("GET", "/api/resumen"), None))


def pagar_codi(items, qr):
    v = cuerpo(api.handler(evento("POST", "/api/ventas", {"items": items, "metodo": "codi"}), None))
    assert cuerpo(webhook.handler(evento_webhook(aviso_qr(qr, float(v["total"]))), None))["resultado"] == "aplicado"


def test_sin_ventas(aws):
    r = resumen()
    assert r["top"] == [] and r["solo_prueba"] is False


def test_solo_ventas_de_prueba(aws):
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=FakePey()))
    pagar_codi([{"id": "prueba", "cantidad": 1}], "QR0001")
    r = resumen()
    assert r["top"] == [] and r["solo_prueba"] is True


def test_prueba_y_ventas_reales(aws):
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=FakePey()))
    pagar_codi([{"id": "prueba", "cantidad": 1}], "QR0001")
    assert api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 2}], "metodo": "efectivo"}), None)["statusCode"] == 201
    r = resumen()
    assert [x["nombre"] for x in r["top"]] == ["Coca-Cola 600 ml"] and r["solo_prueba"] is False


def test_la_pagina_lo_dice():
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    assert 'r.solo_prueba ? "Solo hubo ventas de prueba." : "Sin ventas este día."' in src
