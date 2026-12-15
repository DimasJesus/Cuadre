"""Lógica de negocio de Cuadre y acceso a DynamoDB (una sola tabla, pk + sk).

Modelo de datos (pk / sk):
- "PROD"            / <id_producto>  -> catálogo: nombre, precio, costo, existencia, codigo,
                                        proveedor, dias_entre_visitas, ultima_visita,
                                        unidades_por_caja, orden, prueba
- "VENTA#<id>"      / "V"            -> venta: numero, items, total, costo_total, metodo,
                                        estado, creada, vence, fecha, qr_id, recibido, cambio...
- "SEQ"             / "VENTA"        -> contador atómico del número de venta
- "REF#<qr_id>"     / "R"            -> de qué venta es un QR de pey (para el webhook)
- "REF#PN#<tx_id>"  / "R"            -> de qué venta es un cobro al celular de pey (el teléfono NO se guarda)
- "PAGO#<tx_id>"    / "P"            -> idempotencia: un aviso de pago se aplica UNA vez
- "UD#<id_producto>"/ <AAAA-MM-DD>   -> unidades vendidas por producto y día (pronóstico)
- "DIA"             / <AAAA-MM-DD>   -> totales del día: ingresos, costo_vendido, compras...
- "COMPRA"          / <fecha>#<ts>#<id> -> compras al proveedor (gastos)
- "VD#<AAAA-MM-DD>" / <numero 8 díg.> -> historial: copia corta de cada venta del día (CoDi desde que se crea; efectivo al cobrarse)
- "ESCS#<sesion>"   / "S"            -> celular conectado como escáner a una computadora (vence en horas)
- "VINC#<6 dígitos>"/ "V"            -> código para ligar el celular con esa sesión (vence en minutos)
- "ESC#<sesion>"    / <ms>#<rand>    -> códigos leídos por el celular, en orden (ttl de un día)

Reglas que no se rompen (poka-yoke):
- El total de una venta SIEMPRE se calcula aquí con los precios del catálogo; el navegador
  solo manda qué productos y cuántos.
- Una venta se aplica (baja existencias y suma al día) en UNA transacción de DynamoDB,
  junto con el registro del pago: o pasa todo o no pasa nada.
- El mismo aviso de pago nunca se aplica dos veces (PAGO#<transactionId> condicional).
- Un pago con monto distinto al total NO se aplica: queda "revisar_monto".
- Deshacer (anular) solo existe para efectivo y en los primeros minutos; revierte existencias
  y totales del día en UNA transacción.
"""
import math
import os
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

CENTAVO = Decimal("0.01")
# México (centro) no tiene horario de verano desde 2022: UTC-6 fijo.
ZONA = timezone(timedelta(hours=-6))

ESTADOS_COBRABLES = ("pendiente", "vencida")
MAX_LINEAS = 20
MAX_CANTIDAD = 999
MAX_RECIBIDO = Decimal("100000")
MINUTOS_ANULAR = 5
CATEGORIAS = ("Bebidas", "Botanas", "Pan", "Lácteos", "Abarrotes", "Hielo")  # sugeridas; el negocio puede crear las suyas
LARGO_CATEGORIA = 30

_tabla = None
_reloj = time.time  # reemplazable en pruebas


class ErrorVenta(Exception):
    """Error de validación que se le puede mostrar al tendero tal cual."""


# ---------------------------------------------------------------- utilidades

def tabla():
    global _tabla
    if _tabla is None:
        import boto3
        _tabla = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _tabla


def reiniciar():
    global _tabla
    _tabla = None


def ahora() -> int:
    return int(_reloj())


def fecha_local(ts: int | None = None) -> str:
    return datetime.fromtimestamp(ahora() if ts is None else ts, ZONA).date().isoformat()


def dinero(valor) -> Decimal:
    return Decimal(str(valor)).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def _env_decimal(nombre: str, defecto: str) -> Decimal:
    return Decimal(os.environ.get(nombre, defecto))


def comision_tarjeta() -> Decimal:
    """Comisión de referencia de una terminal (sin IVA). Configurable en el stack."""
    return _env_decimal("COMISION_TARJETA", "0.0399")


def iva() -> Decimal:
    return _env_decimal("IVA", "0.16")


def costo_tarjeta(total: Decimal) -> Decimal:
    """Lo que la terminal se habría llevado por cobrar `total` con tarjeta (comisión + IVA)."""
    return dinero(Decimal(total) * comision_tarjeta() * (1 + iva()))


def colchon_dias() -> int:
    return int(os.environ.get("COLCHON_DIAS", "2"))


def ventana_dias() -> int:
    return int(os.environ.get("VENTANA_DIAS", "14"))


def vigencia_qr() -> int:
    return int(os.environ.get("VIGENCIA_QR", "600"))


def vigencia_pn() -> int:
    return int(os.environ.get("VIGENCIA_PN", "360"))


MAX_ENVIOS_PN = 3


def comercio() -> str:
    return " ".join(os.environ.get("COMERCIO_NOMBRE", "Mi tienda").split())


LARGO_CONCEPTO_BANCO = 19  # lo que alcanzan a mostrar algunos bancos


def concepto(numero: int) -> str:
    """"Venta {numero} {comercio}" en máximo 19 caracteres.

    El número nunca se recorta. Del nombre de la tienda entran solo palabras completas
    (nada de "La Esq"); si no cabe ninguna, queda "Venta {numero}".
    """
    prefijo = f"Venta {numero}"
    espacio = LARGO_CONCEPTO_BANCO - len(prefijo) - 1
    nombre = ""
    for palabra in comercio().split():
        candidato = f"{nombre} {palabra}".strip()
        if len(candidato) > espacio:
            break
        nombre = candidato
    return f"{prefijo} {nombre}" if nombre else prefijo


def _a_json(valor):
    """Convierte Decimal de DynamoDB a tipos JSON (números con 2 decimales como float)."""
    if isinstance(valor, list):
        return [_a_json(v) for v in valor]
    if isinstance(valor, dict):
        return {k: _a_json(v) for k, v in valor.items()}
    if isinstance(valor, Decimal):
        return int(valor) if valor == valor.to_integral_value() and valor.as_tuple().exponent >= 0 \
            else float(valor)
    return valor


# ---------------------------------------------------------------- catálogo

def productos(t=None) -> list[dict]:
    t = t or tabla()
    from boto3.dynamodb.conditions import Key
    items, inicio = [], None
    while True:
        kw = {"KeyConditionExpression": Key("pk").eq("PROD")}
        if inicio:
            kw["ExclusiveStartKey"] = inicio
        r = t.query(**kw)
        items += r.get("Items", [])
        inicio = r.get("LastEvaluatedKey")
        if not inicio:
            break
    return sorted(items, key=lambda p: (int(p.get("orden", 999)), p["nombre"]))


_PALABRAS_CATEGORIA = (
    ("Hielo", ("hielo",)),
    ("Bebidas", ("coca", "refresco", "agua", "jugo", "pepsi", "sprite", "fanta", "cerveza", "bebida")),
    ("Lácteos", ("leche", "yogur", "queso", "crema", "mantequilla")),
    ("Pan", ("pan ", "pan,", "bimbo", "gansito", "mantecada", "dona", "bolillo")),
    ("Botanas", ("papas", "fritura", "galleta", "dulce", "chocolate", "cacahuate", "botana")),
)


def limpiar_categoria(valor) -> str | None:
    """Texto de categoría limpio (espacios normalizados, 1 a 30 caracteres) o None."""
    if not isinstance(valor, str):
        return None
    v = " ".join(valor.split())
    return v if 0 < len(v) <= LARGO_CATEGORIA else None


def categoria_de(p: dict) -> str:
    """Categoría guardada (cualquiera que haya creado el negocio) o, para productos dados de alta
    antes de existir el campo, una deducida del nombre. Si no se reconoce: "Abarrotes"."""
    guardada = limpiar_categoria(p.get("categoria"))
    if guardada:
        return guardada
    nombre = f" {str(p.get('nombre', '')).lower()} "
    for cat, palabras in _PALABRAS_CATEGORIA:
        if any(w in nombre for w in palabras):
            return cat
    return "Abarrotes"


def vista_producto(p: dict, estado: dict | None = None) -> dict:
    vista = {
        "id": p["sk"], "nombre": p["nombre"], "precio": p["precio"], "costo": p["costo"],
        "existencia": p.get("existencia", 0), "codigo": p.get("codigo"),
        "proveedor": p.get("proveedor"), "unidades_por_caja": p.get("unidades_por_caja", 1),
        "dias_entre_visitas": p.get("dias_entre_visitas", 7),
        "prueba": bool(p.get("prueba", False)), "categoria": categoria_de(p),
        "servicio": bool(p.get("servicio", False)),
    }
    if p.get("descripcion"):
        vista["descripcion"] = p["descripcion"]
    if estado is not None:
        vista.update(estado)
    return _a_json(vista)


