"""Lógica de negocio de Cuadre y acceso a DynamoDB (una sola tabla, pk + sk).

Modelo de datos (pk / sk):
- "PROD"            / <id_producto>  -> catálogo: nombre, precio, costo, existencia, codigo,
                                        proveedor, dias_entre_visitas, ultima_visita,
                                        unidades_por_caja, orden, prueba
- "VENTA#<id>"      / "V"            -> venta: numero, items, total, costo_total, metodo,
                                        estado, creada, vence, fecha, qr_id, ...
- "SEQ"             / "VENTA"        -> contador atómico del número de venta
- "REF#<qr_id>"     / "R"            -> de qué venta es un QR de pey (para el webhook)
- "PAGO#<tx_id>"    / "P"            -> idempotencia: un aviso de pago se aplica UNA vez
- "UD#<id_producto>"/ <AAAA-MM-DD>   -> unidades vendidas por producto y día (pronóstico)
- "DIA"             / <AAAA-MM-DD>   -> totales del día: ingresos, costo_vendido, compras...
- "COMPRA"          / <fecha>#<ts>#<id> -> compras al proveedor (gastos)

Reglas que no se rompen (poka-yoke):
- El total de una venta SIEMPRE se calcula aquí con los precios del catálogo; el navegador
  solo manda qué productos y cuántos.
- Una venta se aplica (baja existencias y suma al día) en UNA transacción de DynamoDB,
  junto con el registro del pago: o pasa todo o no pasa nada.
- El mismo aviso de pago nunca se aplica dos veces (PAGO#<transactionId> condicional).
- Un pago con monto distinto al total NO se aplica: queda "revisar_monto".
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


def comercio() -> str:
    return " ".join(os.environ.get("COMERCIO_NOMBRE", "Mi tienda").split())


LARGO_CONCEPTO_BANCO = 19  # lo que alcanzan a mostrar algunos bancos


def concepto(numero: int) -> str:
    """"{comercio} V{numero}" en máximo 19 caracteres; se recorta el nombre, nunca el número."""
    sufijo = f"V{numero}"
    espacio = LARGO_CONCEPTO_BANCO - len(sufijo) - 1
    nombre = comercio()[:max(0, espacio)].rstrip()
    return f"{nombre} {sufijo}" if nombre else sufijo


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


def vista_producto(p: dict) -> dict:
    return _a_json({
        "id": p["sk"], "nombre": p["nombre"], "precio": p["precio"], "costo": p["costo"],
        "existencia": p.get("existencia", 0), "codigo": p.get("codigo"),
        "proveedor": p.get("proveedor"), "unidades_por_caja": p.get("unidades_por_caja", 1),
        "prueba": bool(p.get("prueba", False)),
    })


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
    if datos.get("codigo"):
        item["codigo"] = str(datos["codigo"])
    if datos.get("ultima_visita"):
        item["ultima_visita"] = datos["ultima_visita"]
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
        items.append({"id": pid, "nombre": p["nombre"], "cantidad": cant,
                      "precio": precio, "costo": costo})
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


def _acciones_aplicar(t, venta: dict, metodo: str, ts: int) -> list[dict]:
    """Acciones de transacción que bajan existencias y suman al día de la venta."""
    nombre = t.name
    fecha = venta["fecha"]
    acciones = []
    for it in venta["items"]:
        acciones.append({"Update": {
            "TableName": nombre, "Key": {"pk": "PROD", "sk": it["id"]},
            "UpdateExpression": "ADD existencia :menos",
            "ConditionExpression": "attribute_exists(pk)",
            "ExpressionAttributeValues": {":menos": -int(it["cantidad"])},
        }})
        acciones.append({"Update": {
            "TableName": nombre, "Key": {"pk": f"UD#{it['id']}", "sk": fecha},
            "UpdateExpression": "ADD unidades :c, ganancia :g",
            "ExpressionAttributeValues": {
                ":c": int(it["cantidad"]),
                ":g": dinero((Decimal(it["precio"]) - Decimal(it["costo"])) * int(it["cantidad"]))},
        }})
    ahorro = costo_tarjeta(venta["total"]) if metodo == "codi" else Decimal("0.00")
    campo = "ventas_codi" if metodo == "codi" else "ventas_efectivo"
    acciones.append({"Update": {
        "TableName": nombre, "Key": {"pk": "DIA", "sk": fecha},
        "UpdateExpression": (f"ADD ingresos :tot, costo_vendido :cos, num_ventas :uno, "
                             f"{campo} :tot, ahorro_comisiones :aho"),
        "ExpressionAttributeValues": {":tot": venta["total"], ":cos": venta["costo_total"],
                                      ":uno": 1, ":aho": ahorro},
    }})
    return acciones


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


def crear_venta(t, lineas, metodo: str) -> dict:
    """Crea una venta. Efectivo: se aplica de inmediato. CoDi: queda pendiente (sin QR aún)."""
    if metodo not in ("codi", "efectivo"):
        raise ErrorVenta("Método de pago inválido.")
    v = armar_venta(t, lineas)
    ts = ahora()
    venta = {
        "pk": f"VENTA#{uuid.uuid4().hex}", "sk": "V",
        "numero": _siguiente_numero(t), "items": v["items"], "total": v["total"],
        "costo_total": v["costo_total"], "metodo": metodo, "creada": ts,
        "fecha": fecha_local(ts),
    }
    if metodo == "efectivo":
        venta.update(estado="pagada", pagada_en=ts, ahorro=Decimal("0.00"))
        acciones = [{"Put": {"TableName": t.name, "Item": venta,
                             "ConditionExpression": "attribute_not_exists(pk)"}}]
        acciones += _acciones_aplicar(t, venta, "efectivo", ts)
        _transaccion(t, acciones)
    else:
        venta.update(estado="pendiente", vence=ts + vigencia_qr() + 30)
        t.put_item(Item=venta, ConditionExpression="attribute_not_exists(pk)")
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
    }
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
        }}] + _acciones_aplicar(t, venta, "codi", ts)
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


# ---------------------------------------------------------------- compras (gastos)

def registrar_compra(t, proveedor, lineas) -> dict:
    """El repartidor surtió: suben existencias, se actualiza el costo y se registra el gasto."""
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
              "proveedor": proveedor.strip(), "items": items, "monto": monto, "ts": ts}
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
        "UpdateExpression": "ADD compras :m", "ExpressionAttributeValues": {":m": monto},
    }})
    if len(acciones) > 100:
        raise ErrorVenta("Demasiados productos en una sola compra.")
    _transaccion(t, acciones)
    return _a_json({"proveedor": compra["proveedor"], "monto": monto, "items": items, "fecha": fecha})


# ---------------------------------------------------------------- resurtido

def _unidades_por_dia(t, pid: str, desde: str, hasta: str) -> dict[str, int]:
    from boto3.dynamodb.conditions import Key
    r = t.query(KeyConditionExpression=Key("pk").eq(f"UD#{pid}") & Key("sk").between(desde, hasta))
    return {i["sk"]: int(i.get("unidades", 0)) for i in r.get("Items", [])}


def demanda_diaria(t, pid: str, hoy: str) -> tuple[Decimal, int]:
    """Promedio de unidades por día en los últimos días COMPLETOS (sin contar hoy).

    Se divide entre los días transcurridos desde el primer registro dentro de la ventana
    (máximo VENTANA_DIAS), para no subestimar en una tienda que apenas empezó.
    Los días sin ventas dentro de ese periodo cuentan como cero.
    Regresa (promedio, días usados). Sin historial: (0, 0).
    """
    h = date.fromisoformat(hoy)
    ayer = h - timedelta(days=1)
    inicio = h - timedelta(days=ventana_dias())
    datos = _unidades_por_dia(t, pid, inicio.isoformat(), ayer.isoformat())
    if not datos:
        return Decimal("0"), 0
    primero = date.fromisoformat(min(datos))
    dias = (ayer - primero).days + 1
    return Decimal(sum(datos.values())) / dias, dias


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
        if p.get("prueba"):
            continue
        d, dias_usados = demanda_diaria(t, p["sk"], hoy)
        r = int(p.get("dias_entre_visitas", 7))
        existencia = int(p.get("existencia", 0))
        if p.get("ultima_visita"):
            proxima = date.fromisoformat(p["ultima_visita"]) + timedelta(days=r)
            dias_hasta = max(0, (proxima - h).days)
        else:
            dias_hasta = r
        upc = max(1, int(p.get("unidades_por_caja", 1)))
        proyectada = max(Decimal("0"), Decimal(existencia) - d * dias_hasta)
        objetivo = d * (r + colchon)
        faltan = max(Decimal("0"), objetivo - proyectada)
        cajas = math.ceil(faltan / upc) if faltan > 0 else 0
        cobertura = (Decimal(existencia) / d) if d > 0 else None
        riesgo = d > 0 and existencia < d * (dias_hasta + colchon)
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
        }))
    lista.sort(key=lambda x: (not x["riesgo"], x["proveedor"] or "", x["nombre"]))
    return {"fecha": hoy, "colchon_dias": colchon, "ventana_dias": ventana_dias(), "productos": lista}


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
    desde = (f - timedelta(days=6)).isoformat()
    r = t.query(KeyConditionExpression=Key("pk").eq("DIA") & Key("sk").between(desde, fecha))
    dias = {i["sk"]: i for i in r.get("Items", [])}
    dia = dias.get(fecha, {})

    def n(item, campo):
        return Decimal(item.get(campo, 0))

    ingresos, costo = n(dia, "ingresos"), n(dia, "costo_vendido")
    codi = n(dia, "ventas_codi")
    serie = []
    for k in range(6, -1, -1):
        dd = (f - timedelta(days=k)).isoformat()
        it = dias.get(dd, {})
        serie.append({"fecha": dd, "ingresos": dinero(n(it, "ingresos")),
                      "ganancia": dinero(n(it, "ingresos") - n(it, "costo_vendido")),
                      "simulado": bool(it.get("simulado", False))})

    top = []
    for p in productos(t):
        if p.get("prueba"):
            continue
        it = t.get_item(Key={"pk": f"UD#{p['sk']}", "sk": fecha}).get("Item")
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
        "top": top[:5],
        "comision_referencia": float(comision_tarjeta() * 100),
        "iva": float(iva() * 100),
    })
