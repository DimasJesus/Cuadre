# Cuadre

**La tiendita cobra con CoDi, sabe cuánto gana de verdad y cuánto pedirle al proveedor.**

Proyecto para el Hackatón México 2026 (Pey · CoDi). © 2026 Jesús Dimas. Todos los derechos reservados.

---

## Pruébalo

Copia para el jurado: **https://zs72lx3rmd.execute-api.us-east-2.amazonaws.com/prod/**

- La clave de la tienda está en las instrucciones de prueba de la entrega (no se publica aquí).
- Es una tienda de prueba con datos simulados marcados como tales; lo que vendas ahí es real dentro de esa copia y no toca los datos del negocio.
- El producto **«Cobro de prueba · $0.01»** («Comprueba que CoDi funciona con tu banco») genera un cobro CoDi **real** de un centavo: si lo pagas desde la app de tu banco, el centavo llega a la cuenta del autor y la pantalla cambia sola a «Pago recibido».
- Para ver el resto sin pagar: cobra en efectivo, revisa **Surtir** (qué pedir), **Resumen** y **Más → Corte de caja**.

## El problema

En la tienda de la esquina el margen es de centavos. Un tendero lo explicaba así en un grupo de comerciantes: la Coca-Cola de 600 ml le cuesta **$19.25** y la vende en **$22.00**, así que gana **$2.75**. Si el cliente paga con tarjeta, la terminal cobra 3.99 % más IVA (**$1.02**), y él no puede pasarle esa comisión al cliente. Le quedan **$1.73**: la terminal se lleva más de un tercio de su ganancia.

Además, muchas tiendas llevan sus cuentas en libreta. No saben con certeza cuánto ganaron en el día y le piden al repartidor "al tanteo".

## Qué hace Cuadre

Una app web para el tendero donde **todo sale de las ventas**:

1. **Vender.** El tendero toca los productos, los escanea (lector USB, la cámara del celular o el celular conectado a la computadora) o **los dicta** («dos cocas de seiscientos y unas papas»: el navegador reconoce la voz y el servidor la interpreta solo con el catálogo, sin adivinar ni cobrar). Cobra con un **QR de CoDi**, con un **cobro al celular** del cliente o en efectivo. Si el aviso de pago tarda, Cuadre le pregunta a Pey directamente. Cuando el banco confirma el pago, Cuadre lo marca solo y le muestra **cuánto conservó de su ganancia frente a cobrar con tarjeta**. En ese mismo momento bajan las existencias y, si algún producto no alcanza hasta la próxima visita del repartidor, aparece el aviso.
2. **Surtir.** Cuando llega el repartidor, Cuadre sugiere **cuántas cajas pedir** de cada producto según lo que se vende al día. Lo que llegó se registra como gasto y suma a las existencias.
3. **Resumen.** Muestra la ganancia del día (ventas − costo de lo vendido), las compras a proveedores, las comisiones que no se pagaron y los productos más vendidos. Ya no hace falta la libreta.

No es solo una caja para cobrar: sirve para **proteger el margen y resurtir con datos**.

## Cómo usa la API de Pey

| Paso | Llamada |
|---|---|
| El tendero cobra con CoDi | `POST /codi/qr` con el monto calculado en el servidor, una vigencia de 600 s (nunca 0, porque sin vigencia se podría pagar varias veces), el concepto `"{tienda} V{número}"` y la metadata `{"venta": id}` |
| …o manda el cobro al celular del cliente | `POST /codi/pn` con el mismo monto, concepto y metadata, el número de 10 dígitos y una vigencia de 360 s. El teléfono va directo a Pey: Cuadre no lo guarda ni lo registra |
| El cliente paga en su app bancaria | Pey envía `codi.qr.payment_received` o `codi.pn.payment_received` a `POST /webhook/pey` |
| Cuadre confirma | Verifica la firma (Standard Webhooks), aplica el pago **una sola vez** y la página del tendero cambia a "pagada" en menos de 2 s |
| Si el aviso tarda (consulta de respaldo) | Si a los 20 s no ha llegado el aviso, mientras la pantalla espera Cuadre le pregunta a Pey (máximo una vez cada 15 s por venta): `GET /transaction/codi/qr/{id}` para el QR y `GET /transaction/{id}` para el cobro al celular. Un pago encontrado así pasa por las mismas reglas que el aviso (mismo `transactionId`, así que nunca se aplica dos veces) |