def estado_existencias(t, prods: list[dict], hoy: str | None = None) -> dict[str, dict]:
    """Para la rejilla de Vender: cuántos días alcanza lo que hay y cuántas piezas van hoy.

    Una consulta por producto (UD#<id> de la ventana + hoy). La demanda usa la misma regla
    que el resurtido (días completos, sin contar hoy).
    """
    hoy = hoy or fecha_local()
    h = date.fromisoformat(hoy)
    inicio = (h - timedelta(days=ventana_dias())).isoformat()
    ayer = (h - timedelta(days=1)).isoformat()
    estados = {}
    for p in prods:
        datos = _unidades_por_dia(t, p["sk"], inicio, hoy)
        vendidos_hoy = datos.pop(hoy, 0)
        alcanza = None
        if datos:
            dias = (date.fromisoformat(ayer) - date.fromisoformat(min(datos))).days + 1
            d = Decimal(sum(datos.values())) / dias
            if d > 0:
                alcanza = (Decimal(int(p.get("existencia", 0))) / d).quantize(Decimal("0.1"))
        estados[p["sk"]] = {"vendidos_hoy": vendidos_hoy, "alcanza_dias": alcanza}
    return estados


def guardar_producto(t, datos: dict) -> None:
    """Alta o reemplazo de un producto (lo usa el script de datos de ejemplo)."""
    item = {
        "pk": "PROD", "sk": datos["id"], "nombre": datos["nombre"],
        "precio": dinero(datos["precio"]), "costo": dinero(datos["costo"]),
        "existencia": int(datos.get("existencia", 0)),
        "proveedor": datos.get("proveedor", "Proveedor"),
        "dias_entre_visitas": int(datos.get("dias_entre_visitas", 7)),
        "unidades_por_caja": int(datos.get("unidades_por_caja", 1)),
        "orden": int(datos.get("orden", 999)),
        "prueba": bool(datos.get("prueba", False)),
    }
    if limpiar_categoria(datos.get("categoria")):
        item["categoria"] = limpiar_categoria(datos["categoria"])
    if datos.get("codigo"):
        item["codigo"] = str(datos["codigo"])
    if datos.get("ultima_visita"):
        item["ultima_visita"] = datos["ultima_visita"]
    if datos.get("descripcion"):
        item["descripcion"] = str(datos["descripcion"])[:80]
    t.put_item(Item=item)


# ---------------------------------------------------------------- ventas

def _validar_lineas(lineas) -> dict[str, int]:
    """[{id, cantidad}] -> {id: cantidad} sumando repetidos. Lanza ErrorVenta si algo está mal."""
    if not isinstance(lineas, list) or not lineas:
        raise ErrorVenta("La venta no tiene productos.")
    if len(lineas) > MAX_LINEAS:
        raise ErrorVenta(f"Máximo {MAX_LINEAS} productos distintos por venta.")
    juntas: dict[str, int] = {}
    for linea in lineas:
        if not isinstance(linea, dict):
            raise ErrorVenta("Producto inválido.")
        pid, cant = linea.get("id"), linea.get("cantidad")
        if not isinstance(pid, str) or not pid or len(pid) > 64:
            raise ErrorVenta("Producto inválido.")
        if isinstance(cant, bool) or not isinstance(cant, int) or not 1 <= cant <= MAX_CANTIDAD:
            raise ErrorVenta(f"La cantidad debe ser un entero entre 1 y {MAX_CANTIDAD}.")
        juntas[pid] = juntas.get(pid, 0) + cant
    if len(juntas) > MAX_LINEAS:
        raise ErrorVenta(f"Máximo {MAX_LINEAS} productos distintos por venta.")
    if any(c > MAX_CANTIDAD for c in juntas.values()):
        raise ErrorVenta(f"Máximo {MAX_CANTIDAD} piezas por producto.")
    return juntas


def armar_venta(t, lineas) -> dict:
    """Calcula renglones, total y costo con los precios del catálogo (nunca del navegador)."""
    juntas = _validar_lineas(lineas)
    catalogo = {p["sk"]: p for p in productos(t)}
    items, total, costo_total = [], Decimal("0"), Decimal("0")
    for pid, cant in juntas.items():
        p = catalogo.get(pid)
        if p is None:
            raise ErrorVenta("Uno de los productos ya no existe en el catálogo.")
        precio, costo = dinero(p["precio"]), dinero(p["costo"])
        renglon = {"id": pid, "nombre": p["nombre"], "cantidad": cant, "precio": precio, "costo": costo}
        if p.get("prueba"):
            renglon["prueba"] = True
        if p.get("servicio"):
            renglon["servicio"] = True
        items.append(renglon)
        total += precio * cant
        costo_total += costo * cant
    total = dinero(total)
    if total <= 0:
        raise ErrorVenta("El total debe ser mayor a $0.")
    return {"items": items, "total": total, "costo_total": dinero(costo_total)}


def _siguiente_numero(t) -> int:
    r = t.update_item(Key={"pk": "SEQ", "sk": "VENTA"}, UpdateExpression="ADD n :uno",
                      ExpressionAttributeValues={":uno": 1}, ReturnValues="UPDATED_NEW")
    return int(r["Attributes"]["n"])


def _indice_pendiente(venta: dict) -> dict:
    """Renglón del historial del día para una venta CoDi recién creada (aún sin cobrar).

    Se escribe en la misma transacción que la venta; al cobrarse, _acciones_aplicar lo reemplaza
    por el renglón definitivo. Si se cancela o vence, el historial consulta la venta para saberlo.
    """
    return {"pk": f"VD#{venta['fecha']}", "sk": f"{int(venta['numero']):08d}",
            "venta": venta["pk"].split("#", 1)[1], "numero": venta["numero"], "hora": venta["creada"],
            "metodo": venta["metodo"], "total": venta["total"], "estado": "pendiente",
            "items": [{"nombre": it["nombre"], "cantidad": it["cantidad"]} for it in venta["items"]],
            **({"prueba": True} if any(it.get("prueba") for it in venta["items"]) else {})}


def _acciones_aplicar(t, venta: dict, metodo: str, ts: int, signo: int = 1, canal: str | None = None) -> list[dict]:
    """Acciones de transacción que bajan existencias y suman al día de la venta.

    Con signo = -1 hacen exactamente lo contrario (deshacer una venta en efectivo).
    canal = "celular" marca en el historial que la venta CoDi se pagó con la solicitud al celular.
    """
    nombre = t.name
    fecha = venta["fecha"]
    acciones = []
    for it in venta["items"]:
        if not it.get("servicio"):          # los servicios no llevan existencias
            acciones.append({"Update": {
                "TableName": nombre, "Key": {"pk": "PROD", "sk": it["id"]},
                "UpdateExpression": "ADD existencia :menos",
                "ConditionExpression": "attribute_exists(pk)",
                "ExpressionAttributeValues": {":menos": -int(it["cantidad"]) * signo},
            }})
        acciones.append({"Update": {
            "TableName": nombre, "Key": {"pk": f"UD#{it['id']}", "sk": fecha},
            "UpdateExpression": "ADD unidades :c, ganancia :g",
            "ExpressionAttributeValues": {
                ":c": int(it["cantidad"]) * signo,
                ":g": dinero((Decimal(it["precio"]) - Decimal(it["costo"])) * int(it["cantidad"]) * signo)},
        }})
    ahorro = costo_tarjeta(venta["total"]) if metodo == "codi" else Decimal("0.00")
    campo = "ventas_codi" if metodo == "codi" else "ventas_efectivo"
    acciones.append({"Update": {
        "TableName": nombre, "Key": {"pk": "DIA", "sk": fecha},
        "UpdateExpression": (f"ADD ingresos :tot, costo_vendido :cos, num_ventas :uno, "
                             f"{campo} :tot, ahorro_comisiones :aho"),
        "ExpressionAttributeValues": {":tot": Decimal(venta["total"]) * signo,
                                      ":cos": Decimal(venta["costo_total"]) * signo,
                                      ":uno": signo, ":aho": ahorro * signo},
    }})
    clave = {"pk": f"VD#{fecha}", "sk": f"{int(venta['numero']):08d}"}
    if signo == 1:
        copia = {**clave, "venta": venta["pk"].split("#", 1)[1], "numero": venta["numero"],
                 "hora": ts, "metodo": metodo, "total": venta["total"],
                 "ganancia": dinero(Decimal(venta["total"]) - Decimal(venta["costo_total"])),
                 "items": [{"nombre": it["nombre"], "cantidad": it["cantidad"]} for it in venta["items"]]}
        for campo in ("recibido", "cambio"):
            if campo in venta:
                copia[campo] = venta[campo]
        if canal:
            copia["canal"] = canal
        if any(it.get("prueba") for it in venta["items"]):
            copia["prueba"] = True
        acciones.append({"Put": {"TableName": nombre, "Item": copia}})
    else:
        acciones.append({"Update": {"TableName": nombre, "Key": clave,
                                    "UpdateExpression": "SET anulada = :si",
                                    "ExpressionAttributeValues": {":si": True}}})
    return acciones


