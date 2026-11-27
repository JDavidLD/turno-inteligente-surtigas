"""Teoría de colas: Erlang C (M/M/c) para dimensionar asesores por franja.

Se usa el enfoque SIPP (stationary independent period-by-period): cada franja de 30 min
se trata como un sistema M/M/c estacionario con la tasa de llegadas pronosticada.
"""
from __future__ import annotations

import math

import numpy as np

from . import config


def erlang_c(c: int, a: float) -> float:
    """Probabilidad de esperar (Erlang C). a = carga ofrecida en erlangs = λ·AHT."""
    if c <= 0:
        return 1.0
    if a >= c:
        return 1.0
    # Forma estable: usar Erlang B recursivo
    b = 1.0
    for k in range(1, c + 1):
        b = a * b / (k + a * b)
    return c * b / (c - a * (1 - b))


def nivel_servicio(c: int, lam_min: float, aht_min: float, t_obj_min: float) -> float:
    """P(espera ≤ t_obj) en un M/M/c."""
    a = lam_min * aht_min
    if c <= 0:
        return 0.0 if lam_min > 0 else 1.0
    if a >= c:
        return 0.0
    pw = erlang_c(c, a)
    return 1 - pw * math.exp(-(c - a) * t_obj_min / aht_min)


def espera_promedio(c: int, lam_min: float, aht_min: float) -> float:
    """Espera media en cola (min) de un M/M/c; inf si el sistema está saturado."""
    a = lam_min * aht_min
    if lam_min <= 0:
        return 0.0
    if c <= 0 or a >= c:
        return math.inf
    return erlang_c(c, a) * aht_min / (c - a)


def asesores_requeridos(llegadas_slot: float, aht_min: float,
                        t_obj_min: float = config.ESPERA_OBJETIVO_MIN,
                        meta: float = config.NIVEL_SERVICIO,
                        c_max: int = 30) -> int:
    """Mínimo de asesores para cumplir la meta de nivel de servicio en una franja."""
    if llegadas_slot <= 0.05:
        return 0
    lam = llegadas_slot / config.SLOT_MIN
    c = max(1, math.ceil(lam * aht_min))
    while c < c_max and nivel_servicio(c, lam, aht_min, t_obj_min) < meta:
        c += 1
    return c


def requeridos_vector(llegadas: np.ndarray, aht_min: float, **kw) -> np.ndarray:
    return np.array([asesores_requeridos(x, aht_min, **kw) for x in llegadas], dtype=int)