La pantalla del QR dice claramente quién cobra y cuánto: el monto, el concepto y "En tu banco aparecerá como: {titular}" (regla 7.3).

## Arquitectura

```mermaid
flowchart LR
  T[Tendero<br/>navegador] -- clave de la tienda --> AG[API Gateway]
  AG --> API[Lambda api.py]
  API -- POST /codi/qr --> PEY[(API de Pey)]
  PEY -- webhook firmado --> AG
  AG --> WH[Lambda webhook.py]
  API --> DB[(DynamoDB)]
  WH --> DB
```

- **AWS CDK (Python):** API Gateway, 3 Lambdas en Python 3.13 (la API del tendero, el webhook de Pey y los pedidos por WhatsApp, que solo puede leer) y 1 tabla de DynamoDB (región us-east-2).
- **Secretos en SSM Parameter Store** (SecureString): `/cuadre/pey-api-key`, `/cuadre/pey-webhook-secret`, `/cuadre/clave-tienda`. No hay ningún secreto en el código.
- Las Lambdas solo usan la librería estándar de Python y boto3, así que no hay dependencias que empaquetar.
- **La página** es un solo archivo (`lambda/pagina.html`) que sirve la Lambda, sin nada externo. Su versión legible está en `web/pagina.src.html`; `python web/construir.py` incrusta las fuentes y comprime el CSS y el JavaScript (queda en unos 217 KB). Para cambiar la página: edita `web/pagina.src.html`, corre `cd web && npm ci && cd ..` una vez y luego `python web/construir.py`.

## Reglas a prueba de errores (poka-yoke)

- **El total lo calcula el servidor** con los precios del catálogo. El navegador solo dice qué productos y cuántos.
- **Una venta se aplica en una sola transacción de DynamoDB:** se marca pagada, bajan las existencias, se suma al día y se registra el pago. O pasa todo o no pasa nada.
- **El mismo aviso de pago nunca se aplica dos veces** (`PAGO#<transactionId>` condicional).
- **Un pago con monto distinto al total no se aplica:** queda en "revisar monto" y se avisa al tendero.
- **Un aviso sin monto confiable** (vacío, no numérico, cero o negativo) tampoco se aplica: queda en "revisar monto".
- Si el QR vence, la pantalla sigue atenta 3 minutos más antes de sugerir cobrar otra vez (el banco puede avisar tarde). Si se cancela una venta y aun así llega el pago, la pantalla lo avisa.
- **Un segundo pago** de una venta ya pagada o cancelada se registra como "pago extra" y aparece como alerta en el resumen. Nunca descuenta existencias dos veces.
- Las ventas CoDi que no se pagan vencen solas (sin tareas programadas).

## Los cálculos

**Ahorro frente a tarjeta** (por venta CoDi):

```
comisión evitada = total × 3.99 % × (1 + 16 % IVA)
```

El 3.99 % es una tarifa **de referencia** (la del caso real del tendero) y se cambia con el contexto `cuadre:comision_tarjeta` en `cdk.json`. Supuesto: hoy la API de Pey no cobra comisión. Si el intermediario cobrara en el futuro, el ahorro neto sería la diferencia entre las dos comisiones.

**Pedido sugerido** (revisión periódica con nivel objetivo, el modelo clásico de inventarios cuando el proveedor pasa cada R días):

