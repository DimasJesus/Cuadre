"""Lambda de la app del tendero: sirve la página y la API JSON.

Rutas:
  GET  /                         página (pública; la API pide la clave de la tienda)
  GET  /api/productos            catálogo
  POST /api/ventas               {items:[{id,cantidad}], metodo:"codi"|"efectivo",
                                  recibido?, cambio?}  (recibido/cambio solo efectivo)
  GET  /api/ventas/{id}          estado de la venta (la página consulta cada 2 s)
  POST /api/ventas/{id}/cancelar cancelar una venta CoDi que no se ha pagado
  POST /api/ventas/{id}/anular   deshacer una venta en efectivo (primeros 5 minutos)
  POST /api/ventas/{id}/celular  {telefono} cobrar la venta CoDi pendiente al celular (/codi/pn);
                                 el teléfono no se guarda ni se loguea
  GET  /api/surtir               pedido sugerido para el repartidor
  POST /api/compras              {proveedor, items:[{id,cantidad,costo_unitario?}], pagado_con?: "efectivo"|"otro"}
  GET  /api/ventas?fecha=        historial: ventas cobradas del día
  POST /api/voz                   interpreta una venta dictada ({"texto"}) -> líneas de la cuenta
  GET  /api/cortes?fecha=        efectivo esperado del día y cortes hechos
  GET  /api/cortes?fecha=&dias=  1 o 7 días con totales y cortes, para exportar a CSV (solo lectura)
  GET  /api/catalogo             si el catálogo en línea está prendido y su token
  POST /api/catalogo             {activo, nuevo?} prenderlo, apagarlo o cambiar el enlace
  POST /api/cortes               {fondo, contado} corte de caja de hoy: cuadra / faltan / sobran
  GET  /api/resumen?fecha=AAAA-MM-DD

Celular como escáner de la computadora:
  POST /api/escaner                      la computadora pide conectar: {sesion, codigo (6 dígitos)}
  POST /api/escaner/vincular             {codigo} el celular se liga a esa sesión
  GET  /api/escaner/{sesion}?desde=      la computadora recoge lo escaneado y si el celular sigue conectado
  POST /api/escaner/{sesion}             {codigo} lectura del celular · {hola:true} sigue conectado · {cerrar:true}
  POST /api/productos/{id}/codigo        {codigo} guarda el código de barras de un producto

Inventario:
  POST /api/productos                    alta de producto {nombre, precio, costo, existencia?, categoria?,
                                         codigo?, proveedor?, unidades_por_caja?, dias_entre_visitas?}
  POST /api/productos/{id}               editar los mismos campos (solo los que se manden)

Todas las rutas /api/* exigen el encabezado X-Cuadre-Clave (parámetro SSM clave-tienda).
"""
import hmac
import html
import json
import os
import re
from pathlib import Path

import config
import pey_client
import tienda
from http_utils import encabezados, json_resp, log

_FECHA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID = re.compile(r"^[0-9a-f]{32}$")
_PROD_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_pey = None
_plantilla = None


def _cliente_pey():
    global _pey
    clave = config.obtener("pey-api-key")["pey-api-key"]
    if _pey is None or _pey[0] != clave:
        _pey = (clave, pey_client.PeyClient(clave))
    return _pey[1]


