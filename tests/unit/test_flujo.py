"""Pruebas de punta a punta con AWS simulado: venta, QR, webhook, existencias, resumen y surtido."""
from decimal import Decimal

import pytest

import api
import pey_client
import tienda
import webhook
from conftest import AHORA, CLAVE
from fakes import FakePey, aviso_qr, cuerpo, evento, evento_webhook


@pytest.fixture
def pey(aws):
    fake = FakePey()
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=fake))
    return fake


def existencia(t, pid):
    return int(t.get_item(Key={"pk": "PROD", "sk": pid})["Item"]["existencia"])


def dia(t, fecha="2026-12-06"):
    return t.get_item(Key={"pk": "DIA", "sk": fecha}).get("Item", {})


def vender_codi(items):
    r = api.handler(evento("POST", "/api/ventas", {"items": items, "metodo": "codi"}), None)
    assert r["statusCode"] == 201, r["body"]
    return cuerpo(r)


# ------------------------------------------------------------ reloj y fechas

def test_reloj_de_pruebas_es_domingo_6_dic_mediodia_cdmx(aws):
    assert tienda.fecha_local(AHORA) == "2026-12-06"
    assert tienda.fecha_local(AHORA + 12 * 3600) == "2026-12-07"   # medianoche en CDMX
    assert tienda.fecha_local(AHORA + 12 * 3600 - 1) == "2026-12-06"


# ------------------------------------------------------------ autenticación y página

def test_pagina_es_publica_y_escapa_textos(aws, monkeypatch):
    monkeypatch.setenv("COMERCIO_NOMBRE", "Tienda <b>&</b>")
    api._plantilla = None
    r = api.handler(evento("GET", "/", clave=None), None)
    assert r["statusCode"] == 200
    assert "Tienda &lt;b&gt;&amp;&lt;/b&gt;" in r["body"]
    assert "<b>&</b>" not in r["body"]
    assert "TITULAR DE PRUEBA SA" in r["body"]
    assert "{{" not in r["body"]
    assert "Content-Security-Policy" in r["headers"]


@pytest.mark.parametrize("clave", [None, "", "otra", CLAVE + "x"])
def test_api_exige_clave(aws, clave):
    r = api.handler(evento("GET", "/api/productos", clave=clave), None)
    assert r["statusCode"] == 401


def test_catalogo(aws):
    r = api.handler(evento("GET", "/api/productos"), None)
    assert r["statusCode"] == 200
    d = cuerpo(r)
    assert [p["id"] for p in d["productos"]] == ["coca600", "papas45", "prueba"]
    assert d["productos"][0]["precio"] == 22 and d["productos"][0]["costo"] == 19.25


# ------------------------------------------------------------ validaciones (poka-yoke)

@pytest.mark.parametrize("items, metodo", [
    ([], "codi"),
    (None, "codi"),
    ([{"id": "coca600", "cantidad": 0}], "codi"),
    ([{"id": "coca600", "cantidad": 1.5}], "codi"),
    ([{"id": "coca600", "cantidad": True}], "codi"),
    ([{"id": "coca600", "cantidad": 1000}], "codi"),
    ([{"id": "coca600", "cantidad": 600}, {"id": "coca600", "cantidad": 600}], "codi"),
    ([{"id": "no-existe", "cantidad": 1}], "codi"),
    ([{"id": "coca600", "cantidad": 1}], "tarjeta"),
    ([{"id": f"p{i}", "cantidad": 1} for i in range(21)], "codi"),
])
def test_ventas_invalidas_no_tocan_nada(pey, aws, items, metodo):
    r = api.handler(evento("POST", "/api/ventas", {"items": items, "metodo": metodo}), None)
    assert r["statusCode"] == 400
    assert pey.peticiones == []
    assert existencia(aws["tabla"], "coca600") == 20


def test_el_total_sale_del_catalogo_no_del_navegador(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 2, "precio": 0.01}])
    assert v["total"] == 44
    assert pey.peticiones[0]["datos"]["amount"] == 44.0