```
venta(día) = base × f_semana[día] × f_quincena(día)        (lambda/pronostico.py)
base       = promedio de los últimos 14 días completos, ya sin el efecto de semana y quincena
             (los días sin venta cuentan como 0; si la tienda tiene menos historia, se usa la que hay)
f_semana   = cuánto se vende ese día de la semana respecto al promedio (8 semanas de historial)
f_quincena = cuánto más se vende el 15 y fin de mes y los 2 días siguientes
quedará    = max(0, existencia − Σ venta(día) de hoy a la próxima visita)
objetivo   = Σ venta(día) de la visita a la siguiente + colchón (R = días entre visitas, colchón = 2)
pedido     = objetivo − quedará, redondeado hacia arriba a cajas completas
riesgo     = existencia < Σ venta(día) de hoy a la próxima visita + colchón
```

Los factores se "encogen" hacia 1 con pocos datos (3 pseudo-observaciones) y con menos de 3 semanas de historial no se usan: es el promedio simple. Si un patrón es de ±15 % o más, la app se lo cuenta al tendero ("Los sábados vendes 35 % más", "Viene quincena: el pedido ya la cubre").

**Resumen:** ganancia del día = ventas − costo de lo vendido. Las compras a proveedores son dinero que salió de la caja (flujo de efectivo) y no cambian la ganancia del día.

## Simulación de surtido (no son datos de una tienda real)

`python scripts/simular_surtido.py` compara tres formas de pedir con la **misma demanda simulada**: 30 corridas de 90 días con los 13 productos del catálogo de ejemplo, venta aleatoria (Poisson) con más venta en fin de semana y quincena (supuestos), y venta perdida cuando no hay existencia. Todas empiezan con el anaquel bien surtido.

| Forma de pedir | Piezas perdidas | Ganancia perdida | Días-producto sin existencia | Inventario promedio (a costo) |
|---|---|---|---|---|
| Reponer lo vendido ("a ojo") | 202 | $846 | 54 | $5,401 |
| Cuadre, promedio simple | 20 | $111 | 7 | $7,167 |
| Cuadre, semana y quincena | 20 | $113 | 7 | $7,123 |

Lectura honesta: en esta simulación Cuadre deja **86 % menos días sin producto** y recupera unos **$730 de ganancia en 90 días**, a cambio de tener **32 % más inventario** (unos $1,700 a costo). El modelo con semana y quincena empata al promedio simple en faltantes; su ventaja aquí es pequeña (un poco menos de inventario) y, sobre todo, que explica el porqué ("En quincena vendes 28 % más"). Son supuestos, no mediciones: el resultado depende de la demanda y los repartidores que se simulan.

## Datos simulados

Para que el pedido sugerido funcione desde el primer minuto de la demo, `scripts/sembrar_datos.py` carga un catálogo de ejemplo y **6 semanas de ventas simuladas** (con más venta en fin de semana y en quincena, como supuesto, para que el pronóstico tenga patrones que encontrar). Todo lo simulado queda marcado (`simulado = true`) y la app lo dice con estas etiquetas:
- **Resumen:** «(incluye días simulados)» bajo «Este mes conservaste»; en un día simulado, «Este día es simulado: viene del historial de ejemplo, no de ventas reales.»; «(simulado)» junto al promedio; y en la gráfica los días simulados salen con barras rayadas y la leyenda «Rayadas: días simulados».
- **Surtir:** «El pedido se calcula con ventas simuladas de ejemplo mientras juntas tus propias ventas.»
- **Corte de caja:** «Este día tiene datos simulados de ejemplo.» y, en el CSV, la columna «Datos simulados» (Sí/No).

Los precios del catálogo son de ejemplo, salvo el de la Coca-Cola 600 ml, que viene del caso real. Las ventas que se hagan en la demo son reales.

## Pruebas

```powershell
python -m pytest -q
```

