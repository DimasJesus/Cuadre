"""Pronóstico con día de la semana y quincena."""
from datetime import date, timedelta

import pronostico as P
import tienda

HOY = date(2026, 12, 7)   # lunes


def historial(dias: int, regla) -> dict[str, int]:
    return {(HOY - timedelta(days=k)).isoformat(): regla(HOY - timedelta(days=k)) for k in range(1, dias + 1)}


def test_es_quincena():
    assert P.es_quincena(date(2026, 12, 15)) and P.es_quincena(date(2026, 12, 17))
    assert P.es_quincena(date(2026, 11, 30)) and P.es_quincena(date(2026, 12, 2))
    assert P.es_quincena(date(2027, 2, 28))                     # fin de febrero
    assert not P.es_quincena(date(2026, 12, 10)) and not P.es_quincena(date(2026, 12, 18))


def test_venta_pareja_da_el_promedio_de_siempre():
    m = P.ajustar(historial(42, lambda d: 10), HOY, 14)
    assert round(m.base, 6) == 10 and m.ajustes() == []
    assert all(abs(f - 1) < 1e-9 for f in m.f_semana) and abs(m.f_quincena - 1) < 1e-9


def test_detecta_que_el_sabado_se_vende_mas():
    m = P.ajustar(historial(56, lambda d: 20 if d.weekday() == 5 else 10), HOY, 14)
    sab = m.f_semana[5]
    assert sab > 1.3 and all(f < 1 for i, f in enumerate(m.f_semana) if i != 5)
    assert {"tipo": "semana", "dia": "sábados", "pct": round((sab - 1) * 100)} in m.ajustes()
    assert m.esperado(date(2026, 12, 12)) > 1.3 * m.esperado(date(2026, 12, 9))   # sábado vs miércoles


def test_detecta_la_quincena():
    m = P.ajustar(historial(56, lambda d: 13 if P.es_quincena(d) else 10), HOY, 14)
    assert 1.2 < m.f_quincena < 1.3
    assert any(a["tipo"] == "quincena" for a in m.ajustes())
    assert m.suma(date(2026, 12, 15), 3) > m.suma(date(2026, 12, 9), 3)


def test_con_poco_historial_no_inventa_patrones():
    m = P.ajustar(historial(10, lambda d: 30 if d.weekday() == 5 else 5), HOY, 14)
    assert not m.con_patrones and m.ajustes() == [] and m.f_semana == [1.0] * 7


def test_alcanza_cuenta_dias_de_venta_distinta():
    m = P.ajustar(historial(56, lambda d: 20 if d.weekday() == 5 else 10), HOY, 14)
    # Desde el viernes 11: el sábado se vende el doble, así que 30 piezas no llegan al domingo.
    flat = 30 / m.base
    assert 2 < m.alcanza(30, date(2026, 12, 11)) < flat - 0.3


def test_el_plan_avisa_si_la_visita_cubre_la_quincena(aws):
    t = aws["tabla"]
    regla = lambda d: 26 if P.es_quincena(d) else 16
    for k in range(1, 57):
        d = HOY - timedelta(days=k)
        t.put_item(Item={"pk": "UD#coca600", "sk": d.isoformat(), "unidades": regla(d)})
    plano = lambda d: 18
    for k in range(1, 57):
        d = HOY - timedelta(days=k)
        t.put_item(Item={"pk": "UD#papas45", "sk": d.isoformat(), "unidades": plano(d)})
    # La coca de 600 vende parecido en promedio, pero su pedido debe cubrir el pico del 15.
    plan = {p["id"]: p for p in tienda.plan_resurtido(t, "2026-12-13")["productos"]}
    coca = plan["coca600"]
    assert coca["quincena_cerca"] is True
    assert any(a["tipo"] == "quincena" for a in coca["ajustes"])
    assert plan["papas45"]["quincena_cerca"] is False and plan["papas45"]["ajustes"] == []


def test_el_azar_no_se_cuenta_como_patron():
    import random
    rng = random.Random(7)
    # Producto de poca venta (≈2 al día) sin ningún patrón real.
    m = P.ajustar(historial(56, lambda d: sum(rng.random() < 0.2 for _ in range(10))), HOY, 14)
    assert m.ajustes() == []
