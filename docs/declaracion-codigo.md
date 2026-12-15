# Declaración de código previo y de terceros (sección 9.2 de las reglas)

## Qué se reutilizó

Cuadre reutiliza piezas de **Cobrado**, otro proyecto mío que también se construyó durante el Periodo de Construcción de este Hackatón (diciembre de 2026) y que se entrega por separado. Son proyectos distintos: Cobrado cobra pedidos de tiendas Shopify y Cuadre es la app de mostrador de una tiendita.

| Archivo de Cuadre | Origen | Cambios |
|---|---|---|
| `lambda/signature.py` | Cobrado | Sin cambios (verificación Standard Webhooks) |
| `lambda/http_utils.py` | Cobrado | Sin cambios |
| `lambda/config.py` | Cobrado | Prefijo de SSM `/cuadre` |
| `lambda/pey_client.py` | Cobrado | Lectura de la metadata `venta` y numRef por número de venta |
| `tests/unit/test_pey_signature.py` | Cobrado | Sin cambios |
| Estructura del stack de CDK, `cdk.json` y flujo de GitHub Actions | Cobrado | Adaptados a Cuadre |

## Qué se construyó para Cuadre (6 dic 2026 en adelante)

- La lógica de negocio (`lambda/tienda.py`): ventas, aplicación atómica de pagos, existencias, resurtido por revisión periódica, compras como gasto, resumen del día, corte de caja, historial de ventas, catálogo editable con categorías y servicios, y el enlace del celular como escáner.
- La API del tendero (`lambda/api.py`) y el webhook (`lambda/webhook.py`).
- La página del tendero (fuente legible en `web/pagina.src.html`, armada en `lambda/pagina.html` con `web/construir.py`): Vender, Surtir, Resumen e Inventario. Rediseño completo del 7 dic 2026 (sistema de diseño propio, íconos SVG y logotipo dibujados para Cuadre).
- El stack `CuadreStack`, el script de datos simulados y las pruebas del flujo completo.
- La integración con la API de Pey (`/codi/qr`, `/codi/pn` y webhooks), que es nueva para este proyecto: tiene su propia API key, su propio webhook y su propia lógica de aplicación de pagos.
- La copia para jueces (`CuadreDemo`), con su propia tabla, API key y clave.
- El recibo de cada venta para compartir con el cliente.
- Pedidos por WhatsApp: enlace público de solo lectura con su propia Lambda (`lambda/catalogo.py` y `lambda/catalogo.html`).
- El dictado de la venta por voz: el navegador convierte la voz en texto y `lambda/voz.py` lo interpreta solo con el catálogo.
- La exportación del corte de caja a CSV.
- El relleno diario de datos simulados (`scripts/sembrar_datos.py`): solo agrega los días que faltan hasta ayer, sin tocar días con ventas.

## Terceros

- AWS CDK y boto3 (Apache 2.0) y moto (Apache 2.0, solo en pruebas).
- Fuentes tipográficas incrustadas en la página (subconjunto latino, licencia SIL Open Font License 1.1, tomadas de los paquetes de npm de Fontsource):
  - Bricolage Grotesque, Copyright 2022 The Bricolage Grotesque Project Authors.
  - Atkinson Hyperlegible Next, Copyright 2020-2024 The Atkinson Hyperlegible Next Project Authors.
- Herramientas de construcción, solo para comprimir la página (no viajan en ella): terser (BSD-2-Clause) y csso (MIT), instaladas con `npm ci` dentro de `web/`. Las fuentes se recortaron con fontTools (MIT).
- No se usa código de otras personas.
