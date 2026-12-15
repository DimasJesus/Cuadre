"""Configuración común: AWS simulado con moto (nada real), secretos FALSOS."""
import base64
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "lambda"))

os.environ.update({
    "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
    "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "us-east-2",
    "TABLE_NAME": "cuadre-pruebas", "SSM_PREFIX": "/cuadre",
    "COMERCIO_NOMBRE": "Abarrotes La Esquina", "TITULAR_CUENTA": "TITULAR DE PRUEBA SA",
    "COMISION_TARJETA": "0.0399", "IVA": "0.16", "COLCHON_DIAS": "2",
    "VENTANA_DIAS": "14", "VIGENCIA_QR": "600",
})

FAKE_PEY_SECRET = "whsec_" + base64.b64encode(b"secreto-falso-solo-para-pruebas!").decode()
CLAVE = "clave-de-prueba"
PARAMS = {
    "/cuadre/pey-api-key": "pey_api_key_falsa",
    "/cuadre/pey-webhook-secret": FAKE_PEY_SECRET,
    "/cuadre/clave-tienda": CLAVE,
}

# Domingo 6 dic 2026, 12:00 hora de CDMX (18:00 UTC).
AHORA = 1796580000

CATALOGO = [
    {"id": "coca600", "nombre": "Coca-Cola 600 ml", "precio": 22, "costo": 19.25, "existencia": 20,
     "proveedor": "Coca-Cola", "dias_entre_visitas": 3, "unidades_por_caja": 24, "orden": 1,
     "codigo": "7500000000001", "ultima_visita": "2026-12-05"},
    {"id": "papas45", "nombre": "Papas sal 45 g", "precio": 19, "costo": 15.2, "existencia": 50,
     "proveedor": "Sabritas", "dias_entre_visitas": 7, "unidades_por_caja": 10, "orden": 2,
     "ultima_visita": "2026-12-02"},
    {"id": "prueba", "nombre": "Cobro de prueba · $0.01", "precio": 0.01, "costo": 0, "existencia": 1000,
     "proveedor": "Prueba", "prueba": True, "orden": 99},
]


def crear_tabla(dynamodb):
    return dynamodb.create_table(
        TableName=os.environ["TABLE_NAME"],
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                   {"AttributeName": "sk", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                              {"AttributeName": "sk", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def aws(monkeypatch):
    """DynamoDB + SSM simulados, con catálogo de prueba y reloj fijo."""
    import boto3
    from moto import mock_aws

    import api
    import config
    import tienda
    import webhook

    with mock_aws():
        t = crear_tabla(boto3.resource("dynamodb", region_name="us-east-2"))
        ssm = boto3.client("ssm", region_name="us-east-2")
        for nombre, valor in PARAMS.items():
            ssm.put_parameter(Name=nombre, Value=valor, Type="SecureString")
        config.limpiar_cache()
        tienda.reiniciar()
        api._pey = None
        webhook._secreto = None
        reloj = {"t": AHORA}
        monkeypatch.setattr(tienda, "_reloj", lambda: reloj["t"])
        tt = tienda.tabla()
        for p in CATALOGO:
            tienda.guardar_producto(tt, p)
        yield {"tabla": tt, "reloj": reloj}
        config.limpiar_cache()
        tienda.reiniciar()
