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
CuadreStack(
    app, "CuadreStack",
    # Cuenta: la de tus credenciales de AWS. Región: siempre us-east-2 (Ohio).
    env=cdk.Environment(account=os.getenv("CDK_DEFAULT_ACCOUNT"), region="us-east-2"),
)
app.synth()
