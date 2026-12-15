"""scripts/sembrar_datos.py: se puede correr cada mañana y solo rellena los días que faltan hasta ayer."""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "scripts"))

import sembrar_datos  # noqa: E402

CATALOGO = json.loads((RAIZ / "scripts" / "catalogo_ejemplo.json").read_text(encoding="utf-8"))["productos"]


def dias(t):
    from boto3.dynamodb.conditions import Key
    return {i["sk"]: i for i in t.query(KeyConditionExpression=Key("pk").eq("DIA"))["Items"]}


def test_llena_42_dias_hasta_ayer_y_nunca_hoy(aws):
    t, hoy = aws["tabla"], date(2026, 12, 15)
    r = sembrar_datos.rellenar(t, CATALOGO, hoy)
    d = dias(t)
    assert r["escritos"] == 42 and r["saltados"] == 0
    assert max(d) == "2026-12-14" and min(d) == (hoy - timedelta(days=42)).isoformat()
    assert "2026-12-15" not in d and all(x["simulado"] for x in d.values())


def test_cada_manana_solo_agrega_el_dia_que_falta(aws):
    t = aws["tabla"]
    sembrar_datos.rellenar(t, CATALOGO, date(2026, 12, 15))
    antes = dias(t)
    for k, dia in enumerate((16, 17, 18, 19), start=1):
        r = sembrar_datos.rellenar(t, CATALOGO, date(2026, 12, dia))
        assert r == {"productos": 0, "escritos": 1, "saltados": 41, "renombrados": 0}
        assert max(dias(t)) == f"2026-12-{dia - 1}"
    despues = dias(t)
    assert all(despues[f] == v for f, v in antes.items())          # lo ya escrito no cambia
    # Correrlo dos veces el mismo día no escribe nada.
    assert sembrar_datos.rellenar(t, CATALOGO, date(2026, 12, 19))["escritos"] == 0


def test_no_toca_dias_con_ventas_reales(aws):
    t = aws["tabla"]
    real = {"pk": "DIA", "sk": "2026-12-14", "ingresos": 44, "ventas_efectivo": 44, "num_ventas": 2}
    t.put_item(Item=real)
    t.put_item(Item={"pk": "UD#coca600", "sk": "2026-12-14", "unidades": 2})
    r = sembrar_datos.rellenar(t, CATALOGO, date(2026, 12, 15))
    assert r["escritos"] == 41 and r["saltados"] == 1
    assert t.get_item(Key={"pk": "DIA", "sk": "2026-12-14"})["Item"] == real
    assert t.get_item(Key={"pk": "UD#coca600", "sk": "2026-12-14"})["Item"]["unidades"] == 2
    assert "simulado" not in t.get_item(Key={"pk": "UD#coca600", "sk": "2026-12-14"})["Item"]


def test_no_reescribe_productos_que_ya_existen(aws):
    t = aws["tabla"]
    t.update_item(Key={"pk": "PROD", "sk": "coca600"}, UpdateExpression="SET precio = :p",
                  ExpressionAttributeValues={":p": 25})
    sembrar_datos.rellenar(t, CATALOGO, date(2026, 12, 15))
    assert t.get_item(Key={"pk": "PROD", "sk": "coca600"})["Item"]["precio"] == 25


def prod(t, pid):
    return t.get_item(Key={"pk": "PROD", "sk": pid})["Item"]


def test_catalogo_de_ejemplo_trae_el_nombre_nuevo_de_prueba():
    p = next(x for x in CATALOGO if x.get("prueba"))
    assert p["nombre"] == "Cobro de prueba · $0.01"
    assert p["descripcion"] == "Comprueba que CoDi funciona con tu banco"
    assert "Prueba CoDi" not in (RAIZ / "README.md").read_text(encoding="utf-8")


def test_tienda_existente_solo_renombra_el_producto_de_prueba_viejo(aws):
    import tienda
    t, hoy = aws["tabla"], date(2026, 12, 15)
    viejo = dict(next(x for x in CATALOGO if x.get("prueba")), nombre="Prueba CoDi ($0.01)", existencia=7)
    viejo.pop("descripcion")
    tienda.guardar_producto(t, viejo)
    coca = dict(next(x for x in CATALOGO if x["id"] == "coca600"), nombre="Coca mía", precio=23)
    tienda.guardar_producto(t, coca)
    r = sembrar_datos.rellenar(t, CATALOGO, hoy)
    p = prod(t, "prueba")
    assert r["renombrados"] == 1
    assert p["nombre"] == "Cobro de prueba · $0.01" and p["descripcion"] == "Comprueba que CoDi funciona con tu banco"
    assert p["existencia"] == 7                                         # nada más cambia
    assert prod(t, "coca600")["nombre"] == "Coca mía"                   # otros productos no se tocan
    assert sembrar_datos.rellenar(t, CATALOGO, hoy)["renombrados"] == 0  # la segunda vez no hace nada


def test_respeta_un_nombre_que_puso_el_tendero(aws):
    import tienda
    t = aws["tabla"]
    tienda.guardar_producto(t, dict(next(x for x in CATALOGO if x.get("prueba")), nombre="Mi prueba"))
    assert sembrar_datos.rellenar(t, CATALOGO, date(2026, 12, 15))["renombrados"] == 0
    assert prod(t, "prueba")["nombre"] == "Mi prueba"


def test_la_tarjeta_muestra_la_descripcion():
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    assert 'p.descripcion || "Comprueba que CoDi funciona con tu banco"' in src
    assert "Para probar el cobro con CoDi" not in src
