"""Todo lo que habla con pey (CoDi) vive aquí. Para cambiar de proveedor, cambia este módulo.

API: https://api.pey.mx  (docs: https://docs.pey.mx, OpenAPI: https://docs.pey.mx/openapi.json)
- POST /codi/pn  -> cobro push al celular (200: transactionId, codiId)
- POST /codi/qr  -> QR CoDi (201: id, qrString, qrImage)
Webhooks (firmados con Standard Webhooks, ver signature.py):
- codi.pn.payment_received / codi.qr.payment_received
  La metadata del aviso trae datos bancarios del pagador (clabe, bankCode, trackingKey...)
  y NUESTRA metadata va dentro de metadata.externalMetadata. No se guarda ni se loguea.

Solo usa la librería estándar (urllib): no hay dependencias que empaquetar.
"""
import json
import re
import urllib.error
import urllib.request
from decimal import Decimal

BASE_URL = "https://api.pey.mx"
EXPIRACION_MINIMA = 360  # segundos; mínimo y valor por defecto de pey
LARGO_MAX_CONCEPTO = 40  # el QR acepta máximo 40 caracteres; usamos lo mismo en push
EVENTO_PN = "codi.pn.payment_received"
EVENTO_QR = "codi.qr.payment_received"
EVENTOS_PAGO = {EVENTO_PN: "pn", EVENTO_QR: "qr"}
_ID_PEY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_TELEFONO = re.compile(r"^[0-9]{10}$")
_NUM_REF = re.compile(r"^[0-9]{1,7}$")


class PeyError(Exception):
    """Error al llamar a pey. Nunca incluye la API key ni el teléfono."""

    def __init__(self, mensaje: str, status: int | None = None, tipo: str | None = None,
                 request_id: str | None = None):
        super().__init__(mensaje)
        self.status = status
        self.tipo = tipo
        self.request_id = request_id


def telefono_valido(telefono: str) -> bool:
    return bool(_TELEFONO.match(telefono or ""))


def normalizar_telefono(texto) -> str | None:
    """Celular a 10 dígitos para CoDi, o None si no es válido.

    Deja solo dígitos ("+52 55-1234 5678" -> "525512345678"); si quedan 12 que empiezan
    con "52", o 13 que empiezan con "521", se queda con los últimos 10.
    """
    if not isinstance(texto, (str, int)) or isinstance(texto, bool):
        return None
    digitos = re.sub(r"\D", "", str(texto))
    if (len(digitos) == 12 and digitos.startswith("52")) or (
            len(digitos) == 13 and digitos.startswith("521")):
        digitos = digitos[-10:]
    return digitos if telefono_valido(digitos) else None


def num_ref_para(numero: str) -> str:
    """numRef de pey: 1 a 7 dígitos. Usamos los últimos 7 dígitos del número de venta."""
    digitos = re.sub(r"\D", "", str(numero or ""))[-7:]
    return digitos or "0"


def _validar_comunes(monto: Decimal, expiracion: int, num_ref: str | None, metadata: dict | None):
    if Decimal(monto) <= 0:
        raise ValueError("el monto debe ser mayor a 0")
    if int(expiracion) < EXPIRACION_MINIMA:
        # En QR, 0 = sin vencimiento y se puede pagar varias veces: NUNCA lo permitimos.
        raise ValueError(f"la vigencia mínima es {EXPIRACION_MINIMA} s")
    if num_ref is not None and not _NUM_REF.match(num_ref):
        raise ValueError("numRef debe tener de 1 a 7 dígitos")
    if metadata is not None and len(metadata) > 50:
        raise ValueError("metadata admite máximo 50 pares")


