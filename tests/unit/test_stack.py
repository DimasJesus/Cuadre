"""El stack se sintetiza y cumple las reglas de seguridad y datos."""
import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from cuadre.cuadre_stack import CuadreStack, TitularFaltante, titular_obligatorio


@pytest.fixture(scope="module")
def plantilla():
    app = cdk.App(context={"cuadre:titular_cuenta": "TITULAR DE PRUEBA SA",
                           "cuadre:comercio_nombre": "Abarrotes La Esquina"})
    return Template.from_stack(CuadreStack(app, "Prueba", env=cdk.Environment(region="us-east-2")))


def test_tabla_se_conserva_y_tiene_respaldo(plantilla):
    plantilla.has_resource("AWS::DynamoDB::Table", {
        "DeletionPolicy": "Retain", "UpdateReplacePolicy": "Retain",
        "Properties": Match.object_like({
            "BillingMode": "PAY_PER_REQUEST",
            "PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True},
            "TimeToLiveSpecification": {"AttributeName": "ttl", "Enabled": True},
        }),
    })


def test_tres_lambdas_python_313(plantilla):
    fns = plantilla.find_resources("AWS::Lambda::Function")
    handlers = sorted(f["Properties"]["Handler"] for f in fns.values())
    assert handlers == ["api.handler", "catalogo.handler", "webhook.handler"]
    assert all(f["Properties"]["Runtime"] == "python3.13" for f in fns.values())


def test_titular_y_comercio_llegan_a_la_lambda(plantilla):
    plantilla.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "api.handler",
        "Environment": {"Variables": Match.object_like({
            "TITULAR_CUENTA": "TITULAR DE PRUEBA SA", "COMERCIO_NOMBRE": "Abarrotes La Esquina",
            "SSM_PREFIX": "/cuadre", "VIGENCIA_QR": "600"})},
    })


def test_solo_lee_sus_parametros_ssm(plantilla):
    texto = str(plantilla.to_json())
    for p in ("/cuadre/pey-api-key", "/cuadre/pey-webhook-secret", "/cuadre/clave-tienda"):
        assert p.lstrip("/") in texto
    assert "cobraya" not in texto


def test_limite_de_cobros(plantilla):
    plantilla.has_resource_properties("AWS::ApiGateway::Stage", {
        "MethodSettings": Match.array_with([Match.object_like({
            "HttpMethod": "POST", "ResourcePath": "/~1api~1ventas", "ThrottlingRateLimit": 2})]),
    })


def test_sin_titular_no_se_despliega():
    with pytest.raises(TitularFaltante):
        titular_obligatorio(cdk.App())


def test_ruta_para_deshacer_efectivo(plantilla):
    partes = {r["Properties"]["PathPart"] for r in plantilla.find_resources("AWS::ApiGateway::Resource").values()}
    assert {"ventas", "{id}", "cancelar", "anular"} <= partes


def test_cobro_al_celular_tiene_ruta_limite_y_vigencia(plantilla):
    partes = {r["Properties"]["PathPart"] for r in plantilla.find_resources("AWS::ApiGateway::Resource").values()}
    assert "celular" in partes
    plantilla.has_resource_properties("AWS::ApiGateway::Stage", {
        "MethodSettings": Match.array_with([Match.object_like({
            "HttpMethod": "POST", "ResourcePath": "/~1api~1ventas~1{id}~1celular", "ThrottlingRateLimit": 2})]),
    })
    plantilla.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "api.handler", "Environment": {"Variables": Match.object_like({"VIGENCIA_PN": "360"})}})


def test_rutas_del_escaner(plantilla):
    partes = {r["Properties"]["PathPart"] for r in plantilla.find_resources("AWS::ApiGateway::Resource").values()}
    assert {"escaner", "vincular", "{sesion}", "codigo"} <= partes


def test_rutas_del_inventario(plantilla):
    metodos = {(m["Properties"]["HttpMethod"], m["Properties"]["ResourceId"].get("Ref", "raiz") if isinstance(m["Properties"]["ResourceId"], dict) else "raiz")
               for m in plantilla.find_resources("AWS::ApiGateway::Method").values()}
    assert sum(1 for m, _ in metodos if m == "POST") >= 10


