"""La página del tendero: un solo archivo, sin HTML armado con datos y con los controles del mostrador."""
import pytest

import api
from fakes import evento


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
