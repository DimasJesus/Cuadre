"""Arma lambda/pagina.html a partir de web/pagina.src.html (la versión legible).

Pasos: incrusta las fuentes (WOFF2 en data: URI) y comprime el CSS (csso) y el JavaScript
(terser) para que la página pese menos. La página se sigue sirviendo como UN solo archivo,
sin nada externo.

Uso (desde la raíz del repo):
    cd web && npm ci && cd ..
    python web/construir.py                  # versión comprimida (la que se despliega)
    python web/construir.py --sin-comprimir  # misma página sin comprimir, para depurar
"""
import base64
import re
import subprocess
import sys
import tempfile
from pathlib import Path

WEB = Path(__file__).resolve().parent
FUENTES = WEB / "fuentes"
MARCADORES = ("{{COMERCIO}}", "{{TITULAR_JS}}", "{{COMISION}}", "{{IVA}}", "{{TITULAR}}", "{{AVISO_JURADO}}")

fuentes = [("Bricolage Grotesque", 700, "brico-700.woff2"),
           ("Atkinson Hyperlegible Next", 400, "atk-400.woff2"),
           ("Atkinson Hyperlegible Next", 700, "atk-700.woff2"),
           ("Cuadre Cifras", 400, "cifras-400.woff2"),
           ("Cuadre Cifras", 700, "cifras-700.woff2")]
css = ["/* Fuentes incrustadas (subconjunto latino). Licencia SIL Open Font License 1.1 (web/fuentes/OFL-*.txt).\n"
       "   Bricolage Grotesque (también las cifras y el signo $ del texto): Copyright 2022 The Bricolage Grotesque Project Authors.\n"
       "   Atkinson Hyperlegible Next: Copyright 2020-2024 The Atkinson Hyperlegible Next Project Authors. */"]
for fam, peso, arch in fuentes:
    b64 = base64.b64encode((FUENTES / arch).read_bytes()).decode()
    rango = " unicode-range: U+0024, U+0030-0039;" if fam == "Cuadre Cifras" else ""
    css.append(f'@font-face {{ font-family: "{fam}"; font-style: normal; font-weight: {peso}; font-display: swap;{rango} '
               f'src: url(data:font/woff2;base64,{b64}) format("woff2"); }}')

src = (WEB / "pagina.src.html").read_text(encoding="utf-8")
assert src.count("/*@FUENTES@*/") == 1


def _min(tipo: str, texto: str) -> str:
    """Comprime CSS o JS con web/minificar.js (necesita `npm ci` dentro de web/)."""
    with tempfile.TemporaryDirectory() as d:
        e, o = Path(d) / "e", Path(d) / "o"
        e.write_text(texto, encoding="utf-8")
        subprocess.run(["node", str(WEB / "minificar.js"), tipo, str(e), str(o)], check=True)
        return o.read_text(encoding="utf-8")


if "--sin-comprimir" not in sys.argv:
    def css_bloque(m):
        partes = m.group(1).split("/*@FUENTES@*/")
        return "<style>" + "/*@FUENTES@*/".join(_min("css", x) for x in partes) + "</style>"
    src = re.sub(r"<style>(.*?)</style>", css_bloque, src, flags=re.S)

    def js_bloque(m):
        # El titular va en su propia línea, fuera del código comprimido, para que siempre sea
        # una cadena JSON aislada (el servidor la escapa con _js()).
        decl = "  var TITULAR = {{TITULAR_JS}};"
        js = m.group(1)
        assert js.count(decl) == 1
        return "<script>\nvar TITULAR = {{TITULAR_JS}};\n" + _min("js", js.replace(decl, "")) + "\n</script>"
    src = re.sub(r"<script>(.*?)</script>", js_bloque, src, flags=re.S)

out = src.replace("/*@FUENTES@*/", "\n".join(css))
args = [a for a in sys.argv[1:] if not a.startswith("--")]
dest = Path(args[0]) if args else WEB.parent / "lambda" / "pagina.html"
dest.write_text(out, encoding="utf-8")
sueltos = [l for l in out.splitlines() if "{{" in l and not any(m in l for m in MARCADORES)][:3]
print(f"{dest.name}: {len(out.encode()) / 1024:.1f} KB; '{{{{' fuera de marcadores: {sueltos}")
