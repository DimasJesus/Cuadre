"""Pronóstico de venta diaria por producto, con día de la semana y quincena.

Idea (lo que haría un tendero con buena memoria):
- En México se cobra el 15 y el último día del mes; esos días y los dos siguientes se vende más.
- No todos los días de la semana se vende igual (el sábado no es el martes).

Modelo multiplicativo:  venta esperada(día) = base × f_semana[día] × f_quincena(día)

- Los factores salen del historial del propio negocio. Solo cuentan si sobresalen del azar
  (prueba z con varianza de Poisson, |z| ≥ 2.6) y además se "encogen" hacia 1 (K pseudo-
  observaciones), para no inventar patrones con pocos días o con productos de poca venta.
- Con menos de MIN_DIAS_PATRON días de historial no se usan factores: es el promedio simple.
- La base es el promedio de los últimos `ventana` días ya sin el efecto de semana y quincena.

Todo es aritmética simple y explicable: no es una caja negra.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

K = 3                  # pseudo-observaciones para encoger los factores hacia 1
MIN_DIAS_PATRON = 21   # historial mínimo para buscar patrones (3 semanas)
MIN_DIAS_QUINCENA = 4  # días de quincena mínimos en el historial para medir su efecto
NOTABLE = 0.15         # diferencia (±15 %) a partir de la cual se le cuenta al tendero
Z_MIN = 2.6            # el patrón debe sobresalir del azar (z de Poisson, ≈ 1 % de falsa alarma)
LARGO = 56             # días de historial que se miran para los patrones (8 semanas)
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábados", "domingos"]


def es_quincena(d: date) -> bool:
    """Día de pago (15 o fin de mes) y los dos días siguientes."""
    fin_de_mes = (d + timedelta(days=1)).day == 1
    return fin_de_mes or d.day in (1, 2, 15, 16, 17)


@dataclass
class Modelo:
    base: float = 0.0
    dias_usados: int = 0
    f_semana: list[float] = field(default_factory=lambda: [1.0] * 7)
    f_quincena: float = 1.0
    con_patrones: bool = False

    def esperado(self, d: date) -> float:
        return self.base * self.f_semana[d.weekday()] * (self.f_quincena if es_quincena(d) else 1.0)

    def suma(self, desde: date, dias: int) -> float:
        return sum(self.esperado(desde + timedelta(days=i)) for i in range(max(0, dias)))

    def alcanza(self, existencia: float, desde: date, tope: int = 120) -> float | None:
        """Días (con fracción) que dura la existencia vendiendo lo esperado de cada día."""
        if self.base <= 0:
            return None
        resto = float(existencia)
        for i in range(tope):
            e = self.esperado(desde + timedelta(days=i))
            if e >= resto:
                return i + (resto / e if e > 0 else 0)
            resto -= e
        return float(tope)

    def ajustes(self) -> list[dict]:
        """Patrones que vale la pena contar (±15 % o más)."""
        if not self.con_patrones:
            return []
        out = []
        for i, f in enumerate(self.f_semana):
            if abs(f - 1) >= NOTABLE:
                out.append({"tipo": "semana", "dia": DIAS[i], "pct": round((f - 1) * 100)})
        if abs(self.f_quincena - 1) >= NOTABLE:
            out.append({"tipo": "quincena", "pct": round((self.f_quincena - 1) * 100)})
        return out


def _encoger(proporcion: float, n: int) -> float:
    return (n * proporcion + K) / (n + K)


def _factor(suma: float, n: int, media_esperada: float) -> float:
    """Factor del grupo (sábados, quincena...) solo si se distingue del azar; si no, 1.

    Con ventas de pocas piezas el azar pesa mucho: un miércoles flojo no es un patrón.
    Se compara lo vendido en el grupo con lo esperado (z de Poisson) y luego se encoge."""
    esperado = n * media_esperada
    if n == 0 or esperado <= 0:
        return 1.0
    z = (suma - esperado) / esperado ** 0.5
    if abs(z) < Z_MIN:
        return 1.0
    return _encoger(suma / esperado, n)


def ajustar(datos: dict[str, int], hoy: date, ventana: int) -> Modelo:
    """datos = {fecha ISO: unidades} de días anteriores a hoy (faltantes = 0 desde el primero)."""
    ayer = hoy - timedelta(days=1)
    fechas = [date.fromisoformat(k) for k in datos if date.fromisoformat(k) <= ayer]
    if not fechas:
        return Modelo()
    primero = max(min(fechas), hoy - timedelta(days=LARGO))
    dias = [primero + timedelta(days=i) for i in range((ayer - primero).days + 1)]
    u = {d: float(datos.get(d.isoformat(), 0)) for d in dias}
    recientes = dias[-ventana:]
    promedio = sum(u.values()) / len(dias)
    if promedio <= 0:
        return Modelo(dias_usados=len(recientes))
    if len(dias) < MIN_DIAS_PATRON:
        return Modelo(base=sum(u[d] for d in recientes) / len(recientes), dias_usados=len(recientes))

    m = Modelo(dias_usados=len(recientes), con_patrones=True)
    q = [u[d] for d in dias if es_quincena(d)]
    nq = [u[d] for d in dias if not es_quincena(d)]
    if len(q) >= MIN_DIAS_QUINCENA and nq and sum(nq) > 0:
        m.f_quincena = _factor(sum(q), len(q), sum(nq) / len(nq))
    sin_q = {d: u[d] / (m.f_quincena if es_quincena(d) else 1.0) for d in dias}
    media = sum(sin_q.values()) / len(dias)
    crudos = []
    for w in range(7):
        vals = [sin_q[d] for d in dias if d.weekday() == w]
        crudos.append(_factor(sum(vals), len(vals), media) if vals else 1.0)
    escala = sum(crudos) / 7                      # que el promedio de la semana sea 1
    m.f_semana = [f / escala for f in crudos]
    m.base = sum(sin_q[d] / m.f_semana[d.weekday()] for d in recientes) / len(recientes)
    return m