class PeyClient:
    def __init__(self, api_key: str, base_url: str = BASE_URL, timeout: float = 10.0, opener=None):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._open = opener or urllib.request.urlopen  # reemplazable en pruebas

    def _post(self, ruta: str, payload: dict) -> dict:
        return self._llamar("POST", ruta, payload)

    def _get(self, ruta: str) -> dict:
        return self._llamar("GET", ruta)

    def _llamar(self, metodo: str, ruta: str, payload: dict | None = None) -> dict:
        req = urllib.request.Request(
            self._base_url + ruta,
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            method=metodo,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "Cuadre/1.0",
            },
        )
        try:
            with self._open(req, timeout=self._timeout) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            tipo = request_id = None
            mensaje = f"pey respondió {e.code}"
            try:
                err = json.loads(e.read() or b"{}").get("error") or {}
                tipo, request_id = err.get("type"), err.get("requestId")
                if err.get("message"):
                    mensaje = f"{mensaje}: {err['message']}"
            except (ValueError, AttributeError):
                pass
            raise PeyError(mensaje, status=e.code, tipo=tipo, request_id=request_id) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise PeyError(f"no se pudo conectar con pey: {type(e).__name__}") from None

    def cobro_push(self, monto: Decimal, telefono: str, concepto: str, metadata: dict,
                   num_ref: str | None = None, expiracion: int = EXPIRACION_MINIMA) -> dict:
        """Envía la solicitud de cobro CoDi al celular. Regresa {transactionId, codiId}."""
        if not telefono_valido(telefono):
            raise ValueError("el teléfono debe tener 10 dígitos")
        _validar_comunes(monto, expiracion, num_ref, metadata)
        payload = {
            "amount": float(Decimal(monto)),
            "phoneNumber": telefono,
            "concept": concepto[:LARGO_MAX_CONCEPTO],
            "expiration": int(expiracion),
            "metadata": metadata,
        }
        if num_ref:
            payload["numRef"] = num_ref
        r = self._post("/codi/pn", payload)
        if not r.get("transactionId"):
            raise PeyError("pey no regresó transactionId")
        return {"transactionId": r["transactionId"], "codiId": r.get("codiId")}

    def crear_qr(self, monto: Decimal, concepto: str, metadata: dict, num_ref: str | None = None,
                 expiracion: int = 600, generar_imagen: bool = True) -> dict:
        """Crea un QR CoDi CON vigencia. Regresa {id, qrString, qrImage (PNG base64 o None)}."""
        _validar_comunes(monto, expiracion, num_ref, metadata)
        payload = {
            "amount": float(Decimal(monto)),
            "concept": concepto[:LARGO_MAX_CONCEPTO],
            "expiration": int(expiracion),
            "generateImage": bool(generar_imagen),
            "metadata": metadata,
        }
        if num_ref:
            payload["numRef"] = num_ref
        r = self._post("/codi/qr", payload)
        if not r.get("id"):
            raise PeyError("pey no regresó el id del QR")
        return {"id": r["id"], "qrString": r.get("qrString"), "qrImage": r.get("qrImage")}


    # --- Consulta de estado (respaldo por si el webhook no llega) ---

    def pagos_qr(self, qr_id: str) -> list[dict]:
        """Transacciones PAGADAS de un QR CoDi (GET /transaction/codi/qr/{id})."""
        if not _ID_PEY.match(qr_id or ""):
            raise ValueError("id de QR inválido")
        r = self._get(f"/transaction/codi/qr/{qr_id}")
        items = r.get("items") or r.get("transactions") or r.get("data") or []
        return [x for x in items if isinstance(x, dict) and x.get("status") == "PAID"]

    def transaccion(self, tx_id: str) -> dict:
        """Una transacción por id (GET /transaction/{id}); sirve para el cobro al celular."""
        if not _ID_PEY.match(tx_id or ""):
            raise ValueError("id de transacción inválido")
        return self._get(f"/transaction/{tx_id}")


def pago_desde_consulta(tx: dict, tipo: str, codi_qr_id: str | None = None) -> dict | None:
    """Convierte una transacción PAID consultada a Pey al mismo formato que el aviso del webhook.

    El id es el mismo transactionId del webhook, así que PAGO#<id> evita aplicarlo dos veces
    llegue primero el aviso o la consulta."""
    if not isinstance(tx, dict) or tx.get("status") != "PAID" or not tx.get("id"):
        return None
    try:
        monto = Decimal(str(tx.get("amount")))
        monto = monto.quantize(Decimal("0.01")) if monto.is_finite() and monto > 0 else None
    except Exception:
        monto = None
    return {"tipo": tipo, "evento": f"consulta.{tipo}", "transaction_id": str(tx["id"]),
            "codi_qr_id": codi_qr_id, "monto": monto, "fecha_pago": tx.get("datePaid")}


# --- Lectura de webhooks: SOLO extraemos lo necesario ---

def datos_minimos_pago(payload: dict) -> dict | None:
    """Del aviso de pago regresa solo lo que guardamos. None si no es un aviso de pago."""
    if not isinstance(payload, dict) or payload.get("type") not in EVENTOS_PAGO:
        return None
    try:
        monto = Decimal(str(payload.get("amount")))
        monto = monto.quantize(Decimal("0.01")) if monto.is_finite() and monto > 0 else None
    except Exception:
        monto = None  # sin monto confiable: la venta queda en "revisar_monto", nunca "pagada"
    return {
        "tipo": EVENTOS_PAGO[payload["type"]],          # "pn" o "qr"
        "evento": payload["type"],
        "transaction_id": payload.get("transactionId"),
        "codi_qr_id": payload.get("codiQrId"),          # solo en QR
        "monto": monto,
        "fecha_pago": payload.get("datePaid"),
    }


def venta_en_metadata(payload: dict) -> str | None:
    """Nuestra metadata ({"venta": ...}) llega en metadata.externalMetadata."""
    meta = payload.get("metadata") if isinstance(payload, dict) else None
    if not isinstance(meta, dict):
        return None
    externa = meta.get("externalMetadata")
    if isinstance(externa, dict) and externa.get("venta") is not None:
        return str(externa["venta"])
    return None
