#!/usr/bin/env python3
import os
import sys

import aws_cdk as cdk

from cuadre.cuadre_stack import CuadreStack, TitularFaltante, titular_obligatorio

app = cdk.App()
try:
    titular_obligatorio(app)  # sin titular no se sintetiza ni se despliega
except TitularFaltante as e:
    sys.exit(f"ERROR: {e}")
# Cuenta: la de tus credenciales de AWS. Región: siempre us-east-2 (Ohio).
entorno = cdk.Environment(account=os.getenv("CDK_DEFAULT_ACCOUNT"), region="us-east-2")
CuadreStack(app, "CuadreStack", env=entorno)
# Copia para jueces: solo existe si se pide con  cdk deploy -c demo=si CuadreDemo
# (tabla, API key de Pey y clave propias; parámetros en SSM bajo /cuadre-demo).
if app.node.try_get_context("demo") == "si":
    CuadreStack(app, "CuadreDemo", env=entorno, ssm_prefix="/cuadre-demo",
                comercio="Tienda de prueba Cuadre", jurado=True)
app.synth()
