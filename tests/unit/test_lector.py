"""Lector propio de códigos (para iPhone): se prueba con códigos sintéticos con ruido y desenfoque.

Corre el JavaScript real de la página con Node; si Node no está instalado, se omite."""
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
L = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
G = ["".join("1" if c == "0" else "0" for c in l)[::-1] for l in L]
R = ["".join("1" if c == "0" else "0" for c in l) for l in L]
PAR = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def _dv(ds):
    s = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(ds)))
    return str((10 - s % 10) % 10)


def ean13(c12):
    c = c12 + _dv(c12)
    p = PAR[int(c[0])]
    return c, ("101" + "".join((L if p[i] == "L" else G)[int(c[1 + i])] for i in range(6)) + "01010"
               + "".join(R[int(d)] for d in c[7:]) + "101")


def fila(bits, modulo, rng, ancho=960):
    x0 = (ancho - len(bits) * modulo) / 2
    px = [0.0 if 0 <= (x - x0) / modulo < len(bits) and bits[int((x - x0) / modulo)] == "1" else 1.0 for x in range(ancho)]
    px = [sum(px[max(0, i - 1):i + 2]) / len(px[max(0, i - 1):i + 2]) for i in range(ancho)]   # desenfoque
    return [max(0, min(255, 30 + 200 * v * (1 - 0.3 * i / ancho) + rng.gauss(0, 8))) for i, v in enumerate(px)]


@pytest.mark.skipif(shutil.which("node") is None, reason="se necesita Node.js")
def test_lee_ean13_con_ruido_y_no_inventa_codigos(tmp_path):
    rng = random.Random(5)
    casos, esperado = [], []
    for k in range(12):
        c, bits = ean13("750" + "".join(rng.choice("0123456789") for _ in range(9)))
        if k % 3 == 2:
            bits = bits[::-1]                                   # código al revés
        casos.append({"filas": [fila(bits, rng.uniform(3, 5), rng) for _ in range(5)]})
        esperado.append(c)
    casos.append({"filas": [[rng.uniform(0, 255) for _ in range(960)] for _ in range(5)]})
    esperado.append(None)                                       # solo ruido: no debe leer nada
    (tmp_path / "casos.json").write_text(json.dumps(casos))
    (tmp_path / "probar.js").write_text("""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const cuerpo = src.split("// @lector-inicio")[1].split("// @lector-fin")[0];
const LECTOR = new Function(cuerpo.replace(/^[^\\n]*\\n/, "") + "; return LECTOR;")();
console.log(JSON.stringify(JSON.parse(fs.readFileSync(process.argv[3], "utf8")).map(c => LECTOR.leer(c.filas))));
""")
    out = subprocess.run(["node", str(tmp_path / "probar.js"), str(RAIZ / "web" / "pagina.src.html"),
                          str(tmp_path / "casos.json")], capture_output=True, text=True, check=True)
    leidos = json.loads(out.stdout)
    assert leidos[-1] is None
    assert all(l is None or l == e for l, e in zip(leidos, esperado))      # nunca lee un código equivocado
    assert sum(l == e for l, e in zip(leidos[:-1], esperado[:-1])) >= 10    # y lee casi todos