Son **343 pruebas** con AWS simulado (moto) y un servidor falso de Pey, sin llamadas reales. Cubren:
- firma del webhook, avisos duplicados, pagos con monto distinto, pagos extra y la carrera entre dos pagos casi simultáneos;
- vencimiento, cancelación y fallas de Pey;
- validaciones de ventas y compras;
- el corte de caja (CoDi aparte) y su exportación a CSV, el historial del día con el estado de cada venta, el recibo y el pedido por WhatsApp;
- Pedidos por WhatsApp: enlace público de solo lectura (Lambda sin permiso de escritura, solo GET y con límite de peticiones) que nunca muestra costos ni existencias;
- que la CLABE de quien paga nunca se guarda, se loguea ni se muestra;
- las fórmulas de resurtido y del resumen (incluido el caso de la Coca: $2.75 contra $1.73);
- la plantilla de CDK (tabla con RETAIN y respaldo, límites de cobro y parámetros).

GitHub Actions las corre en cada push.

---

## Guía de despliegue (Windows, PowerShell)

> Pega los comandos tal cual, uno por uno. Lo que va entre `<...>` lo cambias tú.
> Nunca pegues claves en un chat ni las dejes en capturas de pantalla.

### 0. Requisitos (ya los tienes de Cobrado)

Revisa que estos comandos respondan con un número de versión:

```powershell
python --version        # 3.12 o más nuevo
node --version          # 20 o más nuevo
cdk --version           # si falla: npm install -g aws-cdk
aws --version           # AWS CLI v2
aws sts get-caller-identity   # debe mostrar tu cuenta (usuario cdk-dev); si falla: aws configure
```

La cuenta ya tiene `cdk bootstrap` hecho en us-east-2 por Cobrado. Si alguna vez despliegas en otra cuenta o región, corre primero `cdk bootstrap aws://<número de cuenta>/us-east-2`.

### 1. Preparar la carpeta