def test_lineas_repetidas_se_suman(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 1}, {"id": "coca600", "cantidad": 2}])
    assert v["items"] == [{"id": "coca600", "nombre": "Coca-Cola 600 ml", "cantidad": 3,
                           "precio": 22, "costo": 19.25}]
    assert v["total"] == 66


# ------------------------------------------------------------ efectivo

def test_venta_en_efectivo_se_aplica_al_instante(aws):
    r = api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 2}],
                                                   "metodo": "efectivo"}), None)
    assert r["statusCode"] == 201
    v = cuerpo(r)
    assert v["estado"] == "pagada" and v["ganancia"] == 5.5
    t = aws["tabla"]
    assert existencia(t, "coca600") == 18
    d = dia(t)
    assert d["ingresos"] == Decimal("44") and d["ventas_efectivo"] == Decimal("44")
    assert d["ahorro_comisiones"] == Decimal("0") and d["num_ventas"] == 1
    assert int(t.get_item(Key={"pk": "UD#coca600", "sk": "2026-12-06"})["Item"]["unidades"]) == 2


# ------------------------------------------------------------ CoDi de punta a punta

def test_qr_codi_pide_vigencia_metadata_y_concepto_correctos(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    assert v["estado"] == "pendiente" and v["qr_imagen"]
    p = pey.peticiones[0]
    assert p["url"] == "https://api.pey.mx/codi/qr"
    assert p["headers"]["Authorization"] == "Bearer pey_api_key_falsa"
    d = p["datos"]
    assert d["expiration"] == 600              # nunca 0 (se podría pagar varias veces)
    assert d["metadata"] == {"venta": v["id"], "origen": "cuadre"}
    assert d["concept"] == v["concepto"] and len(d["concept"]) <= 19
    assert d["concept"] == f"Venta {v['numero']} Abarrotes"   # número completo, sin palabras cortadas
    assert existencia(aws["tabla"], "coca600") == 20   # no se toca hasta que paguen


def test_pago_codi_marca_pagada_baja_existencias_y_calcula_ahorro(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    r = webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None)
    assert cuerpo(r) == {"ok": True, "resultado": "aplicado"}
    act = cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": v["id"]}), None))
    assert act["estado"] == "pagada"
    # Caso real del tendero: Coca a $22 con costo $19.25 -> gana $2.75.
    # Con tarjeta: 22 × 3.99% × 1.16 = $1.02 de comisión -> le quedan $1.73.
    assert act["ganancia"] == 2.75
    assert act["comision_tarjeta"] == 1.02
    assert act["ganancia_con_tarjeta"] == 1.73
    t = aws["tabla"]
    assert existencia(t, "coca600") == 19
    d = dia(t)
    assert d["ventas_codi"] == Decimal("22") and d["ahorro_comisiones"] == Decimal("1.02")


def test_aviso_repetido_se_aplica_una_sola_vez(pey, aws):
    vender_codi([{"id": "coca600", "cantidad": 1}])
    ev = evento_webhook(aviso_qr("QR0001", 22.0))
    assert cuerpo(webhook.handler(ev, None))["resultado"] == "aplicado"
    assert cuerpo(webhook.handler(ev, None))["resultado"] == "duplicado"
    assert existencia(aws["tabla"], "coca600") == 19
    assert dia(aws["tabla"])["num_ventas"] == 1


def test_segundo_pago_distinto_de_venta_pagada_es_pago_extra(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0, tx="TX1")), None)
    r = webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0, tx="TX2")), None)
    assert cuerpo(r)["resultado"] == "pago_extra"
    assert existencia(aws["tabla"], "coca600") == 19
    act = cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": v["id"]}), None))
    assert act["pagos_extra"] == 1
    assert dia(aws["tabla"])["alertas"] == 1


