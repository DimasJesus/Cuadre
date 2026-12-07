"""Simulación: ¿cuánto ayuda el pedido sugerido de Cuadre frente a pedir "a ojo"?

ES UNA SIMULACIÓN, no datos de una tienda real. Supuestos (todos a la vista):
- Catálogo de ejemplo (scripts/catalogo_ejemplo.json): precio, costo, cajas y cada cuántos días
  pasa cada repartidor.
- La venta de cada día es aleatoria (Poisson) alrededor de `demanda_simulada`, con más venta en
  fin de semana y en quincena (los mismos factores supuestos que sembrar_datos.py). Cuadre NO
  conoce esos factores: los tiene que descubrir del historial, igual que en una tienda real.
- Si no hay existencia, esa venta se pierde.
- El pedido se decide el día que pasa el repartidor y llega en ese momento, en cajas completas.
- Las tres formas empiezan con el anaquel bien surtido (lo de una visita más 2 días de colchón),
  para que "a ojo" no pierda solo por arrancar con poco.

Tres formas de pedir, con la misma demanda (mismas semillas):
  a_ojo     reponer lo que se vendió desde la visita anterior (la regla común del mostrador)
  promedio  Cuadre con promedio simple de 14 días
  cuadre    Cuadre con día de la semana y quincena (lo que hace la app)

Uso:  python scripts/simular_surtido.py            (30 corridas de 90 días; tarda unos segundos)
"""
import json
import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lambda"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pronostico  # noqa: E402
from sembrar_datos import FACTOR_DIA, FACTOR_QUINCENA, poisson  # noqa: E402

COLCHON = 2
VENTANA = 14
CALENTAR = 42      # días de historial antes de empezar (como las 6 semanas de la demo)
DIAS = 90
CORRIDAS = 30
INICIO = date(2026, 9, 1)


def demanda_media(p: dict, d: date) -> float:
    return p["demanda_simulada"] * FACTOR_DIA[d.weekday()] * (FACTOR_QUINCENA if pronostico.es_quincena(d) else 1.0)


def pedir(politica: str, p: dict, hist: dict[str, int], hoy: date, existencia: int, vendido_desde_visita: int) -> int:
    upc, r = p["unidades_por_caja"], p["dias_entre_visitas"]
    if politica == "a_ojo":
        return round(vendido_desde_visita / upc) * upc   # a la caja más cercana: sin sesgo hacia arriba
    m = pronostico.ajustar(hist, hoy, VENTANA)
    if politica == "promedio":
        m = pronostico.Modelo(base=sum(hist.get((hoy - timedelta(days=k)).isoformat(), 0)
                                       for k in range(1, VENTANA + 1)) / VENTANA)
    objetivo = m.suma(hoy, r + COLCHON)
    faltan = max(0.0, objetivo - existencia)
    return math.ceil(faltan / upc) * upc


def correr(politica: str, catalogo: list[dict], semilla: int) -> dict:
    rng = random.Random(semilla)
    tot = {"perdidas": 0, "ganancia_perdida": 0.0, "dias_sin": 0, "inv_costo": 0.0, "vendidas": 0}
    for p in catalogo:
        prng = random.Random(f"{semilla}-{p['id']}")   # misma demanda para las tres políticas
        hist = {}
        for k in range(CALENTAR, 0, -1):
            d = INICIO - timedelta(days=k)
            hist[d.isoformat()] = poisson(prng, demanda_media(p, d))
        r = p["dias_entre_visitas"]
        # Todas empiezan con el anaquel bien surtido: lo de una visita más el colchón.
        existencia = math.ceil(p["demanda_simulada"] * (r + COLCHON))
        desfase = prng.randrange(r)
        vendido_desde = 0
        for i in range(DIAS):
            d = INICIO + timedelta(days=i)
            if (i - desfase) % r == 0:
                existencia += pedir(politica, p, hist, d, existencia, vendido_desde)
                vendido_desde = 0
            quiere = poisson(prng, demanda_media(p, d))
            vende = min(quiere, existencia)
            existencia -= vende
            vendido_desde += vende
            hist[d.isoformat()] = vende          # la tienda solo ve lo que vendió
            tot["vendidas"] += vende
            if quiere > vende:
                tot["perdidas"] += quiere - vende
                tot["ganancia_perdida"] += (quiere - vende) * (p["precio"] - p["costo"])
                tot["dias_sin"] += 1
            tot["inv_costo"] += existencia * p["costo"] / DIAS
    _ = rng
    return tot


def main():
    datos = json.loads((Path(__file__).parent / "catalogo_ejemplo.json").read_text(encoding="utf-8"))
    catalogo = [p for p in datos["productos"] if not p.get("prueba") and p.get("demanda_simulada")]
    res = {}
    for pol in ("a_ojo", "promedio", "cuadre"):
        corridas = [correr(pol, catalogo, s) for s in range(CORRIDAS)]
        res[pol] = {k: sum(c[k] for c in corridas) / CORRIDAS for k in corridas[0]}
    nombres = {"a_ojo": "Reponer lo vendido (a ojo)", "promedio": "Cuadre, promedio simple",
               "cuadre": "Cuadre, semana y quincena"}
    print(f"SIMULACIÓN — {CORRIDAS} corridas de {DIAS} días, {len(catalogo)} productos del catálogo de ejemplo")
    print(f"{'Forma de pedir':30} {'Piezas perdidas':>16} {'Ganancia perdida':>17} {'Días-producto sin':>18} {'Inventario prom.':>17}")
    for pol, r in res.items():
        print(f"{nombres[pol]:30} {r['perdidas']:16.0f} {r['ganancia_perdida']:16.0f}$ {r['dias_sin']:18.0f} {r['inv_costo']:16.0f}$")
    base, c = res["a_ojo"], res["cuadre"]
    print(f"\nCuadre frente a reponer lo vendido: {100 * (1 - c['dias_sin'] / base['dias_sin']):.0f} % menos "
          f"días-producto sin existencia y {base['ganancia_perdida'] - c['ganancia_perdida']:,.0f} $ más de ganancia "
          f"en {DIAS} días; inventario promedio {100 * (c['inv_costo'] / base['inv_costo'] - 1):+.0f} % "
          f"({c['inv_costo'] - base['inv_costo']:+,.0f} $ a costo).")
    return res


if __name__ == "__main__":
    main()
