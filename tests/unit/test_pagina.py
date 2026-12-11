"""La página del tendero: un solo archivo, sin HTML armado con datos y con los controles del mostrador."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import api
from fakes import evento

RAIZ = Path(__file__).resolve().parents[2]


@pytest.fixture
def pagina(aws):
    api._plantilla = None
    return api.handler(evento("GET", "/", clave=None), None)["body"]


def test_no_arma_html_con_datos(pagina):
    for prohibido in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert prohibido not in pagina


@pytest.mark.parametrize("texto", [
    "Ver cuenta",              # la barra inferior abre la cuenta
    "Quitar",                  # cada renglón se puede quitar
    "Una menos de ",           # botón − en la tarjeta y en el renglón
    "Editar cuenta",           # desde efectivo y desde CoDi
    "¿Cuánto te dio?",         # efectivo: lo que dio el cliente
    "Faltan ",
    "Enviar al celular",
    "Revisar número",          # cobro al celular: confirmar antes de enviar
    "Confirma el número",
    "Corregir",
    "Última venta",
])
def test_controles_del_mostrador(pagina, texto):
    assert texto in pagina


def test_pedido_por_whatsapp_solo_arma_el_texto(pagina):
    # Abre WhatsApp con el mensaje escrito; el tendero elige el contacto y lo envía él.
    compacta = pagina.replace(" ", "")
    assert '"https://wa.me/?text="+encodeURIComponent(' in compacta
    assert "PedirporWhatsApp" in compacta and 'rel:"noopener"' in compacta


@pytest.mark.parametrize("texto", [
    "Corte de caja",                            # en Más y en Resumen
    "Hacer corte",
    "Esto está en tu banco, no en la caja.",    # CoDi aparte en el corte
    "Sobran ",
    "Ventas de hoy",                            # historial desde Más
    "Esperando el pago",
    "Celular (CoDi)",
    "Cancelar este cobro",                      # CoDi pendiente
    "Deshacer esta venta",                      # efectivo dentro de 5 minutos
    "Copiar",                                   # pedido por WhatsApp
])
def test_corte_historial_y_pedido(pagina, texto):
    assert texto in pagina


def test_recibo_por_whatsapp_sin_guardar_telefono(pagina):
    assert "Mandar recibo" in pagina and "Este recibo no es un comprobante fiscal." in pagina
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    # Sin número en el enlace: el tendero elige el contacto en WhatsApp y nada se guarda.
    assert 'href: "https://wa.me/?text=" + encodeURIComponent(textoRecibo(COMERCIO, v))' in src
    bloque = src.split("// @recibo-inicio")[1].split("// @recibo-fin")[0].split("\n", 1)[1]
    for prohibido in ("telefono", "teléfono", "api(", "localStorage"):
        assert prohibido not in bloque.lower()


@pytest.mark.skipif(shutil.which("node") is None, reason="se necesita Node.js")
def test_texto_del_recibo(tmp_path):
    venta = {"numero": "21", "hora": 1765472145, "metodo": "codi", "canal": "celular", "total": "37.50",
             "items": [{"nombre": "Coca-Cola 600 ml", "cantidad": 2}, {"nombre": "Bolillo", "cantidad": 3}]}
    (tmp_path / "v.json").write_text(json.dumps(venta), encoding="utf-8")
    (tmp_path / "probar.js").write_text("""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const cuerpo = src.split("// @recibo-inicio")[1].split("// @recibo-fin")[0];
const f = new Function(cuerpo.replace(/^[^\\n]*\\n/, "") + "; return textoRecibo;")();
const v = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const efe = Object.assign({}, v, { metodo: "efectivo", canal: null });
process.stdout.write(JSON.stringify([f("Abarrotes La Esquina", v), f("Abarrotes La Esquina", efe)]));
""", encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "probar.js"), str(RAIZ / "web" / "pagina.src.html"),
                          str(tmp_path / "v.json")], capture_output=True, check=True)
    codi, efectivo = json.loads(out.stdout.decode("utf-8"))
    assert codi.startswith("Recibo de Abarrotes La Esquina\n")
    assert "11/12/2025" in codi and "Venta 21" in codi          # fecha y hora de México
    assert "- 2 × Coca-Cola 600 ml\n- 3 × Bolillo" in codi
    assert "Total: $37.50" in codi and "Pago: CoDi (cobro al celular)" in codi
    assert "Pago: Efectivo" in efectivo
    assert codi.endswith("Este recibo no es un comprobante fiscal.")


@pytest.mark.skipif(shutil.which("node") is None, reason="se necesita Node.js")
def test_texto_del_pedido_por_whatsapp(tmp_path):
    lista = [
        {"nombre": "Coca-Cola 600 ml", "cajas_sugeridas": 5, "unidades_por_caja": 24, "unidades_sugeridas": 120},
        {"nombre": "Coca-Cola 2 L", "cajas_sugeridas": 1, "unidades_por_caja": 8, "unidades_sugeridas": 8},
        {"nombre": "Bolillo", "cajas_sugeridas": 30, "unidades_por_caja": 1, "unidades_sugeridas": 30},
        {"nombre": "Queso (kg)", "cajas_sugeridas": 2, "unidades_por_caja": 1, "unidades_sugeridas": 2},
        {"nombre": "Sprite 600 ml", "cajas_sugeridas": 0, "unidades_por_caja": 24, "unidades_sugeridas": 0},
        {"nombre": "Recarga", "cajas_sugeridas": 1, "unidades_por_caja": 1, "unidades_sugeridas": 1, "servicio": True},
    ]
    (tmp_path / "lista.json").write_text(json.dumps(lista), encoding="utf-8")
    (tmp_path / "probar.js").write_text("""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const cuerpo = src.split("// @pedido-inicio")[1].split("// @pedido-fin")[0];
const f = new Function(cuerpo.replace(/^[^\\n]*\\n/, "") + "; return textoWhatsApp;")();
process.stdout.write(JSON.stringify(f("Abarrotes La Esquina", "Coca-Cola", JSON.parse(fs.readFileSync(process.argv[3], "utf8")))));
""", encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "probar.js"), str(RAIZ / "web" / "pagina.src.html"),
                          str(tmp_path / "lista.json")], capture_output=True, check=True)
    assert json.loads(out.stdout.decode("utf-8")) == (
        "Pedido de Abarrotes La Esquina para Coca-Cola:\n"
        "- Coca-Cola 600 ml — 5 cajas (120 piezas)\n"
        "- Coca-Cola 2 L — 1 caja (8 piezas)\n"
        "- Bolillo — 30 piezas\n"
        "- Queso (kg) — 2 kg\n"
        "Gracias.")