def _js(texto: str) -> str:
    """Texto como literal de JavaScript seguro dentro de <script> (comillas incluidas)."""
    return (json.dumps(texto, ensure_ascii=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


# Solo en la copia del jurado (CuadreDemo): dónde está la clave.
_AVISO_JURADO = '<p class="ayuda aviso-jurado">¿Eres del jurado? La clave está en las instrucciones de prueba.</p>'


def _pagina() -> dict:
    global _plantilla
    if _plantilla is None:
        _plantilla = (Path(__file__).parent / "pagina.html").read_text(encoding="utf-8")
    cuerpo = (_plantilla
              .replace("{{COMERCIO}}", html.escape(tienda.comercio()))
              .replace("{{TITULAR_JS}}", _js(os.environ.get("TITULAR_CUENTA", "")))
              .replace("{{TITULAR}}", html.escape(os.environ.get("TITULAR_CUENTA", "")))
              .replace("{{COMISION}}", html.escape(f"{tienda.comision_tarjeta() * 100:.2f}"))
              .replace("{{IVA}}", html.escape(f"{tienda.iva() * 100:.0f}"))
              .replace("{{AVISO_JURADO}}", _AVISO_JURADO if os.environ.get("AVISO_JURADO") == "si" else ""))
    return {
        "statusCode": 200,
        "headers": {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": ("default-src 'none'; script-src 'unsafe-inline'; "
                                        "style-src 'unsafe-inline'; img-src data:; font-src data:; media-src mediastream: blob:; "
                                        "connect-src 'self'; base-uri 'none'; form-action 'none'"),
        },
        "body": cuerpo,
    }


def _autorizado(event) -> bool:
    enviada = encabezados(event).get("x-cuadre-clave", "")
    try:
        real = config.obtener("clave-tienda")["clave-tienda"]
    except config.ConfigError:
        log(msg="falta el parámetro clave-tienda en SSM")
        return False
    return bool(enviada) and hmac.compare_digest(enviada.encode(), real.encode())


def _json_body(event) -> dict:
    try:
        datos = json.loads(event.get("body") or "{}")
    except (json.JSONDecodeError, TypeError):
        raise tienda.ErrorVenta("Solicitud inválida.") from None
    if not isinstance(datos, dict):
        raise tienda.ErrorVenta("Solicitud inválida.")
    return datos


def _crear_venta(event) -> dict:
    datos = _json_body(event)
    t = tienda.tabla()
    venta = tienda.crear_venta(t, datos.get("items"), datos.get("metodo"),
                               recibido=datos.get("recibido"), cambio=datos.get("cambio"))
    venta_id = venta["pk"].split("#", 1)[1]
    if venta["metodo"] == "codi":
        try:
            qr = _cliente_pey().crear_qr(
                venta["total"], tienda.concepto(venta["numero"]),
                {"venta": venta_id, "origen": "cuadre"},
                num_ref=pey_client.num_ref_para(venta["numero"]),
                expiracion=tienda.vigencia_qr())
        except (pey_client.PeyError, config.ConfigError, ValueError) as e:
            log(msg="qr rechazado", venta=venta_id, status=getattr(e, "status", None),
                error_tipo=getattr(e, "tipo", None), request_id=getattr(e, "request_id", None))
            tienda.marcar_error_qr(t, venta_id)
            return json_resp(502, {"error": "No se pudo generar el QR de CoDi. Intenta de nuevo o cobra en efectivo."})
        tienda.guardar_qr(t, venta_id, qr)
        venta = tienda.obtener_venta(t, venta_id)
    log(msg="venta creada", venta=venta_id, numero=venta["numero"], metodo=venta["metodo"])
    return json_resp(201, _con_alertas(t, venta))


def _cobro_celular(event, t, venta: dict) -> dict:
    """Manda la solicitud de cobro CoDi al celular del cliente para una venta CoDi pendiente."""
    venta_id = venta["pk"].split("#", 1)[1]
    venta = tienda.vencer_si_toca(t, venta)
    tienda.validar_envio_pn(venta)
    telefono = pey_client.normalizar_telefono(_json_body(event).get("telefono"))
    if telefono is None:
        raise tienda.ErrorVenta("Revisa el número: deben ser 10 dígitos.")
    vigencia = tienda.vigencia_pn()
    try:
        r = _cliente_pey().cobro_push(
            venta["total"], telefono, tienda.concepto(venta["numero"]),
            {"venta": venta_id, "origen": "cuadre"},
            num_ref=pey_client.num_ref_para(venta["numero"]), expiracion=vigencia)
    except (pey_client.PeyError, config.ConfigError, ValueError) as e:
        # Nunca se loguea el teléfono ni el mensaje de pey (podría repetirlo).
        log(msg="cobro al celular rechazado", venta=venta_id, status=getattr(e, "status", None),
            error_tipo=getattr(e, "tipo", None), request_id=getattr(e, "request_id", None))
        return json_resp(502, {"error": "No se pudo enviar el cobro al celular. Revisa el número o muestra el QR."})
    del telefono
    actual = tienda.guardar_pn(t, venta_id, r["transactionId"], tienda.ahora() + vigencia)
    log(msg="cobro al celular enviado", venta=venta_id, numero=venta["numero"])
    return json_resp(200, _con_alertas(t, actual or tienda.obtener_venta(t, venta_id)))


def _verificar(t, venta: dict) -> None:
    """Si el aviso de Pey tarda, se le pregunta directo. Un fallo aquí no rompe la consulta."""
    try:
        cliente = _cliente_pey()
        rapido = pey_client.PeyClient(cliente._api_key, base_url=cliente._base_url, timeout=3.0,
                                      opener=cliente._open)  # que la consulta nunca agote la Lambda
        resultado = tienda.verificar_con_pey(t, venta, rapido)
        if resultado:
            log(msg="pago encontrado por consulta", venta=venta["pk"], resultado=resultado)
    except (pey_client.PeyError, ValueError) as e:
        log(msg="consulta a pey falló", venta=venta["pk"], error=str(e))


def _con_alertas(t, venta: dict) -> dict:
    vista = tienda.vista_venta(venta)
    if venta["estado"] == "pagada":
        vista["alertas_resurtido"] = tienda.alertas_para(t, [i["id"] for i in venta["items"]])
    return vista


def handler(event, context):
    metodo = event.get("httpMethod", "GET")
    recurso = event.get("resource") or event.get("path") or "/"
    params = event.get("pathParameters") or {}

    if metodo == "GET" and recurso == "/":
        return _pagina()
    if not _autorizado(event):
        return json_resp(401, {"error": "Clave del negocio incorrecta."})

    t = tienda.tabla()
    try:
        if metodo == "GET" and recurso == "/api/productos":
            prods = tienda.productos(t)
            estados = tienda.estado_existencias(t, prods)
            return json_resp(200, {"comercio": tienda.comercio(),
                                   "productos": [tienda.vista_producto(p, estados.get(p["sk"])) for p in prods]})
        if metodo == "GET" and recurso == "/api/ventas":
            fecha = (event.get("queryStringParameters") or {}).get("fecha")
            if fecha and not _FECHA.match(fecha):
                return json_resp(400, {"error": "Fecha inválida (AAAA-MM-DD)."})
            return json_resp(200, tienda.historial(t, fecha))
        if metodo == "POST" and recurso == "/api/ventas":
            return _crear_venta(event)
        if metodo == "POST" and recurso == "/api/voz":
            # Solo interpreta el texto que ya reconoció el navegador; no crea ventas ni cobra.
            texto = _json_body(event).get("texto")
            if not isinstance(texto, str) or not texto.strip():
                return json_resp(400, {"error": "No llegó nada que interpretar."})
            import voz
            prods = [p for p in tienda.productos(t) if not p.get("prueba")]
            return json_resp(200, voz.interpretar(texto, [{"id": p["sk"], "nombre": p["nombre"]} for p in prods]))
        if recurso.startswith("/api/ventas/{id}"):
            venta_id = params.get("id", "")
            if not _ID.match(venta_id):
                return json_resp(404, {"error": "Venta no encontrada."})
            venta = tienda.obtener_venta(t, venta_id)
            if venta is None:
                return json_resp(404, {"error": "Venta no encontrada."})
            if metodo == "GET" and recurso == "/api/ventas/{id}":
                venta = tienda.vencer_si_toca(t, venta)
                if tienda.toca_verificar(venta):
                    _verificar(t, venta)
                    venta = tienda.obtener_venta(t, venta_id)
                return json_resp(200, _con_alertas(t, venta))
            if metodo == "POST" and recurso == "/api/ventas/{id}/cancelar":
                return json_resp(200, tienda.vista_venta(tienda.cancelar_venta(t, venta_id)))
            if metodo == "POST" and recurso == "/api/ventas/{id}/celular":
                return _cobro_celular(event, t, venta)
            if metodo == "POST" and recurso == "/api/ventas/{id}/anular":
                anulada = tienda.anular_venta(t, venta_id)
                log(msg="venta anulada", venta=venta_id, numero=anulada["numero"])
                return json_resp(200, tienda.vista_venta(anulada))
        if recurso == "/api/escaner" and metodo == "POST":
            return json_resp(201, tienda.crear_sesion_escaner(t))
        if recurso == "/api/escaner/vincular" and metodo == "POST":
            return json_resp(200, {"sesion": tienda.vincular_escaner(t, _json_body(event).get("codigo"))})
        if recurso == "/api/escaner/{sesion}":
            sesion = params.get("sesion", "")
            if not _ID.match(sesion):
                return json_resp(404, {"error": "Conexión no encontrada."})
            if metodo == "GET":
                desde = (event.get("queryStringParameters") or {}).get("desde")
                return json_resp(200, tienda.lecturas(t, sesion, desde))
            if metodo == "POST":
                datos = _json_body(event)
                if datos.get("cerrar") is True:
                    tienda.cerrar_sesion_escaner(t, sesion)
                    return json_resp(200, {"ok": True})
                if datos.get("hola") is True:
                    tienda.marcar_conectado(t, sesion)
                    return json_resp(200, {"ok": True})
                return json_resp(201, tienda.registrar_lectura(t, sesion, datos.get("codigo")))
        if recurso == "/api/productos" and metodo == "POST":
            return json_resp(201, tienda.crear_producto(t, _json_body(event)))
        if recurso == "/api/productos/{id}" and metodo == "POST":
            pid = params.get("id", "")
            if not _PROD_ID.match(pid):
                return json_resp(404, {"error": "Producto no encontrado."})
            return json_resp(200, tienda.editar_producto(t, pid, _json_body(event)))
        if recurso == "/api/productos/{id}/codigo" and metodo == "POST":
            pid = params.get("id", "")
            if not _PROD_ID.match(pid):
                return json_resp(404, {"error": "Producto no encontrado."})
            return json_resp(200, tienda.asignar_codigo(t, pid, _json_body(event).get("codigo")))
        if metodo == "GET" and recurso == "/api/surtir":
            return json_resp(200, tienda.plan_resurtido(t))
        if metodo == "POST" and recurso == "/api/compras":
            datos = _json_body(event)
            return json_resp(201, tienda.registrar_compra(t, datos.get("proveedor"), datos.get("items"),
                                                          datos.get("pagado_con", "efectivo")))
        if recurso == "/api/cortes" and metodo == "GET":
            qs = event.get("queryStringParameters") or {}
            fecha = qs.get("fecha")
            if fecha and not _FECHA.match(fecha):
                return json_resp(400, {"error": "Fecha inválida (AAAA-MM-DD)."})
            if "dias" in qs:   # para exportar a CSV (1 = el día, 7 = la semana)
                if qs["dias"] not in ("1", "7"):
                    return json_resp(400, {"error": "Solo se puede exportar un día o una semana."})
                try:
                    return json_resp(200, tienda.cortes_rango(t, fecha, int(qs["dias"])))
                except ValueError:
                    return json_resp(400, {"error": "Fecha inválida (AAAA-MM-DD)."})
            return json_resp(200, tienda.datos_corte(t, fecha))
        if recurso == "/api/cortes" and metodo == "POST":
            datos = _json_body(event)
            return json_resp(201, tienda.crear_corte(t, datos.get("fondo"), datos.get("contado")))
        if recurso == "/api/catalogo" and metodo == "GET":
            return json_resp(200, tienda.estado_catalogo(t))
        if recurso == "/api/catalogo" and metodo == "POST":
            datos = _json_body(event)
            estado = tienda.cambiar_catalogo(t, datos.get("activo"), datos.get("nuevo", False))
            log(msg="catalogo en linea", activo=estado["activo"], nuevo=datos.get("nuevo", False))
            return json_resp(200, estado)
        if metodo == "GET" and recurso == "/api/resumen":
            fecha = (event.get("queryStringParameters") or {}).get("fecha")
            if fecha and not _FECHA.match(fecha):
                return json_resp(400, {"error": "Fecha inválida (AAAA-MM-DD)."})
            try:
                return json_resp(200, tienda.resumen(t, fecha))
            except ValueError:
                return json_resp(400, {"error": "Fecha inválida (AAAA-MM-DD)."})
    except tienda.ErrorVenta as e:
        return json_resp(400, {"error": str(e)})
    return json_resp(404, {"error": "Ruta no encontrada."})