```powershell
cd $HOME
Expand-Archive -Path "$HOME\Downloads\cuadre.zip" -DestinationPath "$HOME" -Force
cd $HOME\cuadre
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

Deben pasar todas (el número está en la sección [Pruebas](#pruebas)). Si `Activate.ps1` marca un error de permisos, corre una vez `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` y vuelve a intentarlo.

### 2. Nombre de la tienda y titular

1. En `cdk.json`, cambia `"cuadre:comercio_nombre"` si quieres otro nombre (sale en el concepto del cobro).
2. Crea el archivo del titular (no se sube a GitHub):

```powershell
notepad cdk.context.json
```

Escribe esto con tu nombre **como lo muestra el banco** (el mismo que usaste en Cobrado) y guarda:

```json
{"cuadre:titular_cuenta": "<NOMBRE COMO LO MUESTRA EL BANCO>"}
```

### 3. API key nueva de Pey

En `portal.pey.mx/developers`, crea una API key nueva llamada **CUADRE**, ligada a tu cuenta bancaria real (igual que la de Cobrado). Tiene que ser una key nueva porque cada key admite un solo webhook.

### 4. Secretos en AWS (Parameter Store)

En la consola de AWS (región **us-east-2, Ohio**), ve a **Systems Manager → Parameter Store → Create parameter** y crea estos dos. Para cada uno: tipo **SecureString**, KMS key por defecto, y pega el valor sin espacios.

| Nombre | Valor |
|---|---|
| `/cuadre/pey-api-key` | la API key CUADRE |
| `/cuadre/clave-tienda` | una clave para entrar a la app (mínimo 10 caracteres) |

Para generar una clave al azar en PowerShell:

```powershell
-join ((48..57) + (97..122) | Get-Random -Count 12 | ForEach-Object {[char]$_})
```

### 5. Desplegar

```powershell
cdk deploy
```

Escribe `y` cuando pregunte. Al final copia las salidas: **AppUrl** (la app del tendero), **PeyWebhookUrl** y **WebhookLogs**.

### 6. Webhook de Pey

1. En `portal.pey.mx/developers`, ve al ⚙️ de la key CUADRE, pega **PeyWebhookUrl** y dale **Crear Webhook**.
2. Copia el **secreto** del webhook (empieza con `whsec_`) y créalo en Parameter Store como `/cuadre/pey-webhook-secret` (SecureString).

### 7. Datos de ejemplo

```powershell
python scripts\sembrar_datos.py
```

Carga el catálogo y 6 semanas simuladas. Puedes correrlo otra vez sin problema: no sobrescribe días con ventas reales.

### 8. Prueba real con $0.01

1. Abre **AppUrl** y escribe la clave de la tienda.
2. Toca **«Cobro de prueba · $0.01»** y luego **Cobrar con CoDi**.
3. Escanea el QR con la app de tu banco y paga.
4. En menos de 2 segundos la pantalla se pone verde con «Pago recibido».

Si no cambia, revisa los logs del webhook (el nombre del grupo es la salida **WebhookLogs** de `cdk deploy`):

```powershell
aws logs tail <WebhookLogs> --since 15m --region us-east-2 --format short
```

Si la app dice "Clave de la tienda incorrecta", revisa que exista `/cuadre/clave-tienda` y que la escribiste igual.

---

## Copia para jueces (demo pública)

Es otro despliegue igual, con su propia tabla, su propia API key de Pey y su propia clave, para que quien pruebe la demo no toque los datos del negocio. Se llama `CuadreDemo` y solo se crea si se pide.

1. En `portal.pey.mx/developers`, crea una API key nueva llamada **CUADRE-DEMO** (cada key admite un solo webhook).
2. En Parameter Store (us-east-2) crea, como **SecureString**: `/cuadre-demo/pey-api-key` (la key CUADRE-DEMO) y `/cuadre-demo/clave-tienda` (la clave que les darás a los jueces).
3. `cdk deploy -c demo=si CuadreDemo` y copia **AppUrl** y **PeyWebhookUrl**.
4. Registra **PeyWebhookUrl** en la key CUADRE-DEMO y guarda su secreto como `/cuadre-demo/pey-webhook-secret`.
5. `python scripts\sembrar_datos.py --stack CuadreDemo` para cargar el catálogo y los días simulados.

**Mientras dure la evaluación, córrelo cada mañana** (con el entorno activado y tus credenciales de AWS) para que la copia siempre tenga historial hasta ayer:

```powershell
python scripts\sembrar_datos.py --stack CuadreDemo
```

Rellena solo los días que falten de los últimos 42, **hasta ayer**: nunca escribe hoy, nunca sobrescribe un día que ya tenga ventas (reales o simuladas de otra mañana) y no cambia productos que ya existen. Todo lo que agrega queda marcado como simulado. Si lo corres dos veces el mismo día, la segunda no escribe nada.

`cdk deploy` a secas sigue desplegando solo `CuadreStack`.

## Limitaciones y siguientes pasos

- **Cada tendero necesita su propia cuenta de cobro en Pey**, porque el dinero llega a quien genera el cobro. En la demo, el cobro llega a la cuenta del autor.
- El rival real de CoDi en la tiendita es el **efectivo**, no solo la tarjeta. Frente al efectivo, Cuadre aporta que no hay que dar cambio, que hay menos dinero en la caja y que todo queda registrado. Es el control del tendero, no un reporte a Hacienda.
- Siguientes pasos:
  - estacionalidad real (meses de historia);
  - pagarle al proveedor con CoDi (el proveedor necesitaría su propia cuenta);
  - varios usuarios por tienda.

## Capturas

Las imágenes van en `docs/img/`. Cada una se muestra aquí solo cuando el archivo existe: para agregarla, súbela con ese nombre y quita los `<!--` `-->` de su renglón (una prueba revisa que el README no apunte a imágenes que no existen).

<!-- ![Vender: productos y cuenta](docs/img/01-vender.png) -->
<!-- ![El QR que ve el cliente](docs/img/02-qr-cliente.png) -->
<!-- ![Pago recibido](docs/img/03-pago-recibido.png) -->
<!-- ![Efectivo: cuánto dar de cambio](docs/img/04-efectivo-cambio.png) -->
<!-- ![Surtir: qué pedir al repartidor](docs/img/05-surtir.png) -->
<!-- ![Resumen y corte de caja](docs/img/06-resumen-corte.png) -->

## Código reutilizado

Ver [docs/declaracion-codigo.md](docs/declaracion-codigo.md).