def test_monto_distinto_no_se_aplica(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    r = webhook.handler(evento_webhook(aviso_qr("QR0001", 0.01)), None)
    assert cuerpo(r)["resultado"] == "revisar_monto"
    act = cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": v["id"]}), None))
    assert act["estado"] == "revisar_monto" and act["monto_pagado"] == 0.01
    assert existencia(aws["tabla"], "coca600") == 20
    assert dia(aws["tabla"]).get("ingresos") is None


def test_firma_invalida_no_toca_nada(pey, aws):
    vender_codi([{"id": "coca600", "cantidad": 1}])
    otro = "whsec_" + __import__("base64").b64encode(b"otro-secreto-que-no-es-el-de-pey").decode()
    r = webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0), secreto=otro), None)
    assert r["statusCode"] == 401
    assert existencia(aws["tabla"], "coca600") == 20


def test_venta_se_encuentra_por_metadata_si_falta_la_referencia(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    aws["tabla"].delete_item(Key={"pk": "REF#QR0001", "sk": "R"})
    r = webhook.handler(evento_webhook(aviso_qr("QR-OTRO", 22.0, venta=v["id"])), None)
    assert cuerpo(r)["resultado"] == "aplicado"


def test_pago_sin_venta_es_huerfano_y_se_registra(pey, aws):
    r = webhook.handler(evento_webhook(aviso_qr("QR-NADA", 5.0, tx="TXH")), None)
    assert cuerpo(r)["resultado"] == "huerfano"
    assert aws["tabla"].get_item(Key={"pk": "PAGO#TXH", "sk": "P"})["Item"]["venta"] == "-"


def test_evento_que_no_es_pago_se_ignora(aws):
    r = webhook.handler(evento_webhook({"type": "otra.cosa"}), None)
    assert cuerpo(r) == {"ok": True, "ignorado": True}


def test_venta_vence_y_aun_asi_acepta_pago_exacto(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    aws["reloj"]["t"] += 631
    act = cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": v["id"]}), None))
    assert act["estado"] == "vencida" and act["qr_imagen"] is None
    r = webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None)
    assert cuerpo(r)["resultado"] == "aplicado"


def test_cancelar_y_luego_pagar_es_pago_extra(pey, aws):
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    r = api.handler(evento("POST", "/api/ventas/{id}/cancelar", params={"id": v["id"]}), None)
    assert cuerpo(r)["estado"] == "cancelada"
    assert cuerpo(webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None))["resultado"] == "pago_extra"
    assert existencia(aws["tabla"], "coca600") == 20
    r = api.handler(evento("POST", "/api/ventas/{id}/cancelar", params={"id": v["id"]}), None)
    assert r["statusCode"] == 400


def test_si_pey_falla_la_venta_se_cancela(aws):
    api._pey = ("pey_api_key_falsa", pey_client.PeyClient("pey_api_key_falsa", opener=FakePey(falla=500)))
    r = api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 1}],
                                                   "metodo": "codi"}), None)
    assert r["statusCode"] == 502
    ventas = [i for i in aws["tabla"].scan()["Items"] if i["pk"].startswith("VENTA#")]
    assert len(ventas) == 1 and ventas[0]["estado"] == "cancelada"


def test_numeros_de_venta_consecutivos(pey, aws):
    a = vender_codi([{"id": "coca600", "cantidad": 1}])
    b = vender_codi([{"id": "coca600", "cantidad": 1}])
    assert b["numero"] == a["numero"] + 1


def test_venta_inexistente_o_id_raro(aws):
    for vid in ["0" * 32, "../../x", "a" * 100]:
        r = api.handler(evento("GET", "/api/ventas/{id}", params={"id": vid}), None)
        assert r["statusCode"] == 404


# ------------------------------------------------------------ resurtido y aviso al cobrar

def sembrar_historial(t, pid, unidades_por_dia, dias, hasta="2026-12-05"):
    from datetime import date, timedelta
    h = date.fromisoformat(hasta)
    for k in range(dias):
        t.put_item(Item={"pk": f"UD#{pid}", "sk": (h - timedelta(days=k)).isoformat(),
                         "unidades": unidades_por_dia})


