"""La simulación de surtido corre y es reproducible (no es evidencia de una tienda real)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import simular_surtido as S  # noqa: E402


def test_simulacion_reproducible_y_cuadre_tiene_menos_faltantes():
    datos = json.loads((Path(S.__file__).parent / "catalogo_ejemplo.json").read_text(encoding="utf-8"))
    cat = [p for p in datos["productos"] if not p.get("prueba") and p.get("demanda_simulada")]
    a = S.correr("a_ojo", cat, 1)
    c = S.correr("cuadre", cat, 1)
    assert S.correr("cuadre", cat, 1) == c          # misma semilla, mismo resultado
    assert c["dias_sin"] < a["dias_sin"]
