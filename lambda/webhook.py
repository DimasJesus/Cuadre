"""Lambda del webhook de pey (codi.qr.payment_received / codi.pn.payment_received).

1. Verifica la firma Standard Webhooks; si no es válida responde 401 y no toca nada.
2. Busca la venta por el id del QR (REF#) o, si no, por nuestra metadata {"venta": ...}.
3. Aplica el pago una sola vez (PAGO#<transactionId> condicional en la misma transacción
   que marca la venta pagada, baja existencias y suma al día).
La metadata del aviso trae datos bancarios del pagador: no se guarda ni se loguea.
"""
import json

import config
import pey_client
import tienda
from http_utils import cuerpo_crudo, encabezados, json_resp, log
from signature import InvalidSignature, decode_secret, verify

_secreto = None  # (texto, llave)


def _llave() -> bytes:
    global _secreto
    raw = config.obtener("pey-webhook-secret")["pey-webhook-secret"]
    if _secreto is None or _secreto[0] != raw:
        _secreto = (raw, decode_secret(raw))
    return _secreto[1]


def handler(event, context):
    cuerpo = cuerpo_crudo(event)
    try:
        verify(_llave(), encabezados(event), cuerpo)
    except InvalidSignature as e:
        log(msg="webhook pey rechazado", motivo=str(e))
        return json_resp(401, {"ok": False, "error": "firma inválida"})

    try:
        payload = json.loads(cuerpo or b"{}")
    except json.JSONDecodeError:
        return json_resp(400, {"ok": False, "error": "json inválido"})

    pago = pey_client.datos_minimos_pago(payload)
    tipo = payload.get("type") if isinstance(payload, dict) else None
    if pago is None:
        log(msg="webhook pey ignorado", type=tipo)
        return json_resp(200, {"ok": True, "ignorado": True})
    if not pago["transaction_id"]:
        return json_resp(400, {"ok": False, "error": "falta transactionId"})

    t = tienda.tabla()
    venta_id = (tienda.venta_por_qr(t, pago["codi_qr_id"])
                or (tienda.venta_por_pn(t, pago["transaction_id"]) if pago["tipo"] == "pn" else None)
                or pey_client.venta_en_metadata(payload))
    resultado = tienda.registrar_pago_codi(t, venta_id, pago)
    log(msg="webhook pey", id=pago["transaction_id"], type=tipo, venta=venta_id, resultado=resultado)
    # Con firma válida siempre respondemos 200: el resultado queda registrado en DynamoDB.
    return json_resp(200, {"ok": True, "resultado": resultado})
