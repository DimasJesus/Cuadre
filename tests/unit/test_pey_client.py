"""Cliente de pey: validaciones y lectura mínima del webhook."""
from decimal import Decimal

import pytest

import pey_client
from fakes import FakePey


def test_qr_nunca_sin_vigencia():
    c = pey_client.PeyClient("k", opener=FakePey())
    with pytest.raises(ValueError):
        c.crear_qr(Decimal("10"), "x", {}, expiracion=0)


def test_monto_positivo():
    c = pey_client.PeyClient("k", opener=FakePey())
    with pytest.raises(ValueError):
        c.crear_qr(Decimal("0"), "x", {})


def test_error_de_pey_no_filtra_la_llave():
    c = pey_client.PeyClient("llave-secreta", opener=FakePey(falla=401))
    with pytest.raises(pey_client.PeyError) as e:
        c.crear_qr(Decimal("10"), "x", {})
    assert "llave-secreta" not in str(e.value) and e.value.status == 401


def test_datos_minimos_no_guardan_datos_bancarios():
    d = pey_client.datos_minimos_pago({"type": "codi.qr.payment_received", "transactionId": "T",
                                       "codiQrId": "Q", "amount": 22, "metadata": {"clabe": "123"}})
    assert d["monto"] == Decimal("22.00") and "metadata" not in d and "clabe" not in str(d)


def test_num_ref_y_metadata():
    assert pey_client.num_ref_para(123456789) == "3456789"
    assert pey_client.venta_en_metadata({"metadata": {"externalMetadata": {"venta": "abc"}}}) == "abc"
    assert pey_client.venta_en_metadata({"metadata": "x"}) is None
