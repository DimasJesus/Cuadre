"""Carga el catálogo de ejemplo y 6 semanas de historial SIMULADO en la tabla de Cuadre.

Uso (PowerShell, con el entorno activado y credenciales de AWS):
    python scripts/sembrar_datos.py                 # catálogo (si no existe) + historial simulado
    python scripts/sembrar_datos.py --reiniciar-catalogo   # vuelve a escribir el catálogo
    python scripts/sembrar_datos.py --stack CuadreDemo     # la copia del jurado

Se puede correr cada mañana: rellena solo los días que falten hasta AYER (ventana de 42 días).

Reglas de seguridad:
- Busca la tabla en las salidas del stack CuadreStack (no hay que copiar nombres).
- Solo escribe días ANTERIORES a hoy y nunca sobrescribe un día que ya tenga datos reales.
- Todo lo que inventa queda marcado con simulado = true (la app lo muestra como "simulado").
"""
import argparse
import json
import random
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lambda"))
import tienda  # noqa: E402

REGION = "us-east-2"
STACK = "CuadreStack"
STACK_ELEGIDO = STACK  # --stack CuadreDemo para la copia de jueces


def nombre_tabla() -> str:
    import boto3
    cf = boto3.client("cloudformation", region_name=REGION)
    salidas = cf.describe_stacks(StackName=STACK_ELEGIDO)["Stacks"][0].get("Outputs", [])
    for s in salidas:
        if s["OutputKey"] == "TableName":
            return s["OutputValue"]
    sys.exit("No encontré la salida TableName del stack. ¿Ya corriste cdk deploy?")


def poisson(rng: random.Random, media: float) -> int:
    """Número de ventas de un día (distribución de Poisson, método de Knuth)."""
    if media <= 0:
        return 0
    import math
    limite, k, p = math.exp(-media), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limite:
            return k
        k += 1


FACTOR_DIA = [0.95, 0.9, 0.95, 1.0, 1.15, 1.35, 1.2]   # lunes..domingo (simulado)
FACTOR_QUINCENA = 1.25                                 # días 15-17 y fin de mes-2 (simulado)


def historial(catalogo: list[dict], hoy: date, dias: int = 42, semilla: int = 2026) -> dict:
    """Genera unidades por producto y día + totales diarios (todo simulado).

    La demanda simulada sube en fin de semana y en quincena, para que el pronóstico tenga
    patrones que encontrar; los factores son supuestos, no datos de una tienda real."""
    import pronostico
    rng = random.Random(semilla)
    ud, totales = {}, {}
    for k in range(dias, 0, -1):
        d = hoy - timedelta(days=k)
        factor = FACTOR_DIA[d.weekday()] * (FACTOR_QUINCENA if pronostico.es_quincena(d) else 1.0)
        ingresos = costo = Decimal("0")
        piezas = 0
        for p in catalogo:
            if p.get("prueba"):
                continue
            u = poisson(rng, p.get("demanda_simulada", 0) * factor)
            if u:
                ud[(p["id"], d.isoformat())] = u
                ingresos += Decimal(str(p["precio"])) * u
                costo += Decimal(str(p["costo"])) * u
                piezas += u
        parte_codi = tienda.dinero(ingresos * Decimal(str(rng.uniform(0.08, 0.2))))
        totales[d.isoformat()] = {
            "ingresos": tienda.dinero(ingresos), "costo_vendido": tienda.dinero(costo),
            "ventas_codi": parte_codi, "ventas_efectivo": tienda.dinero(ingresos - parte_codi),
            "num_ventas": max(1, round(piezas / 2.4)) if piezas else 0,
            "ahorro_comisiones": tienda.costo_tarjeta(parte_codi),
        }
    return {"ud": ud, "totales": totales}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reiniciar-catalogo", action="store_true")
    ap.add_argument("--stack", default=STACK, help="CuadreDemo para la copia de jueces")
    args = ap.parse_args()
    global STACK_ELEGIDO
    STACK_ELEGIDO = args.stack

    import boto3

    t = boto3.resource("dynamodb", region_name=REGION).Table(nombre_tabla())
    datos = json.loads((Path(__file__).parent / "catalogo_ejemplo.json").read_text(encoding="utf-8"))
    r = rellenar(t, datos["productos"], date.fromisoformat(tienda.fecha_local()), args.reiniciar_catalogo)
    print(f"Catálogo: {r['productos']} productos escritos ({len(datos['productos'])} en el archivo).")
    if r["renombrados"]:
        print("Producto de prueba renombrado a «Cobro de prueba · $0.01».")
    print(f"Historial simulado: {r['escritos']} días escritos, {r['saltados']} días ya tenían datos (no se tocaron).")


NOMBRE_VIEJO_PRUEBA = "Prueba CoDi ($0.01)"


def renombrar_prueba(t, catalogo: list[dict], actuales: dict) -> int:
    """En tiendas que ya existen, cambia SOLO el producto de prueba y solo si sigue con el nombre viejo.

    No toca precio, existencias ni nada más; si el tendero ya le puso otro nombre, se respeta."""
    from botocore.exceptions import ClientError
    nuevo = next((p for p in catalogo if p.get("prueba")), None)
    viejo = actuales.get(nuevo["id"]) if nuevo else None
    if not viejo or viejo.get("nombre") != NOMBRE_VIEJO_PRUEBA:
        return 0
    try:
        t.update_item(Key={"pk": "PROD", "sk": nuevo["id"]},
                      UpdateExpression="SET nombre = :n, descripcion = :d",
                      ConditionExpression="nombre = :viejo AND prueba = :si",
                      ExpressionAttributeValues={":n": nuevo["nombre"], ":d": nuevo.get("descripcion", ""),
                                                 ":viejo": NOMBRE_VIEJO_PRUEBA, ":si": True})
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return 0
    return 1


def rellenar(t, catalogo: list[dict], hoy: date, reiniciar_catalogo: bool = False) -> dict:
    """Escribe el catálogo que falte y los días simulados que falten, de hace 42 días hasta AYER.

    Se puede correr cada mañana: un día que ya existe (con ventas reales o simuladas de otra
    corrida) no se toca, y hoy nunca se escribe.
    """
    from botocore.exceptions import ClientError

    actuales = {p["sk"]: p for p in tienda.productos(t)}
    existentes = set(actuales)
    nuevos = 0
    renombrados = renombrar_prueba(t, catalogo, actuales)
    for p in catalogo:
        if p["id"] in existentes and not reiniciar_catalogo:
            continue
        p = dict(p)
        p["ultima_visita"] = (hoy - timedelta(days=int(p.pop("visita_hace_dias", 0)))).isoformat()
        tienda.guardar_producto(t, p)
        nuevos += 1

    h = historial(catalogo, hoy)
    precios = {p["id"]: p for p in catalogo}
    escritos = saltados = 0
    for fecha, tot in h["totales"].items():
        item = {"pk": "DIA", "sk": fecha, "simulado": True, **tot}
        try:
            t.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
            escritos += 1
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            saltados += 1
            continue
        for (pid, f), u in h["ud"].items():
            if f == fecha:
                p = precios[pid]
                t.put_item(Item={"pk": f"UD#{pid}", "sk": f, "unidades": u, "simulado": True,
                                 "ganancia": tienda.dinero((Decimal(str(p["precio"])) - Decimal(str(p["costo"]))) * u)})
    return {"productos": nuevos, "escritos": escritos, "saltados": saltados, "renombrados": renombrados}

if __name__ == "__main__":
    main()