def test_pedido_sugerido_revision_periodica(aws):
    t = aws["tabla"]
    sembrar_historial(t, "coca600", 18, 14)   # 18 al día, 14 días
    plan = tienda.plan_resurtido(t, "2026-12-06")
    coca = next(p for p in plan["productos"] if p["id"] == "coca600")
    # d = 18, R = 3, colchón = 2 -> objetivo 90. Viene en 2 días: de 20 quedarán max(0, 20 − 36) = 0
    # -> faltan 90 -> 4 cajas de 24 = 96
    assert coca["demanda_diaria"] == 18 and coca["dias_historial"] == 14
    assert coca["quedaran_en_visita"] == 0
    assert coca["cajas_sugeridas"] == 4 and coca["unidades_sugeridas"] == 96
    # Última visita 5 dic + 3 días = 8 dic -> viene en 2 días; 20 piezas alcanzan 1.1 días -> riesgo
    assert coca["dias_hasta_visita"] == 2 and coca["alcanza_dias"] == 1.1 and coca["riesgo"] is True
    assert plan["productos"][0]["id"] == "coca600"              # los de riesgo primero
    assert all(p["id"] != "prueba" for p in plan["productos"])   # el de prueba no se surte


def test_tienda_nueva_no_subestima_la_demanda(aws):
    t = aws["tabla"]
    sembrar_historial(t, "papas45", 8, 3)   # solo 3 días de historia
    p = next(x for x in tienda.plan_resurtido(t, "2026-12-06")["productos"] if x["id"] == "papas45")
    assert p["demanda_diaria"] == 8 and p["dias_historial"] == 3


def test_dias_sin_venta_cuentan_como_cero(aws):
    t = aws["tabla"]
    t.put_item(Item={"pk": "UD#papas45", "sk": "2026-11-26", "unidades": 20})   # hace 10 días
    p = next(x for x in tienda.plan_resurtido(t, "2026-12-06")["productos"] if x["id"] == "papas45")
    assert p["dias_historial"] == 10 and p["demanda_diaria"] == 2


def test_sin_historial_no_hay_riesgo_ni_pedido(aws):
    p = next(x for x in tienda.plan_resurtido(aws["tabla"], "2026-12-06")["productos"] if x["id"] == "papas45")
    assert p["riesgo"] is False and p["cajas_sugeridas"] == 0 and p["alcanza_dias"] is None


def test_al_cobrar_avisa_si_el_producto_no_alcanza(pey, aws):
    sembrar_historial(aws["tabla"], "coca600", 18, 14)
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None)
    act = cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": v["id"]}), None))
    assert act["alertas_resurtido"][0]["nombre"] == "Coca-Cola 600 ml"
    assert act["alertas_resurtido"][0]["cajas_sugeridas"] == 4


# ------------------------------------------------------------ compras

def test_compra_sube_existencias_actualiza_costo_y_registra_gasto(aws):
    r = api.handler(evento("POST", "/api/compras", {"proveedor": "Coca-Cola", "items": [
        {"id": "coca600", "cantidad": 72, "costo_unitario": 19.5}]}), None)
    assert r["statusCode"] == 201
    assert cuerpo(r)["monto"] == 1404
    t = aws["tabla"]
    p = t.get_item(Key={"pk": "PROD", "sk": "coca600"})["Item"]
    assert p["existencia"] == 92 and p["costo"] == Decimal("19.5") and p["ultima_visita"] == "2026-12-06"
    assert dia(t)["compras"] == Decimal("1404")
    plan = tienda.plan_resurtido(t, "2026-12-06")
    assert next(x for x in plan["productos"] if x["id"] == "coca600")["dias_hasta_visita"] == 3


