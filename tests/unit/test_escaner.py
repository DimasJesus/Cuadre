"""Celular como escáner de la computadora y códigos de barras nuevos."""
import pytest

import api
import tienda
from fakes import cuerpo, evento


def crear():
    r = api.handler(evento("POST", "/api/escaner"), None)
    assert r["statusCode"] == 201, r["body"]
    return cuerpo(r)


def vincular(codigo):
    return api.handler(evento("POST", "/api/escaner/vincular", {"codigo": codigo}), None)


def leer(sesion, codigo):
    return api.handler(evento("POST", "/api/escaner/{sesion}", {"codigo": codigo}, params={"sesion": sesion}), None)


def recoger(sesion, desde=None):
    return api.handler(evento("GET", "/api/escaner/{sesion}", params={"sesion": sesion},
                              query={"desde": desde} if desde else None), None)


def test_conectar_escanear_y_recoger_en_orden(aws):
    s = crear()
    assert len(s["codigo"]) == 6 and s["codigo"].isdigit() and len(s["sesion"]) == 32
    assert cuerpo(recoger(s["sesion"]))["conectado"] is False
    r = vincular(s["codigo"])
    assert r["statusCode"] == 200 and cuerpo(r)["sesion"] == s["sesion"]
    l1 = cuerpo(leer(s["sesion"], "7501055300075"))
    aws["reloj"]["t"] += 1
    leer(s["sesion"], "7501055300075")
    d = cuerpo(recoger(s["sesion"]))
    assert d["conectado"] is True and [x["codigo"] for x in d["lecturas"]] == ["7501055300075"] * 2
    d2 = cuerpo(recoger(s["sesion"], desde=d["lecturas"][0]["id"]))
    assert len(d2["lecturas"]) == 1 and d2["lecturas"][0]["id"] == d["lecturas"][1]["id"]
    assert l1["producto"] is None                              # aún no se sabe de qué producto es


def test_el_codigo_de_6_digitos_sirve_una_vez_y_vence(aws):
    s = crear()
    assert vincular(s["codigo"])["statusCode"] == 200
    r = vincular(s["codigo"])
    assert r["statusCode"] == 400 and "venció" in cuerpo(r)["error"]
    s2 = crear()
    aws["reloj"]["t"] += 10 * 60 + 1
    assert vincular(s2["codigo"])["statusCode"] == 400


@pytest.mark.parametrize("codigo", ["12345", "1234567", "", None, 123456, "abcdef"])
def test_codigo_de_vinculo_invalido(aws, codigo):
    r = vincular(codigo)
    assert r["statusCode"] == 400 and "6 dígitos" in cuerpo(r)["error"]


def test_el_celular_deja_de_verse_conectado(aws):
    s = crear()
    vincular(s["codigo"])
    aws["reloj"]["t"] += 91
    assert cuerpo(recoger(s["sesion"]))["conectado"] is False
    r = api.handler(evento("POST", "/api/escaner/{sesion}", {"hola": True}, params={"sesion": s["sesion"]}), None)
    assert r["statusCode"] == 200 and cuerpo(recoger(s["sesion"]))["conectado"] is True


def test_sesion_vencida_cerrada_o_inexistente(aws):
    s = crear()
    api.handler(evento("POST", "/api/escaner/{sesion}", {"cerrar": True}, params={"sesion": s["sesion"]}), None)
    assert leer(s["sesion"], "7501055300075")["statusCode"] == 400
    assert recoger(s["sesion"])["statusCode"] == 400
    assert recoger("f" * 32)["statusCode"] == 400
    assert recoger("../otra")["statusCode"] == 404
    s2 = crear()
    aws["reloj"]["t"] += 12 * 3600 + 1
    assert leer(s2["sesion"], "7501055300075")["statusCode"] == 400


@pytest.mark.parametrize("codigo", ["", "123", "a" * 33, "75010<b>", None, 7501055300075, "75 01"])
def test_lectura_con_codigo_invalido(aws, codigo):
    s = crear()
    r = leer(s["sesion"], codigo)
    assert r["statusCode"] == 400 and "inválido" in cuerpo(r)["error"]


def asignar(pid, codigo):
    return api.handler(evento("POST", "/api/productos/{id}/codigo", {"codigo": codigo}, params={"id": pid}), None)


def test_asignar_codigo_a_un_producto_y_reconocerlo_al_escanear(aws):
    r = asignar("papas45", " 7501011115491 ")
    assert r["statusCode"] == 200 and cuerpo(r)["codigo"] == "7501011115491"
    s = crear()
    assert cuerpo(leer(s["sesion"], "7501011115491"))["producto"] == "Papas sal 45 g"
    prods = cuerpo(api.handler(evento("GET", "/api/productos"), None))["productos"]
    assert next(p for p in prods if p["id"] == "papas45")["codigo"] == "7501011115491"


def test_un_codigo_no_puede_ser_de_dos_productos(aws):
    r = asignar("papas45", "7500000000001")             # ya es de la Coca en el catálogo de prueba
    assert r["statusCode"] == 400 and "Coca-Cola 600 ml" in cuerpo(r)["error"]
    assert asignar("coca600", "7500000000001")["statusCode"] == 200   # al mismo producto sí
    assert tienda.producto_por_codigo(aws["tabla"], "7500000000001")["sk"] == "coca600"


def test_asignar_a_producto_inexistente_o_id_raro(aws):
    assert asignar("noexiste", "7501011115491")["statusCode"] == 400
    assert asignar("../x", "7501011115491")["statusCode"] == 404
    assert asignar("papas45", "<script>")["statusCode"] == 400
