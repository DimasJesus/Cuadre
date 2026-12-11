from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigateway as apigw,
    aws_cloudwatch as cw,
    aws_cloudwatch_actions as cw_acciones,
    aws_dynamodb as dynamodb,
    aws_lambda as _lambda,
    aws_logs as logs,
    aws_sns as sns,
    aws_sns_subscriptions as subs,
    aws_ssm as ssm,
)
from constructs import Construct

# Parámetros SSM (SecureString) que creas TÚ a mano (ver README). El stack solo los lee.
SSM_PREFIX = "/cuadre"
PARAM_PEY_API_KEY = "pey-api-key"
PARAM_PEY_WEBHOOK_SECRET = "pey-webhook-secret"
PARAM_CLAVE_TIENDA = "clave-tienda"

CLAVE_TITULAR = "cuadre:titular_cuenta"


class TitularFaltante(Exception):
    """Falta cuadre:titular_cuenta: la página debe decir quién cobra (regla 7.3)."""


def titular_obligatorio(app) -> str:
    titular = " ".join(str(app.node.try_get_context(CLAVE_TITULAR) or "").split())
    if not titular:
        raise TitularFaltante(
            f'Falta el contexto "{CLAVE_TITULAR}". Agrégalo en cdk.context.json, por ejemplo: '
            f'{{"{CLAVE_TITULAR}": "NOMBRE COMO LO MUESTRA EL BANCO"}}. '
            f'No se despliega sin titular: el cliente debe saber quién le cobra.')
    return titular


