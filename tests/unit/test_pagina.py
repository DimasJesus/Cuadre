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


@pytest.mark.parametrize("texto", [
    "Tu dinero es tuyo.", "Cómo funciona", "Pon tus productos", "Cobra", "Cuadra",
    "Hecho para", "Tienditas", "Puestos", "Misceláneas",
    "Preguntas frecuentes", "¿Cuadre le manda mis ventas al SAT?", "¿Es seguro?", "¿Cuánto cobra? ¿Hay comisiones?",
    "Aquí va el video", "Video o GIF de un cobro real con Cuadre: pendiente.",   # espacio para el video, marcado
    'id="l-privacidad"', 'id="l-terminos"',
])
def test_pagina_de_inicio(pagina, texto):
    assert texto in pagina


def test_seccion_del_video_oculta_mientras_no_haya_video():
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    assert '<section aria-labelledby="l-video" id="l-seccion-video" hidden>' in src


def test_buscador_no_se_encoge_en_tableta():
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    assert 'id="btn-conectar" aria-label="Conectar celular" title="Conectar celular"' in src
    assert ".buscador-fila .buscador { flex: 1 1 240px; min-width: 0; }" in src     # si no cabe, su propia fila
    assert ".buscador-fila { display: flex; flex-wrap: wrap;" in src
    media = src.split("@media (max-width: 1279px) {")[1].split("}\n}")[0]
    assert "#btn-conectar .btn-txt" in media                                       # solo ícono hasta 1279 px


def test_vender_entre_1024_y_1279_cabe_en_una_linea_y_dos_columnas():
    """Con la barra de Windows (17 px), a 1024 px quedan 1024-17-240-360-2*24 = 359 px para el catálogo:
    buscador 200 + micrófono 52 + celular 52 + 2 huecos de 8 = 320, y 2 columnas de 148 + 12 = 308."""
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    media = src.split("@media (min-width: 1024px) and (max-width: 1279px) {")[1].split("\n}")[0]
    assert ".catalogo { padding: var(--e-5); }" in media
    assert ".buscador-fila .buscador { flex-basis: 200px; }" in media
    assert "minmax(148px, 1fr)" in media
    disponible = 1024 - 17 - 240 - 360 - 2 * 24
    assert 200 + 52 + 52 + 2 * 8 <= disponible and 2 * 148 + 12 <= disponible


def test_pagina_pesa_250_kb_o_menos(pagina):
    assert len(pagina.encode("utf-8")) <= 250 * 1024


def test_privacidad_y_terminos_en_mas(pagina):
    for texto in ("Aviso de privacidad", "Términos de uso", 'id="mas-privacidad"', 'id="mas-terminos"',
                  "derechos ARCO", "Cuadre no lo guarda ni lo registra", "no son comprobantes fiscales"):
        assert texto in pagina
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    assert 'var CORREO_CONTACTO = "jesuss.dmtz@gmail.com";' in src
    assert "[correo]" not in src
    assert src.count("CORREO_CONTACTO") >= 4                   # privacidad (2) y términos (1) + la definición


def test_corte_exportable(pagina):
    assert "Exportar el día (CSV)" in pagina and "Exportar la semana (CSV)" in pagina


