"""Pruebas de lo nuevo del mostrador: cambio en efectivo, deshacer, acumulados del resumen,
categorías y estado de existencias del catálogo."""
from decimal import Decimal

import pytest

import api
import pey_client
import tienda
import webhook
from conftest import AHORA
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


def ud(t, pid, fecha="2026-12-06"):
    return t.get_item(Key={"pk": f"UD#{pid}", "sk": fecha}).get("Item", {})


def vender_efectivo(items, **extra):
    return api.handler(evento("POST", "/api/ventas", {"items": items, "metodo": "efectivo", **extra}), None)


def anular(venta_id):
    return api.handler(evento("POST", "/api/ventas/{id}/anular", params={"id": venta_id}), None)


# ------------------------------------------------------------ efectivo con cambio

def test_efectivo_con_recibido_guarda_cambio_calculado_en_el_servidor(aws):
    r = vender_efectivo([{"id": "coca600", "cantidad": 2}], recibido=100)
    assert r["statusCode"] == 201, r["body"]
    v = cuerpo(r)
    assert v["total"] == 44 and v["recibido"] == 100 and v["cambio"] == 56
    guardada = tienda.obtener_venta(aws["tabla"], v["id"])
    assert guardada["recibido"] == Decimal("100.00") and guardada["cambio"] == Decimal("56.00")


def test_efectivo_exacto_y_cambio_enviado_que_cuadra(aws):
    v = cuerpo(vender_efectivo([{"id": "papas45", "cantidad": 1}], recibido=19, cambio=0))
    assert v["cambio"] == 0
    v = cuerpo(vender_efectivo([{"id": "papas45", "cantidad": 1}], recibido="50.00", cambio=31))
    assert v["cambio"] == 31


def test_efectivo_sin_recibido_sigue_funcionando_igual(aws):
    v = cuerpo(vender_efectivo([{"id": "coca600", "cantidad": 1}]))
    assert v["estado"] == "pagada" and "recibido" not in v and "cambio" not in v


@pytest.mark.parametrize("extra, mensaje", [
    ({"recibido": 20}, "menos que el total"),
    ({"recibido": 100000.01}, "100,000"),
    ({"recibido": True}, "inválido"),
    ({"recibido": "abc"}, "inválido"),
    ({"recibido": [50]}, "inválido"),
    ({"recibido": "NaN"}, "inválido"),
    ({"recibido": "Infinity"}, "inválido"),
    ({"recibido": 50, "cambio": 10}, "no cuadra"),
    ({"cambio": 5}, "Falta con cuánto"),
])
def test_recibido_invalido_no_toca_nada(aws, extra, mensaje):
    r = vender_efectivo([{"id": "coca600", "cantidad": 1}], **extra)
    assert r["statusCode"] == 400
    assert mensaje in cuerpo(r)["error"]
    t = aws["tabla"]
    assert existencia(t, "coca600") == 20 and dia(t) == {}


def test_recibido_no_aplica_a_codi(pey, aws):
    r = api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 1}],
                                                   "metodo": "codi", "recibido": 50}), None)
    assert r["statusCode"] == 400 and pey.peticiones == []


# ------------------------------------------------------------ deshacer (anular)

def test_deshacer_efectivo_revierte_existencias_y_totales_en_una_transaccion(aws):
    t = aws["tabla"]
    vender_efectivo([{"id": "papas45", "cantidad": 1}])          # otra venta que debe quedarse
    v = cuerpo(vender_efectivo([{"id": "coca600", "cantidad": 2}, {"id": "papas45", "cantidad": 3}],
                               recibido=200))
    assert existencia(t, "coca600") == 18 and existencia(t, "papas45") == 46
    aws["reloj"]["t"] += 4 * 60
    r = anular(v["id"])
    assert r["statusCode"] == 200, r["body"]
    assert cuerpo(r)["estado"] == "anulada"
    assert existencia(t, "coca600") == 20 and existencia(t, "papas45") == 49
    d = dia(t)
    assert d["ingresos"] == Decimal("19") and d["ventas_efectivo"] == Decimal("19")
    assert d["costo_vendido"] == Decimal("15.2") and d["num_ventas"] == 1
    assert int(ud(t, "coca600")["unidades"]) == 0 and int(ud(t, "papas45")["unidades"]) == 1
    assert ud(t, "papas45")["ganancia"] == Decimal("3.8")
    res = cuerpo(api.handler(evento("GET", "/api/resumen", query={"fecha": "2026-12-06"}), None))
    assert res["ganancia_bruta"] == 3.8 and [x["nombre"] for x in res["top"]] == ["Papas sal 45 g"]


def test_no_se_deshace_dos_veces(aws):
    v = cuerpo(vender_efectivo([{"id": "coca600", "cantidad": 1}]))
    assert anular(v["id"])["statusCode"] == 200
    r = anular(v["id"])
    assert r["statusCode"] == 400 and "ya se deshizo" in cuerpo(r)["error"]
    assert existencia(aws["tabla"], "coca600") == 20