def historial(t, fecha: str | None = None) -> dict:
    """Ventas del día, la más reciente primero, cada una con su estado:
    pagada, anulada (efectivo deshecho), pendiente, vencida, cancelada o revisar_monto.

    Los renglones cobrados ya traen su estado final. Los de CoDi sin cobrar se consultan en la venta,
    porque cancelar o vencer una venta no reescribe el historial.
    """
    from boto3.dynamodb.conditions import Key
    fecha = fecha or fecha_local()
    ventas, inicio = [], None
    while True:
        extra = {"ExclusiveStartKey": inicio} if inicio else {}
        r = t.query(KeyConditionExpression=Key("pk").eq(f"VD#{fecha}"), ScanIndexForward=False, **extra)
        ventas += r["Items"]
        inicio = r.get("LastEvaluatedKey")
        if not inicio:
            break
    for v in ventas:
        v.pop("pk", None); v.pop("sk", None)
        v["anulada"] = bool(v.get("anulada"))
        if v.get("estado") == "pendiente":
            venta = obtener_venta(t, v["venta"]) or {}
            estado = venta.get("estado", "cancelada")
            if estado == "pendiente" and ahora() > int(venta.get("vence", 0)):
                estado = "vencida"
            v["estado"] = estado
            if venta.get("pn_tx"):
                v["canal"] = "celular"
        else:
            v["estado"] = "anulada" if v["anulada"] else "pagada"
    return _a_json({"fecha": fecha, "ventas": ventas})


def _transaccion(t, acciones: list[dict], intentos: int = 3):
    """TransactWriteItems con el cliente de la tabla.

    El cliente de un `boto3.resource` ya convierte tipos de Python (str, int, Decimal, list,
    dict) a atributos de DynamoDB, así que las acciones van con valores normales.
    Si DynamoDB cancela SOLO por conflicto con otra transacción simultánea (p. ej. dos ventas
    que suman al mismo día), se reintenta: una transacción cancelada no aplicó nada.
    """
    from botocore.exceptions import ClientError
    for intento in range(intentos):
        try:
            t.meta.client.transact_write_items(TransactItems=acciones)
            return
        except ClientError as e:
            codigo = e.response["Error"]["Code"]
            motivos = set(_motivos_cancelacion(e)) - {"None"}
            conflicto = codigo == "TransactionConflictException" or (
                codigo == "TransactionCanceledException" and motivos == {"TransactionConflict"})
            if not conflicto or intento == intentos - 1:
                raise
            time.sleep(0.05 * (2 ** intento))


def _motivos_cancelacion(error) -> list[str]:
    return [r.get("Code", "None") for r in error.response.get("CancellationReasons", [])]


def _efectivo_recibido(total: Decimal, recibido, cambio) -> dict:
    """Valida con cuánto pagó el cliente y calcula el cambio aquí (nunca se confía en el navegador).

    `cambio` es opcional: si llega, debe coincidir con recibido − total (detecta un error de
    captura en la pantalla antes de guardar)."""
    if recibido is None:
        if cambio is not None:
            raise ErrorVenta("Falta con cuánto pagó el cliente.")
        return {}
    if isinstance(recibido, bool) or not isinstance(recibido, (int, float, str)):
        raise ErrorVenta("Monto recibido inválido.")
    try:
        rec = dinero(recibido)
    except Exception:
        raise ErrorVenta("Monto recibido inválido.") from None
    if not rec.is_finite():
        raise ErrorVenta("Monto recibido inválido.")
    if rec > MAX_RECIBIDO:
        raise ErrorVenta("El monto recibido no puede pasar de $100,000.")
    if rec < total:
        raise ErrorVenta("Lo que te dieron es menos que el total de la venta.")
    cam = dinero(rec - total)
    if cambio is not None:
        try:
            enviado = dinero(cambio) if not isinstance(cambio, bool) else None
        except Exception:
            enviado = None
        if enviado != cam:
            raise ErrorVenta("El cambio no cuadra con lo recibido. Revisa el monto.")
    return {"recibido": rec, "cambio": cam}


def crear_venta(t, lineas, metodo: str, recibido=None, cambio=None) -> dict:
    """Crea una venta. Efectivo: se aplica de inmediato. CoDi: queda pendiente (sin QR aún)."""
    if metodo not in ("codi", "efectivo"):
        raise ErrorVenta("Método de pago inválido.")
    if metodo != "efectivo" and (recibido is not None or cambio is not None):
        raise ErrorVenta("El monto recibido solo aplica a ventas en efectivo.")
    v = armar_venta(t, lineas)
    if metodo == "efectivo" and any(it.get("prueba") for it in v["items"]):
        raise ErrorVenta("El producto de prueba solo se cobra con CoDi.")
    efectivo = _efectivo_recibido(v["total"], recibido, cambio) if metodo == "efectivo" else {}
    ts = ahora()
    venta = {
        "pk": f"VENTA#{uuid.uuid4().hex}", "sk": "V",
        "numero": _siguiente_numero(t), "items": v["items"], "total": v["total"],
        "costo_total": v["costo_total"], "metodo": metodo, "creada": ts,
        "fecha": fecha_local(ts),
    }
    if metodo == "efectivo":
        venta.update(estado="pagada", pagada_en=ts, ahorro=Decimal("0.00"), **efectivo)
        acciones = [{"Put": {"TableName": t.name, "Item": venta,
                             "ConditionExpression": "attribute_not_exists(pk)"}}]
        acciones += _acciones_aplicar(t, venta, "efectivo", ts)
        _transaccion(t, acciones)
    else:
        venta.update(estado="pendiente", vence=ts + vigencia_qr() + 30)
        _transaccion(t, [{"Put": {"TableName": t.name, "Item": venta,
                                  "ConditionExpression": "attribute_not_exists(pk)"}},
                         {"Put": {"TableName": t.name, "Item": _indice_pendiente(venta)}}])
    return venta


def guardar_qr(t, venta_id: str, qr: dict) -> None:
    """Liga el QR de pey a la venta (REF para el webhook) y guarda la imagen para mostrarla."""
    t.put_item(Item={"pk": f"REF#{qr['id']}", "sk": "R", "venta": venta_id,
                     "ttl": ahora() + 30 * 86400})
    valores = {":id": qr["id"], ":pend": "pendiente"}
    expr = "SET qr_id = :id"
    if qr.get("qrImage"):
        expr += ", qr_imagen = :img"
        valores[":img"] = qr["qrImage"]
    if qr.get("qrString"):
        expr += ", qr_texto = :txt"
        valores[":txt"] = qr["qrString"]
    t.update_item(Key={"pk": f"VENTA#{venta_id}", "sk": "V"}, UpdateExpression=expr,
                  ConditionExpression="estado = :pend", ExpressionAttributeValues=valores)