@pytest.mark.skipif(shutil.which("node") is None, reason="se necesita Node.js")
def test_csv_del_corte(tmp_path):
    datos = {"desde": "2026-12-05", "hasta": "2026-12-06", "dias": [
        {"fecha": "2026-12-05", "ventas_efectivo": 10, "compras_efectivo": 0, "ventas_codi": 50.5, "simulado": True, "cortes": []},
        {"fecha": "2026-12-06", "ventas_efectivo": 22, "compras_efectivo": 18, "ventas_codi": 0, "simulado": False, "cortes": [
            {"ts": 1765044000, "fondo": 100, "ventas_efectivo": 22, "compras_efectivo": 18, "esperado": 104,
             "contado": 99, "diferencia": -5, "resultado": "faltan"}]}]}
    (tmp_path / "d.json").write_text(json.dumps(datos), encoding="utf-8")
    (tmp_path / "probar.js").write_text("""
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const cuerpo = src.split("// @csv-inicio")[1].split("// @csv-fin")[0];
const f = new Function(cuerpo.replace(/^[^\\n]*\\n/, "") + "; return csvCorte;")();
process.stdout.write(JSON.stringify(f(JSON.parse(fs.readFileSync(process.argv[3], "utf8")))));
""", encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "probar.js"), str(RAIZ / "web" / "pagina.src.html"),
                          str(tmp_path / "d.json")], capture_output=True, check=True)
    assert json.loads(out.stdout.decode("utf-8")).split("\r\n") == [
        "Fecha,Hora del corte,Fondo,Ventas en efectivo,Pagos a proveedores con efectivo,Debía haber,Contado,"
        "Diferencia,Resultado,Cobros con CoDi (en el banco),Datos simulados",
        "2026-12-05,Sin corte,,10.00,0.00,,,,,50.50,Sí",
        "2026-12-06,12:00,100.00,22.00,18.00,104.00,99.00,-5.00,Faltan,0.00,No",
        ""]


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


@pytest.mark.parametrize("texto", [
    "Para tienditas, puestos y misceláneas",
    "Cobra con CoDi sin terminal y cuadra tu caja cada noche.",
    "Cuadre anota cada venta, en CoDi o en efectivo, te dice cuánto ganaste de verdad y qué pedirle al repartidor. "
    "Desde el celular y sin comisión de terminal.",
    '<p class="entrada-frase">Tu dinero es tuyo.</p>',
    "Una Coca de $22.00 te deja <strong>$2.75 de ganancia con CoDi</strong> y $1.73 con tarjeta "
    "(caso de un tendero; tarifa de referencia 3.99&nbsp;% + IVA).",
    "Cobros CoDi® de Banco de México procesados por Pey. El dinero llega directo a tu cuenta; Cuadre no lo toca.",
    '<meta name="description" content="Cobra con CoDi sin terminal',
    '<meta property="og:title" content="Cuadre: cobra con CoDi sin terminal y cuadra tu caja cada noche">',
    '<meta property="og:description" content="Para tienditas, puestos y misceláneas.',
])
def test_entrada_nueva(pagina, texto):
    assert texto in pagina


def test_sin_imagenes_externas_en_la_cabecera(pagina):
    cabeza = pagina.split("</head>")[0]
    assert "og:image" not in cabeza and "https://" not in cabeza


def test_aviso_explica_el_dictado(pagina):
    assert ("Si usas el dictado, tu navegador convierte la voz en texto con su propio servicio; "
            "Cuadre solo recibe el texto.") in pagina
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    assert "window.SpeechRecognition || window.webkitSpeechRecognition" in src   # lo reconoce el navegador
    assert 'api("POST", "api/voz", { texto: texto })' in src                     # al servidor solo va el texto


def test_el_servidor_no_registra_lo_dictado(aws, capsys):
    import api
    r = api.handler(evento("POST", "/api/voz", {"texto": "dos cocas de seiscientos"}), None)
    assert r["statusCode"] == 200
    assert "cocas" not in capsys.readouterr().out


def test_entrada_orden_y_coca_solo_en_celular():
    src = (RAIZ / "web" / "pagina.src.html").read_text(encoding="utf-8")
    panel = src.split('<div class="entrada-panel">')[1].split("</div>\n  <aside")[0]
    entrar = panel.index('id="entrar">Entrar</button>')
    assert entrar < panel.index("Tu dinero es tuyo.") < panel.index("Cobros CoDi® de Banco de México")
    media = src.split("@media (min-width: 1024px) {\n  .entrada {")[1].split("\n}")[0]
    assert ".entrada-cifra { display: none; }" in media                 # en 1024 px o más se oculta
    assert ".entrada-cifra { background:" in src.split("@media")[0] or ".entrada-cifra { background:" in src
    assert '" de ganancia con CoDi"' in src and '"\\u00a0% + IVA)."' in src   # el JS escribe lo mismo, sin partir antes de %
