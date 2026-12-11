"""La CLABE del pagador llega en el aviso de Pey: nunca se guarda, se loguea ni se muestra.

Así no hay nada que enmascarar; si algún día se muestra una cuenta, solo van los últimos 4 dígitos.
"""
import re
from pathlib import Path

import pytest

import api
import pey_client
import webhook
from fakes import FakePey, aviso_pn, aviso_qr, cuerpo, evento, evento_webhook

CLABE = "012180015544332211"          # inventada, con formato de CLABE (18 dígitos)
RAIZ = Path(__file__).resolve().parents[2]


@pytest.fixture
def pey(aws):
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=FakePey()))


def _con_clabe(aviso):
    aviso["metadata"]["clabe"] = CLABE
    aviso["metadata"]["cuentaOrdenante"] = CLABE
    return aviso


def test_la_clabe_del_pagador_no_se_guarda_ni_se_loguea_ni_se_devuelve(pey, aws, capsys):
    v1 = cuerpo(api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 1}], "metodo": "codi"}), None))
    assert cuerpo(webhook.handler(evento_webhook(_con_clabe(aviso_qr("QR0001", 22.0))), None))["resultado"] == "aplicado"
    v2 = cuerpo(api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 1}], "metodo": "codi"}), None))
    r = webhook.handler(evento_webhook(_con_clabe(aviso_pn("PN1", 22.0, venta=v2["id"]))), None)
    assert cuerpo(r)["resultado"] == "aplicado"

    visto = [str(aws["tabla"].scan()["Items"]), capsys.readouterr().out]
    for metodo, recurso, kw in [("GET", "/api/ventas", {}), ("GET", "/api/cortes", {}),
                                ("GET", "/api/cortes", {"query": {"dias": "7"}}), ("GET", "/api/resumen", {}),
                                ("GET", "/api/ventas/{id}", {"params": {"id": v1["id"]}}),
                                ("GET", "/api/ventas/{id}", {"params": {"id": v2["id"]}})]:
        visto.append(api.handler(evento(metodo, recurso, **kw), None)["body"])
    for texto in visto:
        assert CLABE not in texto and CLABE[-4:] + '"' not in texto.replace(" ", "")


def test_la_pagina_no_muestra_numeros_de_cuenta():
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    assert not re.search(r"(?<![\d.])\d{16,18}(?![\d.])", src)       # ni CLABE ni tarjeta escritas
    # La palabra solo sale para decir que NO se guarda (aviso de privacidad y preguntas frecuentes).
    for m in re.finditer(r"clabe", src, re.I):
        frase = src[max(0, m.start() - 80):m.start()]
        assert "Tampoco guarda" in frase or "no guarda" in frase, frase
