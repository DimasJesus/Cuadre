"""Servidor HTTP falso de pey y ayudantes para armar eventos de API Gateway."""
import base64
import hashlib
import hmac
import io
import json
import time
import urllib.error

from conftest import CLAVE, FAKE_PEY_SECRET


class _Resp:
    def __init__(self, data: dict):
        self._b = json.dumps(data).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakePey:
    """Opener de urllib que responde como pey (/codi/qr) y guarda cada petición."""

    def __init__(self, falla: int | None = None):
        self.peticiones = []
        self.falla = falla
        self.n = 0
        self.pagados = {}  # {qr_id o transaction_id: [{"id": tx, "amount": monto}]}

    def __call__(self, req, timeout=None):
        datos = json.loads(req.data or b"{}")
        self.peticiones.append({"url": req.full_url, "headers": dict(req.header_items()), "datos": datos})
        if self.falla:
            raise urllib.error.HTTPError(req.full_url, self.falla, "error", {},
                                         io.BytesIO(b'{"error":{"type":"INTERNAL","message":"falla"}}'))
        if req.get_method() == "GET":
            # Consulta de estado: lo que la prueba haya marcado como pagado en self.pagados.
            if "/transaction/codi/qr/" in req.full_url:
                qr = req.full_url.rsplit("/", 1)[1]
                return _Resp({"items": [dict(x, status="PAID") for x in self.pagados.get(qr, [])],
                              "nextToken": None})
            tx = req.full_url.rsplit("/", 1)[1]
            if tx in self.pagados:
                return _Resp(dict(self.pagados[tx][0], status="PAID"))
            return _Resp({"id": tx, "status": "PENDING", "amount": 1})
        self.n += 1
        if req.full_url.endswith("/codi/pn"):
            return _Resp({"transactionId": f"PN{self.n:04d}", "codiId": f"CODI{self.n:04d}"})
        return _Resp({"id": f"QR{self.n:04d}", "qrString": "codi-qr-texto",
                      "qrImage": base64.b64encode(b"png-falso").decode()})


def evento(metodo: str, recurso: str, cuerpo=None, params=None, query=None, clave: str | None = CLAVE):
    headers = {"Content-Type": "application/json"}
    if clave is not None:
        headers["X-Cuadre-Clave"] = clave
    return {"httpMethod": metodo, "resource": recurso, "path": recurso, "headers": headers,
            "pathParameters": params, "queryStringParameters": query,
            "body": json.dumps(cuerpo) if cuerpo is not None else None, "isBase64Encoded": False}


def evento_webhook(payload: dict, secreto: str = FAKE_PEY_SECRET, ts: int | None = None):
    cuerpo = json.dumps(payload).encode()
    llave = base64.b64decode(secreto.removeprefix("whsec_"))
    ts = int(time.time()) if ts is None else ts
    firma = base64.b64encode(hmac.new(llave, f"msg_1.{ts}.".encode() + cuerpo, hashlib.sha256).digest()).decode()
    return {"httpMethod": "POST", "resource": "/webhook/pey", "path": "/webhook/pey",
            "headers": {"webhook-id": "msg_1", "webhook-timestamp": str(ts), "webhook-signature": f"v1,{firma}"},
            "body": cuerpo.decode(), "isBase64Encoded": False}


def aviso_qr(qr_id: str, monto, tx: str = "TX1", venta: str | None = None):
    meta = {"clabe": "0000", "bankCode": "40012"}
    if venta:
        meta["externalMetadata"] = {"venta": venta, "origen": "cuadre"}
    return {"type": "codi.qr.payment_received", "transactionId": tx, "codiQrId": qr_id,
            "amount": monto, "datePaid": "2026-12-06T18:01:00Z", "metadata": meta, "concept": "x"}


def aviso_pn(transaction_id: str, monto, venta: str | None = None):
    """Aviso codi.pn.payment_received (campos según la documentación de pey)."""
    meta = {"clabe": "0000", "bankCode": "40012", "phoneNumber": "5512345678"}
    if venta:
        meta["externalMetadata"] = {"venta": venta, "origen": "cuadre"}
    return {"type": "codi.pn.payment_received", "transactionId": transaction_id, "amount": monto,
            "datePaid": "2026-12-06T18:02:00Z", "metadata": meta, "concept": "x", "numRef": "1"}


def cuerpo(resp: dict) -> dict:
    return json.loads(resp["body"])