class CuadreStack(Stack):

    def __init__(self, scope: Construct, construct_id: str, *, ssm_prefix: str = SSM_PREFIX,
                 comercio: str | None = None, jurado: bool = False, **kwargs) -> None:
        """ssm_prefix y comercio permiten una copia aparte (p. ej. la demo para jueces) con su
        propia tabla, su propia API key de Pey y su propia clave, sin tocar la del negocio.
        jurado=True agrega en la entrada «¿Eres del jurado? La clave está en las instrucciones de prueba.»"""
        super().__init__(scope, construct_id, **kwargs)

        ctx = self.node.try_get_context
        comercio = comercio or ctx("cuadre:comercio_nombre") or "Mi tienda"
        titular = " ".join(str(ctx(CLAVE_TITULAR) or "").split())

        tabla = dynamodb.Table(
            self, "CuadreTabla",
            partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="ttl",
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True),
            # RETAIN: si se borra el stack, las ventas y compras se conservan.
            removal_policy=RemovalPolicy.RETAIN,
        )

        entorno = {
            "TABLE_NAME": tabla.table_name,
            "SSM_PREFIX": ssm_prefix,
            "COMERCIO_NOMBRE": comercio,
            "TITULAR_CUENTA": titular,
            "COMISION_TARJETA": str(ctx("cuadre:comision_tarjeta") or "0.0399"),
            "IVA": "0.16",
            "COLCHON_DIAS": str(ctx("cuadre:colchon_dias") or "2"),
            "VENTANA_DIAS": "14",
            "VIGENCIA_QR": "600",
            "VIGENCIA_PN": "360",
        }
        if jurado:
            entorno["AVISO_JURADO"] = "si"
        codigo = _lambda.Code.from_asset("lambda", exclude=["__pycache__", "*.pyc"])

        grupos = {}

        def funcion(id_: str, handler: str, timeout: int, params: list[str], solo_lectura: bool = False) -> _lambda.Function:
            grupos[id_] = logs.LogGroup(
                self, f"{id_}Logs",
                retention=logs.RetentionDays.ONE_MONTH,
                removal_policy=RemovalPolicy.DESTROY,
            )
            fn = _lambda.Function(
                self, id_,
                runtime=_lambda.Runtime.PYTHON_3_13,
                handler=handler,
                code=codigo,
                timeout=Duration.seconds(timeout),
                memory_size=256,
                environment=entorno,
                log_group=grupos[id_],
            )
            if solo_lectura:
                tabla.grant_read_data(fn)
            else:
                tabla.grant_read_write_data(fn)
            for nombre in params:
                ssm.StringParameter.from_secure_string_parameter_attributes(
                    self, f"{id_}-{nombre}", parameter_name=f"{ssm_prefix}/{nombre}",
                ).grant_read(fn)
            return fn

        api_fn = funcion("ApiFn", "api.handler", 15, [PARAM_PEY_API_KEY, PARAM_CLAVE_TIENDA])
        webhook_fn = funcion("PeyWebhookFn", "webhook.handler", 15, [PARAM_PEY_WEBHOOK_SECRET])
        # Catálogo en línea: público, solo lectura en la tabla y sin acceso a SSM.
        catalogo_fn = funcion("CatalogoFn", "catalogo.handler", 10, [], solo_lectura=True)

        limite_cobro = apigw.MethodDeploymentOptions(throttling_rate_limit=2, throttling_burst_limit=5)
        limite_publico = apigw.MethodDeploymentOptions(throttling_rate_limit=5, throttling_burst_limit=10)
        api = apigw.RestApi(
            self, "CuadreApi",
            rest_api_name="cuadre-api",
            deploy_options=apigw.StageOptions(
                stage_name="prod",
                throttling_rate_limit=20,
                throttling_burst_limit=40,
                method_options={"/api/ventas/POST": limite_cobro,
                                "/api/escaner/vincular/POST": limite_cobro,
                                "/api/ventas/{id}/celular/POST": limite_cobro,
                                "/api/voz/POST": limite_cobro,
                                "/catalogo/{token}/GET": limite_publico},
            ),
        )
        integ = apigw.LambdaIntegration(api_fn)
        api.root.add_method("GET", integ)
        raiz = api.root.add_resource("api")
        productos = raiz.add_resource("productos")
        productos.add_method("GET", integ)
        productos.add_method("POST", integ)
        producto = productos.add_resource("{id}")
        producto.add_method("POST", integ)
        producto.add_resource("codigo").add_method("POST", integ)
        cortes = raiz.add_resource("cortes")
        cortes.add_method("GET", integ)
        cortes.add_method("POST", integ)
        # Venta por voz: solo interpreta texto (con límite de peticiones, como el cobro).
        raiz.add_resource("voz").add_method("POST", integ)
        escaner = raiz.add_resource("escaner")
        escaner.add_method("POST", integ)
        escaner.add_resource("vincular").add_method("POST", integ)
        sesion = escaner.add_resource("{sesion}")
        sesion.add_method("GET", integ)
        sesion.add_method("POST", integ)
        ventas = raiz.add_resource("ventas")
        ventas.add_method("GET", integ)
        ventas.add_method("POST", integ)
        venta = ventas.add_resource("{id}")
        venta.add_method("GET", integ)
        venta.add_resource("cancelar").add_method("POST", integ)
        venta.add_resource("anular").add_method("POST", integ)
        venta.add_resource("celular").add_method("POST", integ)
        raiz.add_resource("surtir").add_method("GET", integ)
        raiz.add_resource("compras").add_method("POST", integ)
        raiz.add_resource("resumen").add_method("GET", integ)
        catalogo = raiz.add_resource("catalogo")
        catalogo.add_method("GET", integ)
        catalogo.add_method("POST", integ)
        # Público y solo GET: ningún otro método existe en esta ruta.
        api.root.add_resource("catalogo").add_resource("{token}").add_method(
            "GET", apigw.LambdaIntegration(catalogo_fn))
        api.root.add_resource("webhook").add_resource("pey").add_method(
            "POST", apigw.LambdaIntegration(webhook_fn))

        # Alarmas: algo falla en el cobro o alguien manda avisos con firma inválida.
        # Si cdk.json trae "cuadre:correo_alertas", llegan por correo (hay que confirmar la suscripción).
        correo = ctx("cuadre:correo_alertas")
        aviso = None
        if correo:
            tema = sns.Topic(self, "Alertas", display_name="Alertas de Cuadre")
            tema.add_subscription(subs.EmailSubscription(str(correo)))
            aviso = cw_acciones.SnsAction(tema)

        def alarma(id_, metrica, umbral, descripcion):
            a = cw.Alarm(self, id_, metric=metrica, threshold=umbral, evaluation_periods=1,
                         comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                         treat_missing_data=cw.TreatMissingData.NOT_BREACHING, alarm_description=descripcion)
            if aviso:
                a.add_alarm_action(aviso)

        cinco = Duration.minutes(5)
        alarma("WebhookErrores", webhook_fn.metric_errors(period=cinco, statistic="Sum"), 1,
               "El webhook de Pey falló: un pago pudo quedar sin aplicar (Pey reintenta y la app consulta).")
        alarma("ApiErrores", api_fn.metric_errors(period=cinco, statistic="Sum"), 3,
               "La API del tendero falló 3 veces o más en 5 minutos.")
        for id_, patron, umbral, desc in (
                ("FirmasInvalidas", "webhook pey rechazado", 5,
                 "Llegaron 5 o más avisos con firma inválida en 5 min: revisa el secreto del webhook."),
                ("ConsultaPeyFalla", "consulta a pey falló", 5,
                 "La consulta de respaldo a Pey falló 5 veces o más en 5 min.")):
            grupo = grupos["PeyWebhookFn" if id_ == "FirmasInvalidas" else "ApiFn"]
            filtro = logs.MetricFilter(self, f"{id_}Filtro", log_group=grupo, metric_namespace="Cuadre",
                                       metric_name=f"{construct_id}{id_}",
                                       filter_pattern=logs.FilterPattern.literal(f'"{patron}"'), metric_value="1")
            alarma(id_, filtro.metric(period=cinco, statistic="Sum"), umbral, desc)

        CfnOutput(self, "AppUrl", value=api.url)
        CfnOutput(self, "PeyWebhookUrl", value=f"{api.url}webhook/pey")
        CfnOutput(self, "TableName", value=tabla.table_name)
        CfnOutput(self, "ApiLogs", value=grupos["ApiFn"].log_group_name)
        CfnOutput(self, "WebhookLogs", value=grupos["PeyWebhookFn"].log_group_name)
