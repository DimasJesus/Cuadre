"""Venta por voz: convierte lo que dijo el tendero en líneas de la cuenta.

El reconocimiento de voz lo hace el navegador del celular (Chrome en Android, Safari en iPhone);
aquí solo llega el texto. La interpretación es con reglas y el catálogo del propio negocio:
- Cantidades en número o en palabra ("dos", "una docena", "un par").
- Productos por las palabras de su nombre, con plurales y apodos comunes ("coca", "chescos").
- Si una frase encaja igual de bien con dos productos, NO se adivina: se regresan las opciones.
La voz nunca cobra: solo arma la cuenta y el tendero la revisa antes de cobrar.
"""
from __future__ import annotations

import re
import unicodedata

NUMEROS = {
    "un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6,
    "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13,
    "catorce": 14, "quince": 15, "dieciseis": 16, "diecisiete": 17, "dieciocho": 18,
    "diecinueve": 19, "veinte": 20, "treinta": 30, "par": 2, "docena": 12,
}
# Números que forman parte del nombre ("de seiscientos", "de dos litros").
TAMANOS = {"cien": "100", "doscientos": "200", "trescientos": "300", "cuatrocientos": "400",
           "quinientos": "500", "seiscientos": "600", "setecientos": "700", "ochocientos": "800",
           "novecientos": "900", "mil": "1000", "medio": "05"}
APODOS = {"coca": "cocacola", "cocas": "cocacola", "refresco": "cocacola", "chesco": "cocacola",
          "litro": "l", "litros": "l", "lt": "l", "kilo": "kg", "kilos": "kg", "kilogramo": "kg",
          "mililitros": "ml", "sabritas": "papas", "huevos": "huevo", "blanquillos": "huevo"}
RELLENO = {"de", "del", "la", "las", "el", "los", "y", "con", "a", "al", "unas", "unos",
           "me", "da", "das", "dame", "pon", "ponme", "agrega", "agregame", "tambien", "mas",
           "otra", "otro", "por", "favor", "porfa", "pieza", "piezas", "paquete", "paquetes",
           "bolsa", "bolsas", "lata", "latas", "botella", "botellas", "en", "grande", "chica"}
SEPARADORES = re.compile(r"\s*(?:,|;|\by\b|\bmas\b|\btambien\b|\bademas\b)\s*")


def _plano(texto: str) -> str:
    t = unicodedata.normalize("NFKD", str(texto or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.replace("coca-cola", "cocacola").replace("coca cola", "cocacola")
    return re.sub(r"[^a-z0-9ñ,; ]+", " ", t)


def _raiz(palabra: str) -> str:
    """Singular aproximado: 'papas' -> 'papa', 'latas' -> 'lata', 'panes' -> 'pan'."""
    if len(palabra) > 4 and palabra.endswith("es") and not palabra.endswith("ies"):
        return palabra[:-2]
    if len(palabra) > 3 and palabra.endswith("s"):
        return palabra[:-1]
    return palabra


def _tokens(texto: str) -> list[str]:
    out = []
    for w in _plano(texto).split():
        w = APODOS.get(w, TAMANOS.get(w, w))
        if w in RELLENO:
            continue
        out.append(_raiz(w))
    return out


def _tokens_producto(nombre: str) -> set[str]:
    # "Coca-Cola 600 ml" -> {cocacola, 600, ml}; "1 L" -> {1, l}
    t = set(_tokens(nombre))
    return t | {re.sub(r"\d+", "", x) for x in t if re.match(r"\d+[a-z]+$", x)} - {""}


def _puntaje(frase: set[str], prod: set[str]) -> float:
    if not frase or not prod:
        return 0.0
    comunes = frase & prod
    parciales = sum(1 for f in frase - comunes for p in prod if len(f) >= 4 and (p.startswith(f) or f.startswith(p)))
    return (len(comunes) + 0.6 * parciales) / len(frase)


def interpretar(texto: str, catalogo: list[dict]) -> dict:
    """catalogo: [{"id", "nombre"}...]. Regresa {"lineas": [{"id", "cantidad"}],
    "dudas": [{"frase", "cantidad", "opciones": [ids]}], "no_entendido": [frases]}."""
    lineas: dict[str, int] = {}
    dudas, no_entendido = [], []
    prods = [(p["id"], _tokens_producto(p["nombre"])) for p in catalogo]
    for frase in filter(None, (f.strip() for f in SEPARADORES.split(_plano(texto)[:500]))):
        palabras = frase.split()
        cantidad, por_docena = 1, False
        if palabras and (palabras[0].isdigit() or palabras[0] in NUMEROS):
            cantidad = int(palabras[0]) if palabras[0].isdigit() else NUMEROS[palabras[0]]
            palabras = palabras[1:]
            if palabras and palabras[0] == "docena":      # "una docena de huevos"
                cantidad *= 12
                palabras, por_docena = palabras[1:], True
        cantidad = max(1, min(cantidad, 99))
        buscadas = set(_tokens(" ".join(palabras)))
        if not buscadas:
            continue
        puntos = sorted(((_puntaje(buscadas, t), pid) for pid, t in prods), reverse=True)
        mejor = puntos[0][0] if puntos else 0
        if mejor < 0.5:
            no_entendido.append(" ".join(palabras))
            continue
        empatados = [pid for s, pid in puntos if s >= mejor - 1e-9]
        if por_docena and any("kg" in t for pid, t in prods if pid == empatados[0]):
            no_entendido.append(frase)       # una docena no son 12 kg: que lo pese el tendero
            continue
        if len(empatados) == 1:
            lineas[empatados[0]] = lineas.get(empatados[0], 0) + cantidad
        else:
            dudas.append({"frase": " ".join(palabras), "cantidad": cantidad, "opciones": empatados[:4]})
    return {"lineas": [{"id": k, "cantidad": v} for k, v in lineas.items()],
            "dudas": dudas, "no_entendido": no_entendido}