def test_despues_de_cinco_minutos_ya_no_se_deshace(aws):
    v = cuerpo(vender_efectivo([{"id": "coca600", "cantidad": 1}]))
    aws["reloj"]["t"] += 5 * 60 + 1
    r = anular(v["id"])
    assert r["statusCode"] == 400 and "5 minutos" in cuerpo(r)["error"]
    assert existencia(aws["tabla"], "coca600") == 19
    assert tienda.obtener_venta(aws["tabla"], v["id"])["estado"] == "pagada"


def test_solo_efectivo_se_deshace(pey, aws):
    r = api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 1}],
                                                   "metodo": "codi"}), None)
    v = cuerpo(r)
    assert anular(v["id"])["statusCode"] == 400
    webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None)
    r = anular(v["id"])
    assert r["statusCode"] == 400 and "efectivo" in cuerpo(r)["error"]
    assert existencia(aws["tabla"], "coca600") == 19


def test_deshacer_venta_inexistente(aws):
    assert anular("f" * 32)["statusCode"] == 404
    assert anular("no-es-id")["statusCode"] == 404


def test_si_la_venta_cambio_mientras_tanto_no_se_aplica_nada(aws, monkeypatch):
    """La condición de la transacción protege aunque la lectura previa diga 'pagada'."""
    t = aws["tabla"]
    v = cuerpo(vender_efectivo([{"id": "coca600", "cantidad": 1}]))
    real = tienda.obtener_venta(t, v["id"])
    t.update_item(Key={"pk": f"VENTA#{v['id']}", "sk": "V"}, UpdateExpression="SET estado = :a",
                  ExpressionAttributeValues={":a": "anulada"})
    monkeypatch.setattr(tienda, "obtener_venta", lambda tt, vid: real)
    with pytest.raises(tienda.ErrorVenta, match="ya no se puede"):
        tienda.anular_venta(t, v["id"])
    assert existencia(t, "coca600") == 19


# ------------------------------------------------------------ resumen: semana, mes y promedio

def _dia_guardado(t, fecha, ingresos, costo, ahorro, simulado=False, codi=0):
    t.put_item(Item={"pk": "DIA", "sk": fecha, "ingresos": Decimal(str(ingresos)),
                     "costo_vendido": Decimal(str(costo)), "ahorro_comisiones": Decimal(str(ahorro)),
                     "ventas_codi": Decimal(str(codi)), "num_ventas": 1, **({"simulado": True} if simulado else {})})


def test_resumen_trae_acumulados_de_semana_y_mes(aws):
    t = aws["tabla"]
    # El reloj es domingo 6 dic 2026: los últimos 7 días empiezan el 30 nov (mes anterior).
    _dia_guardado(t, "2026-11-29", 1000, 800, 5)        # domingo anterior: fuera de semana y de mes
    _dia_guardado(t, "2026-11-30", 500, 400, 2)         # semana sí, mes no
    _dia_guardado(t, "2026-12-01", 300, 200, 1.5, simulado=True)
    _dia_guardado(t, "2026-12-05", 200, 150, 1)
    _dia_guardado(t, "2026-12-06", 100, 80, 0.5)
    r = cuerpo(api.handler(evento("GET", "/api/resumen", query={"fecha": "2026-12-06"}), None))
    sem, mes = r["acumulado"]["semana"], r["acumulado"]["mes"]
    assert sem["desde"] == "2026-11-30" and sem["ganancia"] == 270 and sem["ahorro_comisiones"] == 5
    assert mes["desde"] == "2026-12-01" and mes["ganancia"] == 170 and mes["ahorro_comisiones"] == 3
    assert sem["simulado"] is True and mes["simulado"] is True
    # Promedio de los 7 días anteriores con registro (29 nov … 5 dic): 200, 100, 100, 50.
    assert r["promedio_7d"] == {"dias": 4, "ganancia": 112.5, "ingresos": 500, "simulado": True}
    # Lo de antes no cambia.
    assert r["ganancia_bruta"] == 20 and len(r["serie"]) == 7


def test_mes_solo_con_ventas_reales_no_se_marca_simulado(aws):
    t = aws["tabla"]
    api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 2}],
                                               "metodo": "efectivo"}), None)
    r = cuerpo(api.handler(evento("GET", "/api/resumen"), None))
    assert r["acumulado"]["mes"] == {"desde": "2026-12-01", "ganancia": 5.5, "ahorro_comisiones": 0,
                                     "ventas_codi": 0, "simulado": False}
    assert r["promedio_7d"] is None
    assert t is not None


def test_ahorro_del_mes_suma_los_cobros_codi(pey, aws):
    api.handler(evento("POST", "/api/ventas", {"items": [{"id": "coca600", "cantidad": 1}],
                                               "metodo": "codi"}), None)
    webhook.handler(evento_webhook(aviso_qr("QR0001", 22.0)), None)
    r = cuerpo(api.handler(evento("GET", "/api/resumen"), None))
    assert r["acumulado"]["mes"]["ahorro_comisiones"] == 1.02
    assert r["acumulado"]["semana"]["ventas_codi"] == 22