def test_copia_demo_usa_sus_propios_secretos_y_nombre():
    app = cdk.App(context={"cuadre:titular_cuenta": "TITULAR DE PRUEBA SA"})
    demo = Template.from_stack(CuadreStack(app, "Demo", env=cdk.Environment(region="us-east-2"),
                                           ssm_prefix="/cuadre-demo", comercio="Tienda de prueba Cuadre"))
    demo.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "api.handler",
        "Environment": {"Variables": Match.object_like({
            "SSM_PREFIX": "/cuadre-demo", "COMERCIO_NOMBRE": "Tienda de prueba Cuadre"})},
    })
    texto = str(demo.to_json())
    assert "/cuadre-demo/pey-api-key" in texto and "parameter/cuadre/" not in texto


def test_alarmas_del_cobro(plantilla):
    alarmas = plantilla.find_resources("AWS::CloudWatch::Alarm")
    assert len(alarmas) == 4
    filtros = plantilla.find_resources("AWS::Logs::MetricFilter")
    patrones = sorted(f["Properties"]["FilterPattern"] for f in filtros.values())
    assert patrones == ['"consulta a pey falló"', '"webhook pey rechazado"']
    plantilla.resource_count_is("AWS::SNS::Topic", 0)        # sin correo configurado no hay tema


def test_catalogo_publico_solo_lee_solo_get_y_con_limite(plantilla):
    fn_id = next(k for k, f in plantilla.find_resources("AWS::Lambda::Function").items()
                 if f["Properties"]["Handler"] == "catalogo.handler")
    rol = plantilla.find_resources("AWS::Lambda::Function")[fn_id]["Properties"]["Role"]["Fn::GetAtt"][0]
    acciones = set()
    for pol in plantilla.find_resources("AWS::IAM::Policy").values():
        if {"Ref": rol} in pol["Properties"]["Roles"]:
            for st in pol["Properties"]["PolicyDocument"]["Statement"]:
                acciones |= set(st["Action"] if isinstance(st["Action"], list) else [st["Action"]])
    assert acciones and all(a.startswith(("dynamodb:Get", "dynamodb:Query", "dynamodb:Scan", "dynamodb:BatchGet",
                                          "dynamodb:ConditionCheck", "dynamodb:Describe")) for a in acciones), acciones
    assert not any(a.startswith("ssm:") for a in acciones)
    metodos = [m["Properties"] for m in plantilla.find_resources("AWS::ApiGateway::Method").values()
               if fn_id in str(m["Properties"].get("Integration", {}))]
    assert [m["HttpMethod"] for m in metodos] == ["GET"] and all(m["AuthorizationType"] == "NONE" for m in metodos)
    plantilla.has_resource_properties("AWS::ApiGateway::Stage", {
        "MethodSettings": Match.array_with([Match.object_like({
            "HttpMethod": "GET", "ResourcePath": "/~1catalogo~1{token}", "ThrottlingRateLimit": 5,
            "ThrottlingBurstLimit": 10})]),
    })


def test_alarmas_por_correo_si_se_pide():
    app = cdk.App(context={"cuadre:titular_cuenta": "X", "cuadre:correo_alertas": "a@b.mx"})
    t = Template.from_stack(CuadreStack(app, "ConCorreo", env=cdk.Environment(region="us-east-2")))
    t.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": "a@b.mx"})


def test_aviso_del_jurado_solo_en_la_copia(plantilla):
    principal = [f["Properties"]["Environment"]["Variables"] for f in plantilla.find_resources("AWS::Lambda::Function").values()]
    assert all("AVISO_JURADO" not in v for v in principal)
    app = cdk.App(context={"cuadre:titular_cuenta": "X"})
    demo = Template.from_stack(CuadreStack(app, "Demo", env=cdk.Environment(region="us-east-2"),
                                           ssm_prefix="/cuadre-demo", jurado=True))
    demo.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "api.handler", "Environment": {"Variables": Match.object_like({"AVISO_JURADO": "si"})}})
