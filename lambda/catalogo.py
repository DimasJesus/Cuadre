"""Catálogo en línea: GET /catalogo/{token}, público y de SOLO LECTURA.

Corre en su propia Lambda, que solo tiene permiso de LECTURA en la tabla y ninguno en SSM:
aunque alguien mande otra cosa, no puede cambiar nada. La ruta tiene límite de peticiones
en API Gateway. El cliente arma su pedido y lo manda por WhatsApp; aquí no se cobra ni se guarda nada.
"""
import html
import json
import re
from pathlib import Path

import tienda
from http_utils import log

_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_plantilla = None

_ENCABEZADOS = {
    "Content-Type": "text/html; charset=utf-8",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex",
    "Content-Security-Policy": ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                "img-src data:; base-uri 'none'; form-action 'none'"),
}


def _datos_js(datos) -> str:
    """JSON seguro dentro de <script type="application/json"> (sin poder cerrar la etiqueta)."""
    return (json.dumps(datos, ensure_ascii=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def _resp(status: int, cuerpo: str) -> dict:
    return {"statusCode": status, "headers": dict(_ENCABEZADOS), "body": cuerpo}


def _no_disponible(status: int = 404) -> dict:
    return _resp(status, "<!DOCTYPE html><html lang=\"es-MX\"><head><meta charset=\"utf-8\">"
                         "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                         "<title>Enlace de pedidos no disponible</title></head><body style=\"font:18px/1.5 system-ui,sans-serif;"
                         "color:#1B1F1D;max-width:32rem;margin:3rem auto;padding:0 1rem\"><h1>Este enlace de pedidos no está "
                         "disponible.</h1><p>Pídele a la tienda el enlace nuevo.</p></body></html>")


def handler(event, context):
    if event.get("httpMethod") != "GET":
        return _no_disponible(405)
    token = (event.get("pathParameters") or {}).get("token") or ""
    if not _TOKEN.match(token):
        return _no_disponible()
    prods = tienda.catalogo_publico(tienda.tabla(), token)
    if prods is None:
        return _no_disponible()
    global _plantilla
    if _plantilla is None:
        _plantilla = (Path(__file__).parent / "catalogo.html").read_text(encoding="utf-8")
    log(msg="catalogo visto", productos=len(prods))
    valores = {"COMERCIO": html.escape(tienda.comercio()),
               "DATOS": _datos_js({"comercio": tienda.comercio(), "productos": prods})}
    # Una sola pasada: lo que traiga un nombre nunca se vuelve a reemplazar.
    return _resp(200, re.sub(r"\{\{(COMERCIO|DATOS)\}\}", lambda m: valores[m.group(1)], _plantilla))