def guardar_pn(t, venta_id: str, transaction_id: str, vence_pn: int) -> dict | None:
    """Liga un cobro al celular a la venta (REF para el webhook) y extiende su vigencia.

    No recibe ni guarda el teléfono. Regresa la venta actualizada, o None si mientras tanto
    dejó de estar pendiente (p. ej. ya la pagaron por QR): ese caso lo cubre el pago extra.
    """
    from botocore.exceptions import ClientError
    t.put_item(Item={"pk": f"REF#PN#{transaction_id}", "sk": "R", "venta": venta_id,
                     "ttl": ahora() + 30 * 86400})
    try:
        r = t.update_item(
            Key={"pk": f"VENTA#{venta_id}", "sk": "V"},
            UpdateExpression=("SET pn_vence = :pv, vence = if_not_exists(vence, :v), "
                              "pn_tx = list_append(if_not_exists(pn_tx, :vacia), :tx) ADD envios_pn :uno"),
            ConditionExpression="estado = :p",
            ExpressionAttributeValues={":pv": vence_pn, ":v": vence_pn + 30, ":uno": 1, ":p": "pendiente",
                                       ":tx": [transaction_id], ":vacia": []},
            ReturnValues="ALL_NEW")
        venta = r["Attributes"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return None
    if int(venta.get("vence", 0)) < vence_pn + 30:
        # La venta sigue cobrable mientras alguna de sus solicitudes (QR o celular) esté vigente.
        try:
            t.update_item(Key={"pk": f"VENTA#{venta_id}", "sk": "V"}, UpdateExpression="SET vence = :v",
                          ConditionExpression="estado = :p AND vence < :v",
                          ExpressionAttributeValues={":v": vence_pn + 30, ":p": "pendiente"})
            venta["vence"] = vence_pn + 30
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    return venta


def validar_envio_pn(venta: dict) -> None:
    """Solo ventas CoDi pendientes y como máximo MAX_ENVIOS_PN envíos por venta."""
    if venta.get("metodo") != "codi":
        raise ErrorVenta("Solo las ventas con CoDi se pueden cobrar al celular.")
    if venta.get("estado") != "pendiente":
        raise ErrorVenta("Esta venta ya no está esperando pago. Cobra otra vez.")
    if int(venta.get("envios_pn", 0)) >= MAX_ENVIOS_PN:
        raise ErrorVenta(f"Ya se enviaron {MAX_ENVIOS_PN} solicitudes al celular. Muestra el QR o cobra otra vez.")


def venta_por_pn(t, transaction_id: str | None) -> str | None:
    if not transaction_id:
        return None
    item = t.get_item(Key={"pk": f"REF#PN#{transaction_id}", "sk": "R"}).get("Item")
    return item["venta"] if item else None


def marcar_error_qr(t, venta_id: str) -> None:
    """Si pey no generó el QR, la venta no se puede cobrar: se cancela (no toca existencias)."""
    from botocore.exceptions import ClientError
    try:
        t.update_item(Key={"pk": f"VENTA#{venta_id}", "sk": "V"},
                      UpdateExpression="SET estado = :c, motivo = :m",
                      ConditionExpression="estado = :p",
                      ExpressionAttributeValues={":c": "cancelada", ":m": "error_qr", ":p": "pendiente"})
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def obtener_venta(t, venta_id: str) -> dict | None:
    if not venta_id or len(venta_id) > 64:
        return None
    return t.get_item(Key={"pk": f"VENTA#{venta_id}", "sk": "V"}).get("Item")


def vencer_si_toca(t, venta: dict) -> dict:
    """Marca vencida una venta CoDi pendiente cuya vigencia ya pasó (sin tarea programada)."""
    from botocore.exceptions import ClientError
    if venta.get("estado") != "pendiente" or ahora() <= int(venta.get("vence", 0)):
        return venta
    try:
        r = t.update_item(Key={"pk": venta["pk"], "sk": "V"}, UpdateExpression="SET estado = :v",
                          ConditionExpression="estado = :p",
                          ExpressionAttributeValues={":v": "vencida", ":p": "pendiente"},
                          ReturnValues="ALL_NEW")
        return r["Attributes"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return t.get_item(Key={"pk": venta["pk"], "sk": "V"})["Item"]


def cancelar_venta(t, venta_id: str) -> dict:
    from botocore.exceptions import ClientError
    try:
        r = t.update_item(Key={"pk": f"VENTA#{venta_id}", "sk": "V"},
                          UpdateExpression="SET estado = :c, motivo = :m",
                          ConditionExpression="estado IN (:p, :v)",
                          ExpressionAttributeValues={":c": "cancelada", ":m": "tendero",
                                                     ":p": "pendiente", ":v": "vencida"},
                          ReturnValues="ALL_NEW")
        return r["Attributes"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise ErrorVenta("Esa venta ya no se puede cancelar.") from None


def anular_venta(t, venta_id: str) -> dict:
    """Deshace una venta en efectivo recién hecha (botón "Deshacer").

    Solo efectivo y dentro de MINUTOS_ANULAR desde que se cobró. En UNA transacción: la venta
    pasa a "anulada", regresan las existencias y se restan los totales del día.
    """
    from botocore.exceptions import ClientError
    venta = obtener_venta(t, venta_id)
    if venta is None:
        raise ErrorVenta("Venta no encontrada.")
    if venta.get("metodo") != "efectivo":
        raise ErrorVenta("Solo se pueden deshacer ventas en efectivo.")
    if venta.get("estado") == "anulada":
        raise ErrorVenta("Esa venta ya se deshizo.")
    if venta.get("estado") != "pagada":
        raise ErrorVenta("Esa venta ya no se puede deshacer.")
    ts = ahora()
    limite = int(venta.get("pagada_en", venta["creada"])) + MINUTOS_ANULAR * 60
    if ts > limite:
        raise ErrorVenta(f"Ya pasaron más de {MINUTOS_ANULAR} minutos: esa venta ya no se puede deshacer.")
    acciones = [{"Update": {
        "TableName": t.name, "Key": {"pk": venta["pk"], "sk": "V"},
        "UpdateExpression": "SET estado = :a, anulada_en = :ts",
        "ConditionExpression": "estado = :p AND metodo = :e AND :ts <= :lim",
        "ExpressionAttributeValues": {":a": "anulada", ":ts": ts, ":p": "pagada",
                                      ":e": "efectivo", ":lim": limite},
    }}] + _acciones_aplicar(t, venta, "efectivo", ts, signo=-1)
    try:
        _transaccion(t, acciones)
    except ClientError as e:
        if e.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        raise ErrorVenta("Esa venta ya no se puede deshacer.") from None
    return obtener_venta(t, venta_id)


def margen(venta: dict) -> dict:
    """Ganancia de la venta y cuánto quedaría si se hubiera cobrado con tarjeta."""
    ganancia = dinero(Decimal(venta["total"]) - Decimal(venta["costo_total"]))
    comision = costo_tarjeta(venta["total"])
    return {"ganancia": ganancia, "comision_tarjeta": comision,
            "ganancia_con_tarjeta": dinero(ganancia - comision)}


def vista_venta(venta: dict) -> dict:
    base = {
        "id": venta["pk"].split("#", 1)[1], "numero": venta["numero"], "estado": venta["estado"],
        "metodo": venta["metodo"], "total": venta["total"], "items": venta["items"],
        "creada": venta["creada"], "vence": venta.get("vence"), "concepto": concepto(venta["numero"]),
        "qr_imagen": venta.get("qr_imagen") if venta["estado"] == "pendiente" else None,
        "qr_texto": venta.get("qr_texto") if venta["estado"] == "pendiente" else None,
        "pn_vence": venta.get("pn_vence"), "envios_pn": venta.get("envios_pn", 0),
    }
    if "recibido" in venta:
        base["recibido"] = venta["recibido"]
        base["cambio"] = venta.get("cambio", Decimal("0"))
    if venta["estado"] in ("pagada", "revisar_monto") or venta.get("pagos_extra"):
        base["monto_pagado"] = venta.get("monto_pagado", venta["total"] if venta["estado"] == "pagada" else None)
        base["pagos_extra"] = venta.get("pagos_extra", 0)
    base.update(margen(venta))
    return _a_json(base)


# ---------------------------------------------------------------- pagos (webhook)

def venta_por_qr(t, qr_id: str | None) -> str | None:
    if not qr_id:
        return None
    item = t.get_item(Key={"pk": f"REF#{qr_id}", "sk": "R"}).get("Item")
    return item["venta"] if item else None


def registrar_pago_codi(t, venta_id: str | None, pago: dict) -> str:
    """Aplica un aviso de pago de pey. Regresa:
    "aplicado", "duplicado", "revisar_monto", "pago_extra" o "huerfano".
    """
    from botocore.exceptions import ClientError
    ts = ahora()
    tx = pago["transaction_id"]
    registro = {"pk": f"PAGO#{tx}", "sk": "P", "monto": pago.get("monto"), "ts": ts,
                "venta": venta_id or "-", "evento": pago.get("evento")}
    put_pago = {"Put": {"TableName": t.name, "Item": registro,
                        "ConditionExpression": "attribute_not_exists(pk)"}}
    venta = obtener_venta(t, venta_id) if venta_id else None

    if venta is None:
        try:
            _transaccion(t, [put_pago])
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return "duplicado"
            raise
        return "huerfano"

    monto = pago.get("monto")
    clave = {"pk": venta["pk"], "sk": "V"}

    if venta["estado"] in ESTADOS_COBRABLES and (monto is None or monto != venta["total"]):
        acciones = [put_pago, {"Update": {
            "TableName": t.name, "Key": clave,
            "UpdateExpression": "SET estado = :r, monto_pagado = :m, pagada_en = :ts, transaction_id = :tx",
            "ConditionExpression": "estado IN (:p, :v)",
            "ExpressionAttributeValues": {":r": "revisar_monto", ":m": monto, ":ts": ts, ":tx": tx,
                                          ":p": "pendiente", ":v": "vencida"},
        }}, _alerta_dia(t, venta["fecha"])]
        resultado = "revisar_monto"
    elif venta["estado"] in ESTADOS_COBRABLES:
        acciones = [put_pago, {"Update": {
            "TableName": t.name, "Key": clave,
            "UpdateExpression": ("SET estado = :pag, monto_pagado = :m, pagada_en = :ts, "
                                 "transaction_id = :tx, ahorro = :aho"),
            "ConditionExpression": "estado IN (:p, :v)",
            "ExpressionAttributeValues": {":pag": "pagada", ":m": venta["total"], ":ts": ts,
                                          ":tx": tx, ":aho": costo_tarjeta(venta["total"]),
                                          ":p": "pendiente", ":v": "vencida"},
        }}] + _acciones_aplicar(t, venta, "codi", ts,
                                canal="celular" if tx in (venta.get("pn_tx") or []) else None)
        resultado = "aplicado"
    else:
        return _pago_extra(t, put_pago, venta)

    try:
        _transaccion(t, acciones)
        return resultado
    except ClientError as e:
        if e.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        motivos = _motivos_cancelacion(e)
        if motivos and motivos[0] == "ConditionalCheckFailed":
            return "duplicado"
        if len(motivos) > 1 and motivos[1] == "ConditionalCheckFailed":
            # La venta cambió de estado mientras tanto (otro pago llegó primero): pago extra.
            return _pago_extra(t, put_pago, obtener_venta(t, venta_id))
        raise  # otro problema (p. ej. se borró un producto): que pey reintente y quede en el log


VERIFICAR_TRAS = 20      # s sin aviso de pago antes de preguntarle a Pey
VERIFICAR_CADA = 15      # s entre consultas de la misma venta
VERIFICAR_HASTA = 600    # s después de vencida que todavía se consulta


def toca_verificar(venta: dict, ts: int | None = None) -> bool:
    """¿Conviene preguntarle a Pey por esta venta CoDi? Solo si sigue esperando pago."""
    ts = ahora() if ts is None else ts
    if venta.get("metodo") != "codi" or venta.get("estado") not in ESTADOS_COBRABLES:
        return False
    if not (venta.get("qr_id") or venta.get("pn_tx")):
        return False
    if ts - int(venta.get("creada", ts)) < VERIFICAR_TRAS:
        return False
    if venta.get("estado") == "vencida" and ts - int(venta.get("vence", ts)) > VERIFICAR_HASTA:
        return False
    return ts - int(venta.get("verificada_en", 0)) >= VERIFICAR_CADA


def verificar_con_pey(t, venta: dict, cliente) -> str | None:
    """Respaldo del webhook: consulta a Pey los cobros de la venta y aplica lo pagado.

    Usa registrar_pago_codi, así que valen las mismas garantías (una sola vez por transacción,
    monto distinto -> revisar_monto). Reserva la consulta con una condición para que dos
    pestañas no consulten a la vez. Regresa el resultado del último pago aplicado o None."""
    from botocore.exceptions import ClientError
    import pey_client
    ts = ahora()
    try:
        t.update_item(Key={"pk": venta["pk"], "sk": "V"}, UpdateExpression="SET verificada_en = :ts",
                      ConditionExpression="(attribute_not_exists(verificada_en) OR verificada_en <= :antes) AND estado IN (:p, :v)",
                      ExpressionAttributeValues={":ts": ts, ":antes": ts - VERIFICAR_CADA,
                                                 ":p": "pendiente", ":v": "vencida"})
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return None
    venta_id = venta["pk"].split("#", 1)[1]
    pagos = []
    if venta.get("qr_id"):
        pagos += [pey_client.pago_desde_consulta(x, "qr", venta["qr_id"]) for x in cliente.pagos_qr(venta["qr_id"])]
    for tx_id in venta.get("pn_tx") or []:
        pagos.append(pey_client.pago_desde_consulta(cliente.transaccion(tx_id), "pn"))
    resultado = None
    for pago in filter(None, pagos):
        resultado = registrar_pago_codi(t, venta_id, pago)
    return resultado


def _alerta_dia(t, fecha: str) -> dict:
    return {"Update": {"TableName": t.name, "Key": {"pk": "DIA", "sk": fecha},
                       "UpdateExpression": "ADD alertas :uno",
                       "ExpressionAttributeValues": {":uno": 1}}}


def _pago_extra(t, put_pago: dict, venta: dict) -> str:
    """Llegó dinero para una venta ya pagada o cancelada: se registra y se avisa, no se aplica."""
    from botocore.exceptions import ClientError
    try:
        _transaccion(t, [put_pago, {"Update": {
            "TableName": t.name, "Key": {"pk": venta["pk"], "sk": "V"},
            "UpdateExpression": "ADD pagos_extra :uno",
            "ExpressionAttributeValues": {":uno": 1},
        }}, _alerta_dia(t, venta["fecha"])])
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException":
            return "duplicado"
        raise
    return "pago_extra"


# ---------------------------------------------------------------- inventario (alta y edición de productos)

def _texto(datos: dict, campo: str, etiqueta: str, largo: int, obligatorio: bool) -> str | None:
    v = datos.get(campo)
    if v is None and not obligatorio:
        return None
    if not isinstance(v, str) or not v.strip():
        raise ErrorVenta(f"Escribe {etiqueta}.")
    v = " ".join(v.split())
    if len(v) > largo:
        raise ErrorVenta(f"{etiqueta[0].upper() + etiqueta[1:]}: máximo {largo} caracteres.")
    return v


def _monto(datos: dict, campo: str, etiqueta: str, minimo_excluido: bool, obligatorio: bool):
    v = datos.get(campo)
    if v is None and not obligatorio:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ErrorVenta(f"Revisa {etiqueta}.")
    try:
        d = dinero(v)
    except Exception:
        raise ErrorVenta(f"Revisa {etiqueta}.") from None
    if not d.is_finite() or d >= Decimal("100000") or d < 0 or (minimo_excluido and d == 0):
        raise ErrorVenta(f"Revisa {etiqueta}: " + ("debe ser mayor a $0." if minimo_excluido else "no puede ser negativo."))
    return d


def _entero(datos: dict, campo: str, etiqueta: str, minimo: int, maximo: int, obligatorio: bool):
    v = datos.get(campo)
    if v is None and not obligatorio:
        return None
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v.strip())
    if isinstance(v, bool) or not isinstance(v, int) or not minimo <= v <= maximo:
        raise ErrorVenta(f"{etiqueta[0].upper() + etiqueta[1:]}: un número entero de {minimo} a {maximo:,}.")
    return v


def _campos_producto(t, datos, nuevo: bool, producto_id: str | None = None) -> dict:
    if not isinstance(datos, dict):
        raise ErrorVenta("Solicitud inválida.")
    c = {
        "nombre": _texto(datos, "nombre", "el nombre del producto", 60, nuevo),
        "precio": _monto(datos, "precio", "el precio de venta", True, nuevo),
        "costo": _monto(datos, "costo", "el costo", False, nuevo),
        "existencia": _entero(datos, "existencia", "existencias", 0, 100000, False),
        "proveedor": _texto(datos, "proveedor", "el proveedor", 60, False),
        "unidades_por_caja": _entero(datos, "unidades_por_caja", "piezas por caja", 1, 1000, False),
        "dias_entre_visitas": _entero(datos, "dias_entre_visitas", "días entre visitas", 1, 60, False),
    }
    if datos.get("servicio") is not None:
        if not isinstance(datos["servicio"], bool):
            raise ErrorVenta("Indica si es un servicio.")
        c["servicio"] = datos["servicio"]
    if datos.get("categoria") is not None:
        cat = limpiar_categoria(datos["categoria"])
        if not cat:
            raise ErrorVenta(f"Escribe la categoría (máximo {LARGO_CATEGORIA} caracteres).")
        # Si ya existe con otras mayúsculas ("bebidas"), se usa la que ya está para no duplicarla.
        for p in productos(t):
            existente = categoria_de(p)
            if existente.lower() == cat.lower():
                cat = existente
                break
        c["categoria"] = cat
    if datos.get("codigo") not in (None, ""):
        c["codigo"] = codigo_barras(datos["codigo"])
        otro = producto_por_codigo(t, c["codigo"])
        if otro and otro["sk"] != producto_id:
            raise ErrorVenta(f"Ese código ya es de {otro['nombre']}.")
    elif datos.get("codigo") == "":
        c["codigo"] = ""
    nombre = c.get("nombre")
    if nombre:
        for p in productos(t):
            if p["sk"] != producto_id and " ".join(p["nombre"].split()).lower() == nombre.lower():
                raise ErrorVenta(f"Ya existe un producto llamado {p['nombre']}.")
    if c.get("servicio"):
        c["existencia"] = 0                       # un servicio no lleva existencias
    return {k: v for k, v in c.items() if v is not None}


def _id_para(nombre: str) -> str:
    import secrets
    import unicodedata
    base = unicodedata.normalize("NFD", nombre.lower())
    base = "".join(ch for ch in base if unicodedata.category(ch) != "Mn")
    base = _re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:40] or "producto"
    return f"{base}-{secrets.token_hex(2)}"


def crear_producto(t, datos) -> dict:
    """Alta de un producto desde la app (p. ej. al escanear un código que no existía)."""
    c = _campos_producto(t, datos, nuevo=True)
    pid = _id_para(c["nombre"])
    item = {"pk": "PROD", "sk": pid, "nombre": c["nombre"], "precio": c["precio"], "costo": c["costo"],
            "existencia": c.get("existencia", 0), "proveedor": c.get("proveedor") or "Sin proveedor",
            "unidades_por_caja": c.get("unidades_por_caja", 1), "dias_entre_visitas": c.get("dias_entre_visitas", 7),
            "orden": 500, "prueba": False, "servicio": bool(c.get("servicio", False)), "categoria": c.get("categoria") or categoria_de({"nombre": c["nombre"]}),
            "ultima_visita": fecha_local()}
    if c.get("codigo"):
        item["codigo"] = c["codigo"]
    t.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
    return vista_producto(item)


def editar_producto(t, producto_id: str, datos) -> dict:
    """Cambia los datos de un producto. Las existencias se fijan al número que cuenta el tendero."""
    from botocore.exceptions import ClientError
    c = _campos_producto(t, datos, nuevo=False, producto_id=producto_id)
    if not c:
        raise ErrorVenta("No hay cambios que guardar.")
    sets, quitar, valores, nombres = [], [], {}, {}
    for i, (k, v) in enumerate(c.items()):
        if k == "codigo" and v == "":
            quitar.append("codigo")
            continue
        nombres[f"#c{i}"] = k
        valores[f":v{i}"] = v
        sets.append(f"#c{i} = :v{i}")
    expr = ("SET " + ", ".join(sets) if sets else "") + (" REMOVE " + ", ".join(quitar) if quitar else "")
    kw = {"Key": {"pk": "PROD", "sk": producto_id}, "UpdateExpression": expr.strip(),
          "ConditionExpression": "attribute_exists(pk)", "ReturnValues": "ALL_NEW"}
    if nombres:
        kw["ExpressionAttributeNames"] = nombres
    if valores:
        kw["ExpressionAttributeValues"] = valores
    try:
        r = t.update_item(**kw)
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise ErrorVenta("Ese producto ya no existe en el catálogo.") from None
    return vista_producto(r["Attributes"])


# ---------------------------------------------------------------- celular como escáner

import re as _re  # noqa: E402

_CODIGO_BARRAS = _re.compile(r"^[0-9A-Za-z-]{4,32}$")
VIGENCIA_VINCULO = 10 * 60          # el código de 6 dígitos sirve 10 minutos
VIGENCIA_SESION = 12 * 3600         # la conexión dura la jornada
SEGUNDOS_CONECTADO = 90             # el celular avisa cada 30 s que sigue ahí


def codigo_barras(valor) -> str:
    texto = valor.strip() if isinstance(valor, str) else ""
    if not _CODIGO_BARRAS.match(texto):
        raise ErrorVenta("Código de barras inválido.")
    return texto


def crear_sesion_escaner(t) -> dict:
    """La computadora pide conectar un celular: sesión nueva + código de 6 dígitos."""
    import secrets
    from botocore.exceptions import ClientError
    ts = ahora()
    sesion = secrets.token_hex(16)
    t.put_item(Item={"pk": f"ESCS#{sesion}", "sk": "S", "creada": ts, "vence": ts + VIGENCIA_SESION,
                     "ttl": ts + VIGENCIA_SESION + 86400})
    for _ in range(8):
        codigo = f"{secrets.randbelow(1_000_000):06d}"
        try:
            t.put_item(Item={"pk": f"VINC#{codigo}", "sk": "V", "sesion": sesion, "vence": ts + VIGENCIA_VINCULO,
                             "ttl": ts + VIGENCIA_VINCULO + 3600},
                       ConditionExpression="attribute_not_exists(pk) OR vence < :ahora",
                       ExpressionAttributeValues={":ahora": ts})
            return {"sesion": sesion, "codigo": codigo, "vence_codigo": ts + VIGENCIA_VINCULO}
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    raise ErrorVenta("No se pudo generar el código. Intenta de nuevo.")


def vincular_escaner(t, codigo) -> str:
    """El celular escribe el código de 6 dígitos: regresa la sesión y la marca conectada."""
    if not isinstance(codigo, str) or not _re.match(r"^\d{6}$", codigo.strip()):
        raise ErrorVenta("Escribe los 6 dígitos que muestra la computadora.")
    item = t.get_item(Key={"pk": f"VINC#{codigo.strip()}", "sk": "V"}).get("Item")
    if not item or int(item.get("vence", 0)) < ahora():
        raise ErrorVenta("Ese código no existe o ya venció. Pide uno nuevo en la computadora.")
    t.delete_item(Key={"pk": f"VINC#{codigo.strip()}", "sk": "V"})   # se usa una sola vez
    sesion = item["sesion"]
    marcar_conectado(t, sesion)
    return sesion


def _sesion_vigente(t, sesion: str) -> dict:
    item = t.get_item(Key={"pk": f"ESCS#{sesion}", "sk": "S"}).get("Item") if sesion else None
    if not item or int(item.get("vence", 0)) < ahora():
        raise ErrorVenta("La conexión con la computadora terminó. Vuelve a conectar.")
    return item


def marcar_conectado(t, sesion: str) -> None:
    _sesion_vigente(t, sesion)
    t.update_item(Key={"pk": f"ESCS#{sesion}", "sk": "S"}, UpdateExpression="SET conectado_en = :ts",
                  ExpressionAttributeValues={":ts": ahora()})


def registrar_lectura(t, sesion: str, codigo) -> dict:
    codigo = codigo_barras(codigo)
    _sesion_vigente(t, sesion)
    import secrets
    ms = int(_reloj() * 1000)
    sk = f"{ms:015d}#{secrets.token_hex(3)}"
    t.put_item(Item={"pk": f"ESC#{sesion}", "sk": sk, "codigo": codigo, "ttl": ahora() + 86400})
    t.update_item(Key={"pk": f"ESCS#{sesion}", "sk": "S"}, UpdateExpression="SET conectado_en = :ts",
                  ExpressionAttributeValues={":ts": ahora()})
    p = producto_por_codigo(t, codigo)
    return {"id": sk, "codigo": codigo, "producto": p["nombre"] if p else None}


def lecturas(t, sesion: str, desde: str | None) -> dict:
    """Lo que la computadora no ha recibido (sk > desde) y si el celular sigue conectado."""
    from boto3.dynamodb.conditions import Key
    item = _sesion_vigente(t, sesion)
    cond = Key("pk").eq(f"ESC#{sesion}")
    if desde:
        cond = cond & Key("sk").gt(str(desde)[:40])
    r = t.query(KeyConditionExpression=cond, Limit=50)
    conectado_en = int(item.get("conectado_en", 0))
    return {"conectado": bool(conectado_en) and ahora() - conectado_en <= SEGUNDOS_CONECTADO,
            "lecturas": [{"id": i["sk"], "codigo": i["codigo"]} for i in r.get("Items", [])]}


def cerrar_sesion_escaner(t, sesion: str) -> None:
    t.update_item(Key={"pk": f"ESCS#{sesion}", "sk": "S"}, UpdateExpression="SET vence = :ts",
                  ConditionExpression="attribute_exists(pk)", ExpressionAttributeValues={":ts": ahora() - 1})


def producto_por_codigo(t, codigo: str) -> dict | None:
    for p in productos(t):
        if p.get("codigo") == codigo:
            return p
    return None


def asignar_codigo(t, producto_id: str, codigo) -> dict:
    """Guarda el código de barras de un producto (al escanear uno que no se conocía)."""
    from botocore.exceptions import ClientError
    codigo = codigo_barras(codigo)
    otro = producto_por_codigo(t, codigo)
    if otro and otro["sk"] != producto_id:
        raise ErrorVenta(f"Ese código ya es de {otro['nombre']}.")
    try:
        r = t.update_item(Key={"pk": "PROD", "sk": producto_id}, UpdateExpression="SET codigo = :c",
                          ConditionExpression="attribute_exists(pk)", ExpressionAttributeValues={":c": codigo},
                          ReturnValues="ALL_NEW")
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise ErrorVenta("Ese producto ya no existe en el catálogo.") from None
    return vista_producto(r["Attributes"])


# ---------------------------------------------------------------- compras (gastos)

def registrar_compra(t, proveedor, lineas, pagado_con="efectivo") -> dict:
    """El repartidor surtió: suben existencias, se actualiza el costo y se registra el gasto.

    pagado_con: "efectivo" (salió de la caja: cuenta en el corte) u "otro" (transferencia, tarjeta…)."""
    if pagado_con not in ("efectivo", "otro"):
        raise ErrorVenta("Indica si pagaste con efectivo de la caja o de otra forma.")
    if not isinstance(proveedor, str) or not proveedor.strip() or len(proveedor) > 60:
        raise ErrorVenta("Indica el proveedor.")
    if not isinstance(lineas, list) or not lineas or len(lineas) > 40:
        raise ErrorVenta("La compra no tiene productos.")
    catalogo = {p["sk"]: p for p in productos(t)}
    ts = ahora()
    fecha = fecha_local(ts)
    items, monto, vistos = [], Decimal("0"), set()
    for linea in lineas:
        pid = linea.get("id") if isinstance(linea, dict) else None
        cant = linea.get("cantidad") if isinstance(linea, dict) else None
        if pid not in catalogo or pid in vistos:
            raise ErrorVenta("Producto inválido o repetido en la compra.")
        if catalogo[pid].get("servicio"):
            raise ErrorVenta("Los servicios no se surten: no llevan existencias.")
        if isinstance(cant, bool) or not isinstance(cant, int) or not 1 <= cant <= 10000:
            raise ErrorVenta("La cantidad debe ser un entero entre 1 y 10,000.")
        costo = linea.get("costo_unitario", catalogo[pid]["costo"])
        try:
            costo = dinero(costo)
        except Exception:
            raise ErrorVenta("Costo inválido.") from None
        if not Decimal("0") < costo < Decimal("100000"):
            raise ErrorVenta("Costo inválido.")
        vistos.add(pid)
        items.append({"id": pid, "nombre": catalogo[pid]["nombre"], "cantidad": cant, "costo": costo})
        monto += costo * cant
    monto = dinero(monto)
    compra = {"pk": "COMPRA", "sk": f"{fecha}#{ts}#{uuid.uuid4().hex[:8]}",
              "proveedor": proveedor.strip(), "items": items, "monto": monto, "ts": ts, "pagado_con": pagado_con}
    acciones = [{"Put": {"TableName": t.name, "Item": compra}}]
    for it in items:
        acciones.append({"Update": {
            "TableName": t.name, "Key": {"pk": "PROD", "sk": it["id"]},
            "UpdateExpression": "ADD existencia :c SET costo = :costo, ultima_visita = :f",
            "ConditionExpression": "attribute_exists(pk)",
            "ExpressionAttributeValues": {":c": it["cantidad"], ":costo": it["costo"], ":f": fecha},
        }})
    acciones.append({"Update": {
        "TableName": t.name, "Key": {"pk": "DIA", "sk": fecha},
        "UpdateExpression": "ADD compras :m" + (", compras_efectivo :m" if pagado_con == "efectivo" else ""),
        "ExpressionAttributeValues": {":m": monto},
    }})
    if len(acciones) > 100:
        raise ErrorVenta("Demasiados productos en una sola compra.")
    _transaccion(t, acciones)
    return _a_json({"proveedor": compra["proveedor"], "monto": monto, "items": items, "fecha": fecha,
                    "pagado_con": pagado_con})


# ---------------------------------------------------------------- corte de caja

MAX_CAJA = Decimal("1000000")


def _monto_caja(valor, etiqueta: str) -> Decimal:
    if isinstance(valor, bool) or not isinstance(valor, (int, float, str)):
        raise ErrorVenta(f"Escribe {etiqueta}.")
    try:
        d = dinero(valor)
    except Exception:
        raise ErrorVenta(f"Revisa {etiqueta}.") from None
    if not d.is_finite() or d < 0 or d > MAX_CAJA:
        raise ErrorVenta(f"Revisa {etiqueta}: de $0 a $1,000,000.")
    return d


def _cortes_del_dia(t, fecha: str) -> list[dict]:
    from boto3.dynamodb.conditions import Key
    r = t.query(KeyConditionExpression=Key("pk").eq("CORTE") & Key("sk").begins_with(f"{fecha}#"))
    return r.get("Items", [])


def _fondo_sugerido(t) -> Decimal:
    from boto3.dynamodb.conditions import Key
    r = t.query(KeyConditionExpression=Key("pk").eq("CORTE"), ScanIndexForward=False, Limit=1)
    items = r.get("Items", [])
    return Decimal(items[0]["fondo"]) if items else Decimal("0")


def _vista_corte(c: dict) -> dict:
    return _a_json({k: c.get(k) for k in ("fecha", "ts", "fondo", "ventas_efectivo", "compras_efectivo",
                                         "esperado", "contado", "diferencia", "resultado")})


def datos_corte(t, fecha: str | None = None) -> dict:
    """Lo que debería haber en la caja hoy (sin el fondo) y los cortes ya hechos."""
    fecha = fecha or fecha_local()
    dia = t.get_item(Key={"pk": "DIA", "sk": fecha}).get("Item", {})
    return _a_json({
        "fecha": fecha,
        "ventas_efectivo": dinero(dia.get("ventas_efectivo", 0)),
        "compras_efectivo": dinero(dia.get("compras_efectivo", 0)),
        "ventas_codi": dinero(dia.get("ventas_codi", 0)),     # está en el banco, no en la caja
        "simulado": bool(dia.get("simulado", False)),
        "fondo_sugerido": _fondo_sugerido(t),
        "cortes": [_vista_corte(c) for c in _cortes_del_dia(t, fecha)],
    })


def cortes_rango(t, hasta: str | None = None, dias: int = 1) -> dict:
    """Para exportar a CSV: por día, los totales de caja, lo cobrado con CoDi y los cortes hechos.

    Solo lectura. `dias` va de 1 (el día) a 7 (la semana que termina en `hasta`, contándolo).
    """
    from boto3.dynamodb.conditions import Key
    if dias not in (1, 7):
        raise ErrorVenta("Solo se puede exportar un día o una semana.")
    h = date.fromisoformat(hasta or fecha_local())
    desde = (h - timedelta(days=dias - 1)).isoformat()
    hasta = h.isoformat()

    def todo(**kw):
        items, r = [], t.query(**kw)
        items += r.get("Items", [])
        while "LastEvaluatedKey" in r:
            r = t.query(ExclusiveStartKey=r["LastEvaluatedKey"], **kw)
            items += r.get("Items", [])
        return items

    por_dia = {i["sk"]: i for i in todo(KeyConditionExpression=Key("pk").eq("DIA") & Key("sk").between(desde, hasta))}
    cortes = todo(KeyConditionExpression=Key("pk").eq("CORTE") & Key("sk").between(f"{desde}#", f"{hasta}#~"))
    salida = []
    for k in range(dias):
        f = (h - timedelta(days=dias - 1 - k)).isoformat()
        dia = por_dia.get(f, {})
        salida.append({
            "fecha": f,
            "ventas_efectivo": dinero(dia.get("ventas_efectivo", 0)),
            "compras_efectivo": dinero(dia.get("compras_efectivo", 0)),
            "ventas_codi": dinero(dia.get("ventas_codi", 0)),
            "simulado": bool(dia.get("simulado", False)),
            "cortes": [_vista_corte(c) for c in sorted(cortes, key=lambda c: c["sk"]) if c["fecha"] == f],
        })
    return _a_json({"desde": desde, "hasta": hasta, "dias": salida})


def crear_corte(t, fondo, contado) -> dict:
    """Corte de caja de hoy: esperado = fondo + ventas en efectivo − compras pagadas con efectivo.

    Las ventas en efectivo ya vienen netas (el cambio no entra a la caja) y sin las ventas deshechas.
    """
    import secrets
    fondo = _monto_caja(fondo, "con cuánto abriste la caja")
    contado = _monto_caja(contado, "cuánto dinero hay en la caja")
    ts = ahora()
    fecha = fecha_local(ts)
    dia = t.get_item(Key={"pk": "DIA", "sk": fecha}).get("Item", {})
    ventas = dinero(dia.get("ventas_efectivo", 0))
    compras = dinero(dia.get("compras_efectivo", 0))
    esperado = dinero(fondo + ventas - compras)
    diferencia = dinero(contado - esperado)
    resultado = "cuadra" if diferencia == 0 else ("sobran" if diferencia > 0 else "faltan")
    corte = {"pk": "CORTE", "sk": f"{fecha}#{ts:012d}#{secrets.token_hex(3)}", "fecha": fecha, "ts": ts,
             "fondo": fondo, "ventas_efectivo": ventas, "compras_efectivo": compras, "esperado": esperado,
             "contado": contado, "diferencia": diferencia, "resultado": resultado}
    t.put_item(Item=corte)
    return _vista_corte(corte)


# ---------------------------------------------------------------- catálogo en línea (enlace público)

CLAVE_CATALOGO = {"pk": "CONFIG", "sk": "CATALOGO"}


def estado_catalogo(t) -> dict:
    """Para el tendero: si el enlace está prendido y su token."""
    c = t.get_item(Key=CLAVE_CATALOGO).get("Item") or {}
    activo = bool(c.get("activo")) and bool(c.get("token"))
    return {"activo": activo, "token": c.get("token") if activo else None}


def cambiar_catalogo(t, activo, nuevo=False) -> dict:
    """Prende o apaga el enlace. `nuevo` cambia el token: el enlace anterior deja de servir."""
    import secrets
    if not isinstance(activo, bool) or not isinstance(nuevo, bool):
        raise ErrorVenta("Solicitud inválida.")
    actual = t.get_item(Key=CLAVE_CATALOGO).get("Item") or {}
    token = actual.get("token")
    if activo and (nuevo or not token):
        token = secrets.token_urlsafe(18)
    item = {**CLAVE_CATALOGO, "activo": activo, "ts": ahora()}
    if token:
        item["token"] = token
    t.put_item(Item=item)
    return estado_catalogo(t)


def catalogo_publico(t, token: str) -> list[dict] | None:
    """Solo lectura. None si el enlace no existe o está apagado.

    Sale solo nombre, precio, categoría y si hay o no (nunca costo, existencia exacta,
    proveedor, código ni productos de prueba o servicios).
    """
    import hmac
    c = t.get_item(Key=CLAVE_CATALOGO).get("Item") or {}
    real = c.get("token")
    if not (c.get("activo") and real and isinstance(token, str)
            and hmac.compare_digest(token.encode(), str(real).encode())):
        return None
    return _a_json([{"id": p["sk"], "nombre": p["nombre"], "precio": p["precio"], "categoria": categoria_de(p),
                     "disponible": Decimal(str(p.get("existencia", 0))) > 0}
                    for p in productos(t) if not p.get("prueba") and not p.get("servicio")])


# ---------------------------------------------------------------- resurtido

def _unidades_por_dia(t, pid: str, desde: str, hasta: str) -> dict[str, int]:
    from boto3.dynamodb.conditions import Key
    r = t.query(KeyConditionExpression=Key("pk").eq(f"UD#{pid}") & Key("sk").between(desde, hasta))
    return {i["sk"]: int(i.get("unidades", 0)) for i in r.get("Items", [])}


def modelo_demanda(t, pid: str, hoy: str):
    """Pronóstico del producto (ver pronostico.py): promedio reciente con día de la semana y quincena."""
    import pronostico
    h = date.fromisoformat(hoy)
    datos = _unidades_por_dia(t, pid, (h - timedelta(days=pronostico.LARGO)).isoformat(),
                              (h - timedelta(days=1)).isoformat())
    return pronostico.ajustar(datos, h, ventana_dias())


def demanda_diaria(t, pid: str, hoy: str) -> tuple[Decimal, int]:
    """Venta diaria base (sin efecto de semana ni quincena) y días usados. Sin historial: (0, 0)."""
    m = modelo_demanda(t, pid, hoy)
    return Decimal(str(round(m.base, 4))), m.dias_usados


def plan_resurtido(t, hoy: str | None = None) -> dict:
    """Revisión periódica (el repartidor pasa cada R días) con nivel objetivo:

        d          = demanda diaria promedio
        proyectada = max(0, existencia − d × días hasta la visita)   # lo que quedará cuando llegue
        objetivo   = d × (R + colchón)          # alcanzar hasta la visita siguiente + seguridad
        pedido     = max(0, objetivo − proyectada), redondeado a cajas completas
        riesgo     = la existencia no alcanza hasta la próxima visita + colchón
    """
    hoy = hoy or fecha_local()
    h = date.fromisoformat(hoy)
    colchon = colchon_dias()
    lista = []
    for p in productos(t):
        if p.get("prueba") or p.get("servicio"):
            continue
        m = modelo_demanda(t, p["sk"], hoy)
        d, dias_usados = Decimal(str(round(m.base, 4))), m.dias_usados
        r = int(p.get("dias_entre_visitas", 7))
        existencia = int(p.get("existencia", 0))
        if p.get("ultima_visita"):
            proxima = date.fromisoformat(p["ultima_visita"]) + timedelta(days=r)
            dias_hasta = max(0, (proxima - h).days)
        else:
            dias_hasta = r
        upc = max(1, int(p.get("unidades_por_caja", 1)))
        llegada = h + timedelta(days=dias_hasta)
        # Lo que se venderá de hoy a la visita, y de la visita a la siguiente + colchón,
        # sumando el pronóstico de cada día (sábados y quincenas pesan más si así vende el negocio).
        antes = Decimal(str(round(m.suma(h, dias_hasta), 4)))
        proyectada = max(Decimal("0"), Decimal(existencia) - antes)
        objetivo = Decimal(str(round(m.suma(llegada, r + colchon), 4)))
        faltan = max(Decimal("0"), objetivo - proyectada)
        cajas = math.ceil(faltan / upc) if faltan > 0 else 0
        alc = m.alcanza(existencia, h)
        cobertura = Decimal(str(round(alc, 4))) if alc is not None else None
        riesgo = d > 0 and Decimal(existencia) < Decimal(str(round(m.suma(h, dias_hasta + colchon), 4)))
        import pronostico
        quincena_cerca = m.f_quincena >= 1 + pronostico.NOTABLE and any(
            pronostico.es_quincena(llegada + timedelta(days=i)) for i in range(r + colchon))
        lista.append(_a_json({
            "id": p["sk"], "nombre": p["nombre"], "proveedor": p.get("proveedor"),
            "existencia": existencia, "demanda_diaria": d.quantize(Decimal("0.1")),
            "dias_historial": dias_usados,
            "alcanza_dias": cobertura.quantize(Decimal("0.1")) if cobertura is not None else None,
            "dias_hasta_visita": dias_hasta, "dias_entre_visitas": r,
            "quedaran_en_visita": proyectada.quantize(Decimal("1")),
            "unidades_por_caja": upc, "cajas_sugeridas": cajas,
            "unidades_sugeridas": cajas * upc, "costo": p["costo"],
            "costo_estimado": dinero(Decimal(p["costo"]) * cajas * upc), "riesgo": riesgo,
            "ajustes": m.ajustes(), "quincena_cerca": quincena_cerca,
        }))
    lista.sort(key=lambda x: (not x["riesgo"], x["proveedor"] or "", x["nombre"]))
    return {"fecha": hoy, "colchon_dias": colchon, "ventana_dias": ventana_dias(), "productos": lista,
            "simulado": _ventana_con_simulados(t, h)}


def _ventana_con_simulados(t, h: date) -> bool:
    """¿Algún día de la ventana del pronóstico viene del historial de ejemplo?"""
    from boto3.dynamodb.conditions import Key
    desde = (h - timedelta(days=ventana_dias())).isoformat()
    ayer = (h - timedelta(days=1)).isoformat()
    r = t.query(KeyConditionExpression=Key("pk").eq("DIA") & Key("sk").between(desde, ayer))
    return any(bool(i.get("simulado", False)) for i in r.get("Items", []))


def alertas_para(t, ids: list[str], hoy: str | None = None) -> list[dict]:
    """Resurtido en riesgo solo para los productos de una venta (para mostrar al cobrar)."""
    plan = plan_resurtido(t, hoy)["productos"]
    return [{"nombre": p["nombre"], "cajas_sugeridas": p["cajas_sugeridas"],
             "unidades_sugeridas": p["unidades_sugeridas"], "alcanza_dias": p["alcanza_dias"],
             "dias_hasta_visita": p["dias_hasta_visita"]}
            for p in plan if p["riesgo"] and p["id"] in ids]


# ---------------------------------------------------------------- resumen

def resumen(t, fecha: str | None = None) -> dict:
    from boto3.dynamodb.conditions import Key
    fecha = fecha or fecha_local()
    f = date.fromisoformat(fecha)
    inicio_semana = f - timedelta(days=6)                    # últimos 7 días, contando el consultado
    inicio_mes = f.replace(day=1)
    desde = min(f - timedelta(days=7), inicio_mes).isoformat()
    dias, inicio = {}, None
    while True:
        kw = {"KeyConditionExpression": Key("pk").eq("DIA") & Key("sk").between(desde, fecha)}
        if inicio:
            kw["ExclusiveStartKey"] = inicio
        r = t.query(**kw)
        dias.update({i["sk"]: i for i in r.get("Items", [])})
        inicio = r.get("LastEvaluatedKey")
        if not inicio:
            break
    dia = dias.get(fecha, {})

    def n(item, campo):
        return Decimal(item.get(campo, 0))

    def acumulado(desde_d: date) -> dict:
        tramo = [it for k, it in dias.items() if desde_d.isoformat() <= k <= fecha]
        return {
            "desde": desde_d.isoformat(),
            "ganancia": dinero(sum((n(it, "ingresos") - n(it, "costo_vendido") for it in tramo), Decimal("0"))),
            "ahorro_comisiones": dinero(sum((n(it, "ahorro_comisiones") for it in tramo), Decimal("0"))),
            "ventas_codi": dinero(sum((n(it, "ventas_codi") for it in tramo), Decimal("0"))),
            "simulado": any(bool(it.get("simulado", False)) for it in tramo),
        }

    # Promedio de los 7 días anteriores (sin contar el día consultado) que tienen registro.
    previos = [dias[d] for d in ((f - timedelta(days=k)).isoformat() for k in range(1, 8)) if d in dias]
    promedio = None
    if previos:
        promedio = {
            "dias": len(previos),
            "ganancia": dinero(sum((n(it, "ingresos") - n(it, "costo_vendido") for it in previos), Decimal("0"))
                               / len(previos)),
            "ingresos": dinero(sum((n(it, "ingresos") for it in previos), Decimal("0")) / len(previos)),
            "simulado": any(bool(it.get("simulado", False)) for it in previos),
        }

    ingresos, costo = n(dia, "ingresos"), n(dia, "costo_vendido")
    codi = n(dia, "ventas_codi")
    serie = []
    for k in range(6, -1, -1):
        dd = (f - timedelta(days=k)).isoformat()
        it = dias.get(dd, {})
        serie.append({"fecha": dd, "ingresos": dinero(n(it, "ingresos")),
                      "ganancia": dinero(n(it, "ingresos") - n(it, "costo_vendido")),
                      "simulado": bool(it.get("simulado", False))})

    top, hubo_prueba = [], False
    for p in productos(t):
        it = t.get_item(Key={"pk": f"UD#{p['sk']}", "sk": fecha}).get("Item")
        if p.get("prueba"):
            # No entra en «Lo que más se vendió», pero se avisa que sí hubo ventas (de prueba).
            hubo_prueba = hubo_prueba or bool(it and int(it.get("unidades", 0)) > 0)
            continue
        if it and int(it.get("unidades", 0)) > 0:
            u = int(it["unidades"])
            # Ganancia guardada al momento de cada venta (con el costo de ese momento).
            g = it.get("ganancia")
            if g is None:
                g = (Decimal(p["precio"]) - Decimal(p["costo"])) * u
            top.append({"nombre": p["nombre"], "unidades": u, "ganancia": dinero(g)})
    top.sort(key=lambda x: -x["unidades"])

    return _a_json({
        "fecha": fecha,
        "ingresos": dinero(ingresos),
        "costo_vendido": dinero(costo),
        "ganancia_bruta": dinero(ingresos - costo),
        "compras": dinero(n(dia, "compras")),
        "flujo_caja": dinero(ingresos - n(dia, "compras")),
        "ventas_codi": dinero(codi),
        "ventas_efectivo": dinero(n(dia, "ventas_efectivo")),
        "num_ventas": int(n(dia, "num_ventas")),
        "porcentaje_codi": round(float(codi / ingresos * 100), 1) if ingresos > 0 else 0.0,
        "ahorro_comisiones": dinero(n(dia, "ahorro_comisiones")),
        "alertas": int(n(dia, "alertas")),
        "simulado": bool(dia.get("simulado", False)),
        "serie": serie,
        "acumulado": {"semana": acumulado(inicio_semana), "mes": acumulado(inicio_mes)},
        "promedio_7d": promedio,
        "top": top[:5],
        "solo_prueba": not top and hubo_prueba,
        "comision_referencia": float(comision_tarjeta() * 100),
        "iva": float(iva() * 100),
    })