# ------------------------------------------------------------ catálogo: categoría y existencias

def test_catalogo_trae_categoria_vendidos_hoy_y_cuanto_alcanza(aws):
    t = aws["tabla"]
    for k in range(1, 4):  # 10 Cocas diarias los últimos 3 días completos
        t.put_item(Item={"pk": "UD#coca600", "sk": f"2026-12-0{6 - k}", "unidades": 10})
    vender_efectivo([{"id": "coca600", "cantidad": 2}])
    d = cuerpo(api.handler(evento("GET", "/api/productos"), None))
    coca = d["productos"][0]
    assert coca["categoria"] == "Bebidas" and coca["vendidos_hoy"] == 2
    assert coca["existencia"] == 18 and coca["alcanza_dias"] == 1.8
    papas = d["productos"][1]
    assert papas["categoria"] == "Botanas" and papas["vendidos_hoy"] == 0 and papas["alcanza_dias"] is None


@pytest.mark.parametrize("nombre, guardada, esperada", [
    ("Bolsa de hielo 5 kg", None, "Hielo"),
    ("Pan blanco grande", None, "Pan"),
    ("Leche entera 1 L", None, "Lácteos"),
    ("Atún en lata", None, "Abarrotes"),
    ("Agua natural 1 L", None, "Bebidas"),
    ("Producto raro", "Pan", "Pan"),
    ("Martillo", "Ferretería", "Ferretería"),
    ("Coca-Cola 600 ml", "   ", "Bebidas"),
])
def test_categoria_guardada_o_deducida(nombre, guardada, esperada):
    p = {"nombre": nombre}
    if guardada:
        p["categoria"] = guardada
    assert tienda.categoria_de(p) == esperada


def test_categoria_valida_se_guarda(aws):
    t = aws["tabla"]
    tienda.guardar_producto(t, {"id": "x1", "nombre": "Chicles", "precio": 2, "costo": 1, "categoria": "Botanas"})
    tienda.guardar_producto(t, {"id": "x2", "nombre": "Cosa", "precio": 2, "costo": 1, "categoria": "x" * 31})
    tienda.guardar_producto(t, {"id": "x3", "nombre": "Clavos", "precio": 2, "costo": 1, "categoria": "Ferretería"})
    assert t.get_item(Key={"pk": "PROD", "sk": "x1"})["Item"]["categoria"] == "Botanas"
    assert "categoria" not in t.get_item(Key={"pk": "PROD", "sk": "x2"})["Item"]
    assert t.get_item(Key={"pk": "PROD", "sk": "x3"})["Item"]["categoria"] == "Ferretería"


def test_surtir_avisa_si_el_pronostico_usa_dias_simulados(aws):
    t = aws["tabla"]
    assert cuerpo(api.handler(evento("GET", "/api/surtir"), None))["simulado"] is False
    _dia_guardado(t, "2026-12-03", 100, 80, 0, simulado=True)
    assert cuerpo(api.handler(evento("GET", "/api/surtir"), None))["simulado"] is True
    _dia_guardado(t, "2026-11-01", 100, 80, 0, simulado=True)  # fuera de la ventana: no cuenta
    t.delete_item(Key={"pk": "DIA", "sk": "2026-12-03"})
    assert cuerpo(api.handler(evento("GET", "/api/surtir"), None))["simulado"] is False


# ------------------------------------------------------------ página

def test_csp_permite_fuentes_incrustadas_y_nada_externo(aws):
    r = api.handler(evento("GET", "/", clave=None), None)
    csp = r["headers"]["Content-Security-Policy"]
    assert "font-src data:" in csp and "default-src 'none'" in csp
    assert "http" not in csp
    cuerpo_html = r["body"]
    assert len(cuerpo_html.encode()) <= 250 * 1024
    for externo in ("https://", "http://", "@import", "<link "):
        # Única excepción: el enlace de texto a la tarifa no existe; no debe haber recursos externos.
        assert externo not in cuerpo_html.replace("http://www.w3.org/2000/svg", "").replace("\"https://wa.me/?text=\"", "")


@pytest.mark.parametrize("nombre, numero, esperado", [
    ("Abarrotes La Esquina", 4, "Venta 4 Abarrotes"),
    ("Abarrotes La Esquina", 12345, "Venta 12345"),
    ("La Esquina", 4, "Venta 4 La Esquina"),
    ("Miscelánea Lupita", 123, "Venta 123"),
    ("Tienda Don Pepe", 7, "Venta 7 Tienda Don"),
    ("", 9, "Venta 9"),
])
def test_concepto_en_el_banco_sin_palabras_cortadas(monkeypatch, nombre, numero, esperado):
    monkeypatch.setenv("COMERCIO_NOMBRE", nombre)
    c = tienda.concepto(numero)
    assert c == esperado and len(c) <= 19


def test_reloj_de_estas_pruebas(aws):
    assert tienda.ahora() == AHORA
