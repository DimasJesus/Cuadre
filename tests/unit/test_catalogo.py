"""Catálogo en línea: enlace público de solo lectura con productos y precios."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import api
import catalogo
import tienda
from fakes import cuerpo, evento

RAIZ = Path(__file__).resolve().parents[2]


def prender(**extra):
    r = api.handler(evento("POST", "/api/catalogo", {"activo": True, **extra}), None)
    assert r["statusCode"] == 200, r["body"]
    return cuerpo(r)


def ver(token, metodo="GET"):
    return catalogo.handler({"httpMethod": metodo, "resource": "/catalogo/{token}", "path": f"/catalogo/{token}",
                             "headers": {}, "pathParameters": {"token": token}, "body": None}, None)


def datos(resp):
    m = re.search(r'<script type="application/json" id="datos">(.*?)</script>', resp["body"], re.S)
    return json.loads(m.group(1))


def test_apagado_por_omision_y_pide_clave(aws):
    assert cuerpo(api.handler(evento("GET", "/api/catalogo"), None)) == {"activo": False, "token": None}
    assert api.handler(evento("POST", "/api/catalogo", {"activo": True}, clave=None), None)["statusCode"] == 401
    assert api.handler(evento("GET", "/api/catalogo", clave="otra"), None)["statusCode"] == 401


def test_solo_productos_y_precios(aws):
    t = aws["tabla"]
    t.update_item(Key={"pk": "PROD", "sk": "papas45"}, UpdateExpression="SET existencia = :c",
                  ExpressionAttributeValues={":c": 0})
    r = ver(prender()["token"])
    assert r["statusCode"] == 200 and r["headers"]["Cache-Control"] == "no-store"
    assert "default-src 'none'" in r["headers"]["Content-Security-Policy"]
    d = datos(r)
    assert d["comercio"] == "Abarrotes La Esquina"
    assert [p["id"] for p in d["productos"]] == ["coca600", "papas45"]             # sin el producto de prueba
    for p in d["productos"]:
        assert set(p) == {"id", "nombre", "precio", "categoria", "disponible"}
    assert {p["id"]: p["disponible"] for p in d["productos"]} == {"coca600": True, "papas45": False}
    for nunca in ("19.25", "15.2", "existencia", "costo", "proveedor", "Sabritas", "7500000000001", "TITULAR"):
        assert nunca not in r["body"]


def test_token_equivocado_cambiado_o_apagado_no_sirve(aws):
    viejo = prender()["token"]
    assert ver(viejo)["statusCode"] == 200
    assert ver(viejo[:-1] + ("A" if viejo[-1] != "A" else "B"))["statusCode"] == 404
    assert ver("corto")["statusCode"] == 404 and ver("../api/ventas")["statusCode"] == 404
    nuevo = prender(nuevo=True)["token"]
    assert nuevo != viejo and ver(viejo)["statusCode"] == 404 and ver(nuevo)["statusCode"] == 200
    assert prender()["token"] == nuevo                                            # prender otra vez no lo cambia
    assert cuerpo(api.handler(evento("POST", "/api/catalogo", {"activo": False}), None)) == {"activo": False, "token": None}
    assert ver(nuevo)["statusCode"] == 404
    assert prender()["token"] == nuevo                                            # al volver a prender sirve el mismo


def test_enlace_apagado_o_falso_lo_dice_claro(aws):
    token = prender()["token"]
    api.handler(evento("POST", "/api/catalogo", {"activo": False}), None)
    for r in (ver(token), ver("tokenfalso1234567890abc"), ver(token, "POST")):
        assert "Este enlace de pedidos no está disponible.</h1><p>Pídele a la tienda el enlace nuevo.</p>" in r["body"]
        assert "catálogo" not in r["body"].lower()


def test_no_cambia_nada(aws):
    token = prender()["token"]
    antes = aws["tabla"].scan()["Items"]
    for metodo in ("GET", "POST", "PUT", "DELETE"):
        r = ver(token, metodo)
        assert r["statusCode"] == (200 if metodo == "GET" else 405)
    assert aws["tabla"].scan()["Items"] == antes


@pytest.mark.parametrize("datos_", [{"activo": "si"}, {}, {"activo": True, "nuevo": "si"}])
def test_solicitud_invalida(aws, datos_):
    assert api.handler(evento("POST", "/api/catalogo", datos_), None)["statusCode"] == 400


def test_nombres_no_pueden_romper_la_pagina(aws, monkeypatch):
    monkeypatch.setenv("COMERCIO_NOMBRE", "Tienda </script><b>{{DATOS}}</b>")
    tienda.guardar_producto(aws["tabla"], {"id": "x1", "nombre": "</script><img src=x onerror=alert(1)>", "precio": 5,
                                           "costo": 1, "existencia": 3, "orden": 3})
    r = ver(prender()["token"])
    assert "<img" not in r["body"] and r["body"].count("</script>") == 2
    assert "Tienda &lt;/script&gt;&lt;b&gt;{{DATOS}}&lt;/b&gt;" in r["body"]
    assert any(p["nombre"].startswith("</script>") for p in datos(r)["productos"])


def test_la_pagina_del_tendero_lo_ofrece_en_mas(aws):
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    for texto in ('<p class="mas-tit">Pedidos por WhatsApp</p>',
                  "Tus clientes del barrio ven qué tienes y te mandan su pedido por WhatsApp.",
                  "Prender el enlace", "Cambiar el enlace", "Apagar el enlace", "Copiar enlace"):
        assert texto in src


def test_se_presenta_como_pedidos_del_barrio_no_como_tienda_en_linea():
    html = (RAIZ / "lambda" / "catalogo.html").read_text(encoding="utf-8")
    assert "Mira qué hay en {{COMERCIO}} y manda tu pedido por WhatsApp." in html
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    for texto in (html, src):
        bajo = texto.lower()
        assert "tienda en línea" not in bajo and "catálogo en línea" not in bajo
        assert not re.search(r"\bmen[uú]\b", bajo)


def test_pagina_publica_sin_innerhtml_ni_dependencias():
    html = (RAIZ / "lambda" / "catalogo.html").read_text(encoding="utf-8")
    assert "innerHTML" not in html and "http://" not in html
    assert re.findall(r"https://[^\"' ]+", html) == ["https://wa.me/?text="]
    assert "Aquí no se cobra nada." in html and len(html.encode()) < 30_000


@pytest.mark.skipif(shutil.which("node") is None, reason="se necesita Node.js")
def test_mensaje_del_pedido_del_cliente(tmp_path):
    (tmp_path / "probar.js").write_text("""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const cuerpo = src.split("// @cliente-inicio")[1].split("// @cliente-fin")[0];
const f = new Function(cuerpo.replace(/^[^\\n]*\\n/, "") + "; return textoPedidoCliente;")();
process.stdout.write(JSON.stringify(f("Abarrotes La Esquina", [
  {nombre: "Coca-Cola 600 ml", precio: 22, cantidad: 2}, {nombre: "Papas sal 45 g", precio: 19.5, cantidad: 1}])));
""", encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "probar.js"), str(RAIZ / "lambda" / "catalogo.html")],
                         capture_output=True, check=True)
    assert json.loads(out.stdout.decode("utf-8")) == (
        "Hola, quiero hacer un pedido a Abarrotes La Esquina:\n"
        "- 2 × Coca-Cola 600 ml ($22.00 c/u)\n"
        "- 1 × Papas sal 45 g ($19.50 c/u)\n"
        "Total aproximado: $63.50\n"
        "¿Me confirman si hay?")