@pytest.mark.parametrize("datos", [
    {"proveedor": "", "items": [{"id": "coca600", "cantidad": 1}]},
    {"proveedor": "X", "items": []},
    {"proveedor": "X", "items": [{"id": "nada", "cantidad": 1}]},
    {"proveedor": "X", "items": [{"id": "coca600", "cantidad": -1}]},
    {"proveedor": "X", "items": [{"id": "coca600", "cantidad": 1, "costo_unitario": 0}]},
    {"proveedor": "X", "items": [{"id": "coca600", "cantidad": 1, "costo_unitario": "abc"}]},
    {"proveedor": "X", "items": [{"id": "coca600", "cantidad": 1}, {"id": "coca600", "cantidad": 1}]},
])
def test_compras_invalidas(aws, datos):
    r = api.handler(evento("POST", "/api/compras", datos), None)
    assert r["statusCode"] == 400
    assert existencia(aws["tabla"], "coca600") == 20


# ------------------------------------------------------------ resumen

def test_resumen_del_dia(pey, aws):
    api.handler(evento("POST", "/api/ventas", {"items": [{"id": "papas45", "cantidad": 2}],
                                               "metodo": "efectivo"}), None)
    vender_codi([{"id": "coca600", "cantidad": 1}])
    webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None)
    api.handler(evento("POST", "/api/compras", {"proveedor": "Sabritas",
                                                "items": [{"id": "papas45", "cantidad": 10}]}), None)
    r = cuerpo(api.handler(evento("GET", "/api/resumen", query={"fecha": "2026-12-06"}), None))
    assert r["ingresos"] == 60 and r["costo_vendido"] == 49.65
    assert r["ganancia_bruta"] == 10.35
    assert r["compras"] == 152 and r["flujo_caja"] == -92
    assert r["ventas_codi"] == 22 and r["ventas_efectivo"] == 38
    assert r["porcentaje_codi"] == 36.7 and r["ahorro_comisiones"] == 1.02
    assert r["num_ventas"] == 2 and r["simulado"] is False
    assert [x["nombre"] for x in r["top"]] == ["Papas sal 45 g", "Coca-Cola 600 ml"]
    assert len(r["serie"]) == 7 and r["serie"][-1]["fecha"] == "2026-12-06"


@pytest.mark.parametrize("fecha", ["hoy", "2026-13-40", "2026-1-1"])
def test_resumen_fecha_invalida(aws, fecha):
    assert api.handler(evento("GET", "/api/resumen", query={"fecha": fecha}), None)["statusCode"] == 400


def test_resumen_sin_datos(aws):
    r = cuerpo(api.handler(evento("GET", "/api/resumen", query={"fecha": "2026-01-01"}), None))
    assert r["ingresos"] == 0 and r["porcentaje_codi"] == 0 and r["top"] == []


def test_ruta_desconocida(aws):
    assert api.handler(evento("GET", "/api/otra"), None)["statusCode"] == 404


def test_carrera_dos_pagos_casi_al_mismo_tiempo(pey, aws, monkeypatch):
    """El segundo aviso leyó la venta como pendiente justo antes de que el primero la pagara."""
    vender_codi([{"id": "coca600", "cantidad": 1}])
    t = aws["tabla"]
    venta_id = tienda.venta_por_qr(t, "QR0001")
    vieja = tienda.obtener_venta(t, venta_id)          # foto "pendiente"
    assert cuerpo(webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0, tx="TX1")), None))["resultado"] == "aplicado"
    real = tienda.obtener_venta
    llamadas = {"n": 0}

    def obtener(tt, vid):
        llamadas["n"] += 1
        return vieja if llamadas["n"] == 1 else real(tt, vid)

    monkeypatch.setattr(tienda, "obtener_venta", obtener)
    assert tienda.registrar_pago_codi(t, venta_id, {"transaction_id": "TX2", "monto": Decimal("22.00"),
                                                    "evento": "codi.qr.payment_received"}) == "pago_extra"
    assert existencia(t, "coca600") == 19      # no se descontó dos veces
    assert dia(t)["num_ventas"] == 1


