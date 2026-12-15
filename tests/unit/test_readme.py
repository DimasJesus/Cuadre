"""El README no promete de más: sin imágenes rotas y con el número real de pruebas."""
import re
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
README = (RAIZ / "README.md").read_text(encoding="utf-8")


def test_no_apunta_a_imagenes_que_no_existen():
    visible = re.sub(r"<!--.*?-->", "", README, flags=re.S)
    for ruta in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", visible):
        assert (RAIZ / ruta).is_file(), f"El README muestra {ruta}, pero el archivo no existe"


def test_las_seis_capturas_estan_previstas():
    for n in ("01-vender", "02-qr-cliente", "03-pago-recibido", "04-efectivo-cambio", "05-surtir", "06-resumen-corte"):
        assert f"docs/img/{n}.png" in README


def test_el_numero_de_pruebas_esta_en_un_solo_lugar_y_es_el_real(request):
    numeros = re.findall(r"\*\*(\d+) pruebas\*\*", README)
    assert len(numeros) == 1, "el número de pruebas debe aparecer una sola vez"
    archivos = {p.name for p in (RAIZ / "tests" / "unit").glob("test_*.py")}
    corridos = {Path(str(i.fspath)).name for i in request.session.items}
    if corridos != archivos:
        pytest.skip("solo se compara cuando corre toda la suite")
    assert int(numeros[0]) == len(request.session.items), \
        f"El README dice {numeros[0]} pruebas y hay {len(request.session.items)}: actualízalo"


def test_las_etiquetas_de_datos_simulados_son_las_de_la_app():
    seccion = README.split("## Datos simulados")[1].split("\n## ")[0]
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    # El título del mes se arma en dos partes: ("Este mes" ...) + " conservaste".
    assert '(mismoMes ? "Este mes" : "En " + MESES[f.getUTCMonth()]) + " conservaste"' in src
    src += " Este mes conservaste"
    etiquetas = re.findall(r"«([^»]+)»", seccion)
    assert len(etiquetas) >= 6
    for e in etiquetas:
        assert e in src, f"El README cita «{e}», pero la app no lo dice así"


def test_nombres_actuales_en_readme_y_declaracion():
    assert "catálogo en línea" not in README and "Pagado $0.01" not in README
    assert "Pedidos por WhatsApp" in README and "«Pago recibido»" in README
    hecho = (RAIZ / "docs" / "declaracion-codigo.md").read_text(encoding="utf-8").split("## Qué se construyó")[1].split("## Terceros")[0]
    for cosa in ("recibo", "Pedidos por WhatsApp", "dictado", "CSV", "relleno diario de datos simulados"):
        assert cosa in hecho
