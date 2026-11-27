"""Simulación de eventos discretos de una sala de atención (FIFO, c(t) asesores).

A diferencia de Erlang C, la simulación arrastra la fila de una franja a la siguiente,
que es lo que pasa en las oficinas saturadas (ej. Cartagena en la primera hora).

Cada asesor i está disponible en la franja s si i < c[s]. Un asesor que sale (almuerzo,
fin de turno) termina al cliente que está atendiendo. El cliente que llega espera al
primer asesor que quede libre (orden de llegada).
"""
from __future__ import annotations

import numpy as np

from . import config

SLOT = config.SLOT_MIN


def _proximo_disponible(t: float, i: int, cap: np.ndarray) -> float | None:
    """Primer instante ≥ t en que el asesor i está disponible."""
    s = int(t // SLOT)
    n = len(cap)
    if s >= n:
        return None
    if i < cap[s]:
        return t
    for k in range(s + 1, n):
        if i < cap[k]:
            return float(k * SLOT)
    return None


def simular_dia(llegadas_min: np.ndarray, cap: np.ndarray, servicios_min: np.ndarray) -> dict:
    """Simula un día.

    llegadas_min: minutos desde las 07:30 (ordenados).
    cap: asesores disponibles por franja.
    servicios_min: duración de atención de cada cliente (mismo largo que llegadas).
    Devuelve esperas por cliente (nan si nadie lo atendió en la jornada) y resumen.
    """
    cap = np.asarray(cap, dtype=int)
    c_max = int(cap.max()) if len(cap) else 0
    libre = np.zeros(c_max)
    esperas = np.full(len(llegadas_min), np.nan)
    ocupado = 0.0
    for j, (t0, d) in enumerate(zip(llegadas_min, servicios_min)):
        mejor, mejor_i = None, -1
        for i in range(c_max):
            t = _proximo_disponible(max(t0, libre[i]), i, cap)
            if t is not None and (mejor is None or t < mejor):
                mejor, mejor_i = t, i
        if mejor is None:
            continue
        esperas[j] = mejor - t0
        libre[mejor_i] = mejor + d
        ocupado += d
    ok = ~np.isnan(esperas)
    horas_cap = cap.sum() * SLOT / 60
    return {
        "esperas": esperas,
        "espera_prom": float(np.nanmean(esperas)) if ok.any() else 0.0,
        "espera_p90": float(np.nanpercentile(esperas, 90)) if ok.any() else 0.0,
        "en_meta_pct": float((esperas[ok] <= config.ESPERA_OBJETIVO_MIN).mean() * 100) if ok.any() else 100.0,
        "sin_atender": int((~ok).sum()),
        "utilizacion_pct": float(ocupado / 60 / horas_cap * 100) if horas_cap else 0.0,
    }


def generar_llegadas(esperadas_por_slot: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Llegadas Poisson no homogéneas (tasa constante dentro de cada franja)."""
    out = []
    for s, lam in enumerate(esperadas_por_slot):
        k = rng.poisson(max(lam, 0))
        out.append(s * SLOT + np.sort(rng.uniform(0, SLOT, k)))
    return np.concatenate(out) if out else np.array([])


def simular_escenario(esperadas_por_slot, cap, muestras_servicio_min, n_rep: int = 30,
                      semilla: int = 7) -> dict:
    """Promedia n_rep réplicas con llegadas Poisson y tiempos de servicio remuestreados."""
    rng = np.random.default_rng(semilla)
    res = []
    for _ in range(n_rep):
        ll = generar_llegadas(np.asarray(esperadas_por_slot), rng)
        sv = rng.choice(muestras_servicio_min, size=len(ll), replace=True)
        res.append(simular_dia(ll, cap, sv))
    return {k: float(np.mean([r[k] for r in res])) for k in
            ("espera_prom", "espera_p90", "en_meta_pct", "sin_atender", "utilizacion_pct")}