def test_producto_borrado_no_se_confunde_con_pago_extra(pey, aws):
    vender_codi([{"id": "coca600", "cantidad": 1}])
    aws["tabla"].delete_item(Key={"pk": "PROD", "sk": "coca600"})
    from botocore.exceptions import ClientError
    with pytest.raises(ClientError):
        webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None)
    # Nada quedó a medias: el pago no se registró y pey puede reintentar.
    assert "Item" not in aws["tabla"].get_item(Key={"pk": "PAGO#TX1", "sk": "P"})


def test_pedido_descuenta_lo_que_se_vendera_antes_de_la_visita(aws):
    t = aws["tabla"]
    sembrar_historial(t, "papas45", 5, 14)       # 5 al día; viene el 9 dic (en 3 días); hay 50
    p = next(x for x in tienda.plan_resurtido(t, "2026-12-06")["productos"] if x["id"] == "papas45")
    # quedarán 50 − 15 = 35; objetivo 5 × (7 + 2) = 45 -> faltan 10 -> 1 caja de 10
    assert p["quedaran_en_visita"] == 35 and p["cajas_sugeridas"] == 1 and p["riesgo"] is False


@pytest.mark.parametrize("monto", [None, "NaN", "Infinity", "abc", -5, 0])
def test_aviso_sin_monto_confiable_no_se_aplica(pey, aws, monto):
    v = vender_codi([{"id": "coca600", "cantidad": 1}])
    aviso = aviso_qr("QR0001", 22.0)
    aviso["amount"] = monto
    r = webhook.handler(evento_webhook(aviso), None)
    assert r["statusCode"] == 200 and cuerpo(r)["resultado"] == "revisar_monto"
    act = cuerpo(api.handler(evento("GET", "/api/ventas/{id}", params={"id": v["id"]}), None))
    assert act["estado"] == "revisar_monto"
    assert existencia(aws["tabla"], "coca600") == 20


def test_ganancia_del_top_usa_el_costo_del_momento_de_la_venta(aws):
    api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 2}],
                                               "metodo": "efectivo"}), None)
    api.handler(evento("POST", "/api/compras", {"proveedor": "Coca-Cola", "items": [
        {"id": "coca600", "cantidad": 24, "costo_unitario": 20.5}]}), None)
    r = cuerpo(api.handler(evento("GET", "/api/resumen", query={"fecha": "2026-12-06"}), None))
    assert r["top"][0]["ganancia"] == 5.5 == r["ganancia_bruta"]


def test_titular_con_simbolos_no_rompe_la_pagina(aws, monkeypatch):
    monkeypatch.setenv("TITULAR_CUENTA", 'H&M "SA" </script>\\')
    r = api.handler(evento("GET", "/", clave=None), None)
    linea = next(l for l in r["body"].splitlines() if "var TITULAR" in l)
    assert "</script>" not in linea and "&amp;" not in linea
    import json as _j
    valor = linea.split("=", 1)[1].strip().rstrip(";")
    assert _j.loads(valor) == 'H&M "SA" </script>\\'


def test_conflicto_entre_transacciones_se_reintenta():
    from botocore.exceptions import ClientError

    class Cliente:
        def __init__(self):
            self.n = 0

        def transact_write_items(self, TransactItems):
            self.n += 1
            if self.n < 3:
                raise ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "x"},
                                   "CancellationReasons": [{"Code": "None"}, {"Code": "TransactionConflict"}]},
                                  "TransactWriteItems")

    class Tabla:
        class meta:
            client = Cliente()

    tienda._transaccion(Tabla, [{"Put": {}}])
    assert Tabla.meta.client.n == 3


def test_condicion_fallida_no_se_reintenta():
    from botocore.exceptions import ClientError

    class Cliente:
        n = 0

        def transact_write_items(self, TransactItems):
            Cliente.n += 1
            raise ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "x"},
                               "CancellationReasons": [{"Code": "ConditionalCheckFailed"}]}, "TransactWriteItems")

    class Tabla:
        class meta:
            client = Cliente()

    with pytest.raises(ClientError):
        tienda._transaccion(Tabla, [{"Put": {}}])
    assert Cliente.n == 1
