"""Generador automático de la malla diaria (motor de asignación) con OR-Tools CP-SAT.

Para un día y un grupo de asesores disponibles decide:
  1. a qué hora almuerza cada asesor (bloque de 1 h entre 11:00 y 14:00, escalonado), y
  2. en cada franja de 30 min, a qué oficina atiende cada asesor: su oficina base
     (presencial) o la fila de otra oficina (atención virtual / redistribución).

Objetivo (en este orden de importancia):
  - minimizar los minutos totales de espera esperados en la red: Erlang C dentro de cada
    bloque + un modelo de fluido que arrastra la fila no atendida al bloque siguiente;
  - equidad entre oficinas: la fila arrastrada por encima de 15 clientes cuesta el doble,
    para que el motor no "sacrifique" una sede grande (ej. Cartagena) en favor de otras;
  - evitar cambios innecesarios (cada franja en virtual y cada cambio de oficina cuesta);
  - repartir la carga de reasignaciones entre asesores (equidad).

Reglas duras:
  - todo asesor almuerza 1 h (lunes a jueves; el viernes es jornada corta, sin almuerzo);
  - una oficina nunca se queda sin al menos uno de sus asesores base presencial;
    a lo sumo la mitad de sus asesores base pueden estar prestados a la vez, y entre
    almuerzos y préstamos siempre queda al menos la mitad atendiendo en la oficina;
    una oficina con un solo asesor no presta;
  - un asesor no puede pasar más de MAX_SLOTS_VIRTUALES franjas en virtual al día.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass

import numpy as np
from ortools.sat.python import cp_model

from . import colas, config

MAX_SLOTS_VIRTUALES = 18     # se permite apoyar otra oficina la jornada completa (hoy ya ocurre)
COSTO_SLOT_VIRTUAL = 3.0     # minutos-cliente equivalentes
COSTO_CAMBIO = 8.0
# Recursos del optimizador. En servidores pequeños (ej. Render gratis: 512 MB y una fracción de CPU)
# usar 1 hilo y un tope de tiempo de reloj: con 1 hilo y 5 s la malla queda prácticamente igual
# que con 8 hilos, y 8 hilos en un solo núcleo usan más del doble de memoria.
MAX_DESTINOS = int(os.getenv("MAX_DESTINOS", "4"))
SOLVER_HILOS = int(os.getenv("SOLVER_HILOS", "1"))
SOLVER_SEGUNDOS = float(os.getenv("SOLVER_SEGUNDOS", "8"))
SOLVER_DETERMINISTA = os.getenv("SOLVER_DETERMINISTA", "0") == "1"   # solo para el pipeline de evaluación

COSTO_VARIACION = 40.0       # por cada asesor de más o de menos en una oficina entre bloques
BLOQUEAR_RIESGO = False      # True: una oficina en riesgo nunca presta asesores
MAX_FRACCION_PRESTADA = 0.5  # a lo sumo la mitad de los asesores base de una oficina prestados a la vez
UMBRAL_FILA_LARGA = 15      # clientes; por encima, la fila arrastrada cuesta el doble (equidad entre oficinas)


def costo_espera(llegadas: float, c: int, aht: float, minutos: float = 60.0) -> float:
    """Minutos-cliente de espera esperados en un bloque de `minutos` con c asesores.

    Erlang C mientras el sistema es estable (ρ < 0.95). Si se satura, la fila crece: se usa
    una aproximación de fluido (los clientes que no alcanzan a ser atendidos esperan, en
    promedio, medio bloque más el tiempo para despachar el exceso). Es decreciente en c y
    no tiene tope, para que el optimizador nunca "abandone" una oficina saturada.
    """
    if llegadas <= 0:
        return 0.0
    lam = llegadas / minutos
    a = lam * aht
    if c > 0 and a < 0.95 * c:
        return llegadas * colas.espera_promedio(c, lam, aht)
    # Fluido: capacidad útil 0.95c; exceso de trabajo (min-asesor) en el bloque
    cap = 0.95 * c
    w_lim = colas.espera_promedio(c, lam * 0.95 * c / a, aht) if c > 0 else 0.0
    exceso_clientes = llegadas * (1 - cap / a)
    espera_exceso = minutos / 2 + (exceso_clientes * aht / max(cap, 0.5))
    return llegadas * min(w_lim, 60) + exceso_clientes * espera_exceso


def costo_bloque(llegadas: float, c: int, aht: float, minutos: float = 60.0, tope: float = 30.0) -> float:
    """Espera dentro del bloque (min-cliente) con Erlang C, acotada a `tope` por cliente.

    La parte que excede la capacidad la captura el término de fila arrastrada (fluido).
    """
    if llegadas <= 0:
        return 0.0
    lam = llegadas / minutos
    if c <= 0:
        return llegadas * tope
    return llegadas * min(colas.espera_promedio(c, lam, aht), tope)


@dataclass
class Asesor:
    codigo: str
    base: str


@dataclass
class ResultadoMalla:
    almuerzo: dict              # asesor -> slot de inicio (o None)
    asignacion: dict            # asesor -> lista[oficina] por franja ('' = almuerzo)
    capacidad: dict             # oficina -> np.array asesores por franja
    costo_espera: float | None
    estado: str


def generar_malla(asesores: list[Asesor], demanda: dict[str, np.ndarray], aht: dict[str, float],
                  n_slots: int, almuerzo: bool = True, tiempo_s: float | None = None,
                  semilla: int = 0, historial: dict | None = None,
                  fijo: dict | None = None) -> ResultadoMalla:
    """historial: bloques virtuales acumulados por asesor en la semana (equidad/rotación).
    fijo: {asesor: [oficina o '' por franja]} para franjas que ya ocurrieron (re-planeación
          intradía): esas franjas no se cambian.

    demanda: llegadas esperadas por franja de 30 min. La decisión se toma por bloques de 1 h."""
    B = config.SLOTS_POR_BLOQUE
    nb = math.ceil(n_slots / B)
    oficinas = sorted(demanda)
    dem_b = {o: np.array([float(np.sum(demanda[o][b * B:(b + 1) * B])) for b in range(nb)]) for o in oficinas}
    m = cp_model.CpModel()
    base_de = {a.codigo: a.base for a in asesores}
    n_base = {o: sum(1 for a in asesores if a.base == o) for o in oficinas}

    # Destinos de apoyo: las MAX_DESTINOS oficinas con más carga por asesor propio. Limitarlos
    # reduce el modelo a menos de la mitad y el optimizador responde rápido en servidores lentos.
    carga_rel = {o: dem_b[o].sum() * aht[o] / 60 / max(n_base[o], 0.5) for o in oficinas}
    destinos = sorted(oficinas, key=lambda o: -carga_rel[o])[:MAX_DESTINOS]
    # Oficina en riesgo en un bloque: su carga esperada supera el 85 % de sus asesores base.
    # Una oficina en riesgo no presta asesores en ese bloque (la fila se arrastraría).
    en_riesgo = {(o, b): dem_b[o][b] * aht[o] / (B * config.SLOT_MIN) > 0.85 * max(n_base[o] - 0.5, 0.5)
                 for o in oficinas for b in range(nb)}

    # --- almuerzo (por bloque) ---
    opciones = [k // B for k in config.INICIOS_ALMUERZO if k + config.DURACION_ALMUERZO_SLOTS <= n_slots] if almuerzo else []
    L, trabaja = {}, {}
    for a in asesores:
        for k in opciones:
            L[a.codigo, k] = m.NewBoolVar("")
        if opciones:
            m.AddExactlyOne(L[a.codigo, k] for k in opciones)
        for b in range(nb):
            trabaja[a.codigo, b] = (1 - L[a.codigo, b]) if (a.codigo, b) in L else 1

    # --- asignación por bloque ---
    y = {}
    por_asesor, por_oficina_bloque = {}, {}
    for a in asesores:
        posibles = [a.base] + [o for o in destinos if o != a.base]
        for b in range(nb):
            vs = []
            for o in posibles:
                v = m.NewBoolVar("")
                y[a.codigo, o, b] = v
                vs.append(v)
                por_oficina_bloque.setdefault((o, b), []).append(v)
                if o != a.base:
                    por_asesor.setdefault(a.codigo, []).append(v)
            m.Add(sum(vs) == trabaja[a.codigo, b])

    # Franjas ya ejecutadas (re-planeación): se respetan
    for c, fila in (fijo or {}).items():
        for s_, o in enumerate(fila):
            b = s_ // B
            if s_ % B or b >= nb:
                continue
            if o == "":
                if (c, b) in L:
                    m.Add(L[c, b] == 1)
            elif (c, o, b) in y:
                m.Add(y[c, o, b] == 1)

    max_bloques_virt = MAX_SLOTS_VIRTUALES // B
    cambios = []
    for a in asesores:
        vs_a = por_asesor.get(a.codigo, [])
        if vs_a:
            m.Add(sum(vs_a) <= max_bloques_virt)
        for o in destinos:
            if o == a.base:
                continue
            for b in range(1, nb):
                ch = m.NewBoolVar("")
                m.Add(ch >= y[a.codigo, o, b] - y[a.codigo, o, b - 1])
                cambios.append(ch)

    for o in oficinas:
        miembros = [a.codigo for a in asesores if a.base == o]
        for b in range(nb):
            salen = [y[c, o2, b] for c in miembros for o2 in destinos if o2 != o and (c, o2, b) in y]
            if not salen:
                continue
            if n_base[o] <= 1 or (BLOQUEAR_RIESGO and en_riesgo[o, b]):
                m.Add(sum(salen) == 0)          # no presta asesores
            else:
                # siempre queda al menos un asesor base presencial (aun en almuerzos)
                m.Add(sum(y[c, o, b] for c in miembros) >= 1)
                m.Add(sum(salen) <= max(1, int(MAX_FRACCION_PRESTADA * n_base[o])))
                # entre almuerzos y préstamos, al menos la mitad de la oficina sigue atendiendo en ella
                m.Add(sum(y[c, o, b] for c in miembros) >= math.ceil(n_base[o] / 2))

    escala = 10
    costo_total = []
    for o in oficinas:
        fila_prev = None            # fila arrastrada (décimas de cliente) al final del bloque anterior
        n_prev = None
        for b in range(nb):
            asign = por_oficina_bloque.get((o, b), [])
            minutos = min(B, n_slots - b * B) * config.SLOT_MIN
            lleg = dem_b[o][b]
            n = m.NewIntVar(0, len(asign), "")
            m.Add(n == sum(asign))
            # malla estable: cada cambio en el número de asesores de una oficina entre bloques cuesta
            if n_prev is not None:
                dif = m.NewIntVar(0, 50, "")
                m.AddAbsEquality(dif, n - n_prev)
                costo_total.append(dif * int(COSTO_VARIACION * escala))
            n_prev = n
            # (1) espera dentro del bloque (Erlang C, acotada): tabla por nº de asesores
            tabla = [int(round(costo_bloque(lleg, c, aht[o], minutos) * escala)) for c in range(len(asign) + 1)]
            cv = m.NewIntVar(0, max(tabla), "")
            m.AddElement(n, tabla, cv)
            costo_total.append(cv)
            # (2) modelo de fluido: lo que no alcanza a atenderse pasa al siguiente bloque
            cap_u = int(round(10 * 0.95 * minutos / aht[o]))     # décimas de cliente por asesor
            arr_u = int(round(10 * lleg))
            fila = m.NewIntVar(0, 10 * 2000, "")
            m.Add(fila >= (fila_prev if fila_prev is not None else 0) + arr_u - cap_u * n)
            costo_total.append(fila * int(60))                     # cada cliente arrastrado espera ~1 bloque
            if UMBRAL_FILA_LARGA:
                ex = m.NewIntVar(0, 10 * 2000, "")
                m.Add(ex >= fila - 10 * UMBRAL_FILA_LARGA)
                costo_total.append(ex * int(60))
            fila_prev = fila

    max_v = m.NewIntVar(0, max_bloques_virt, "max_v")
    for a in asesores:
        if por_asesor.get(a.codigo):
            m.Add(max_v >= sum(por_asesor[a.codigo]))
    historial = historial or {}
    costo_virt = []
    for c, vs in por_asesor.items():
        peso = int((COSTO_SLOT_VIRTUAL * B + 2 * historial.get(c, 0)) * escala)
        costo_virt.extend(peso * v for v in vs)

    m.Minimize(sum(costo_total)
               + sum(costo_virt)
               + int(COSTO_CAMBIO * escala) * sum(cambios)
               + 5 * escala * max_v)

    # Pista de arranque: cada asesor en su oficina, almuerzos rotados. Es una malla válida,
    # así el optimizador tiene solución desde el primer instante aunque la CPU sea lenta.
    base_alm = _almuerzos_rotados(asesores, opciones)
    for a in asesores:
        for k in opciones:
            m.AddHint(L[a.codigo, k], int(base_alm[a.codigo] == k))
        for b in range(nb):
            for o in dict.fromkeys([a.base] + destinos):     # sin repetir: una pista por variable
                if (a.codigo, o, b) in y:
                    m.AddHint(y[a.codigo, o, b], int(o == a.base and base_alm[a.codigo] != b))

    solver = cp_model.CpSolver()
    tiempo_s = SOLVER_SEGUNDOS if tiempo_s is None else tiempo_s
    if SOLVER_DETERMINISTA:
        solver.parameters.max_deterministic_time = tiempo_s   # reproducible, pero sin tope de reloj
    else:
        solver.parameters.max_time_in_seconds = tiempo_s      # tope de reloj: nunca se cuelga
    solver.parameters.num_workers = SOLVER_HILOS
    solver.parameters.random_seed = semilla
    st = solver.Solve(m)
    estado = solver.StatusName(st)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        if fijo or st != cp_model.UNKNOWN:
            raise RuntimeError(f"No se encontró malla factible: {estado}")
        # Sin tiempo para optimizar: se entrega la malla base (válida) en lugar de fallar
        return _malla_base(asesores, oficinas, base_alm, n_slots, B, estado)

    alm, asig = {}, {}
    cap = {o: np.zeros(n_slots, dtype=int) for o in oficinas}
    for a in asesores:
        kb = next((k for k in opciones if solver.Value(L[a.codigo, k])), None)
        alm[a.codigo] = None if kb is None else kb * B
        fila = []
        for s in range(n_slots):
            b = s // B
            o_s = next((o for o in [a.base] + destinos if (a.codigo, o, b) in y and solver.Value(y[a.codigo, o, b])), "")
            if o_s:
                cap[o_s][s] += 1
            fila.append(o_s)
        asig[a.codigo] = fila
    return ResultadoMalla(alm, asig, cap, solver.ObjectiveValue() / escala, estado)


def explicar(res: ResultadoMalla, asesores: list[Asesor], demanda: dict, aht: dict) -> list[dict]:
    """Texto legible de cada reasignación virtual (transparencia para el colaborador)."""
    salida = []
    for a in asesores:
        fila = res.asignacion[a.codigo]
        s = 0
        while s < len(fila):
            o = fila[s]
            if o and o != a.base:
                e = s
                while e + 1 < len(fila) and fila[e + 1] == o:
                    e += 1
                lleg_dest = float(sum(demanda[o][s:e + 1]))
                lleg_base = float(sum(demanda[a.base][s:e + 1]))
                salida.append({
                    "asesor": a.codigo, "desde": a.base, "hacia": o,
                    "modo": "presencial" if (e - s + 1) >= 6 and modo(a.base, o) == "presencial" else "virtual",
                    "inicio": config.SLOT_LABELS[s], "fin": config.slot_label(e + 1),
                    "razon": (f"En {o} se esperan ~{lleg_dest:.0f} llegadas en ese horario (atención promedio "
                              f"{aht[o]:.0f} min); en {a.base} se esperan ~{lleg_base:.0f} y la oficina "
                              f"conserva al menos un asesor presencial."),
                })
                s = e + 1
            else:
                s += 1
    return salida


def distancia_km(o1: str, o2: str) -> float:
    a, b = config.OFICINAS[o1], config.OFICINAS[o2]
    r = 6371.0
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp, dl = p2 - p1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def modo(desde: str, hacia: str) -> str:
    return "presencial" if distancia_km(desde, hacia) <= config.DISTANCIA_PRESENCIAL_KM else "virtual"


def _almuerzos_rotados(asesores: list[Asesor], opciones: list[int]) -> dict:
    """Bloque de almuerzo por asesor, rotando las opciones dentro de cada oficina."""
    cont, out = {}, {}
    for a in asesores:
        i = cont.get(a.base, 0)
        cont[a.base] = i + 1
        out[a.codigo] = opciones[i % len(opciones)] if opciones else None
    return out


def _malla_base(asesores, oficinas, base_alm, n_slots, B, estado) -> ResultadoMalla:
    cap = {o: np.zeros(n_slots, dtype=int) for o in oficinas}
    alm, asig = {}, {}
    for a in asesores:
        kb = base_alm[a.codigo]
        alm[a.codigo] = None if kb is None else kb * B
        fila = ["" if kb is not None and s // B == kb else a.base for s in range(n_slots)]
        for s, o in enumerate(fila):
            if o:
                cap[o][s] += 1
        asig[a.codigo] = fila
    return ResultadoMalla(alm, asig, cap, None, f"SIN_OPTIMIZAR ({estado})")


def replanificar_dia(asesores: list[Asesor], pred_dia: dict[str, np.ndarray], real_dia: dict[str, np.ndarray],
                     aht: dict[str, float], n_slots: int, almuerzo: bool, modelo_recal,
                     horas_replan: tuple[int, ...] = (4, 8, 12), tiempo_s: float | None = None,
                     historial: dict | None = None) -> tuple[ResultadoMalla, list[ResultadoMalla]]:
    """Plan del día anterior + re-planeación intradía (09:30, 11:30, 13:30).

    En cada punto de re-planeación se usan las llegadas reales ya ocurridas y el pronóstico
    recalibrado para el resto del día; lo ya ejecutado queda fijo.
    """
    plan = generar_malla(asesores, pred_dia, aht, n_slots, almuerzo, tiempo_s, historial=historial)
    versiones = [plan]
    for k in horas_replan:
        if k >= n_slots:
            break
        dem = {}
        for o in pred_dia:
            rec = modelo_recal(pred_dia[o], real_dia[o], k)
            dem[o] = np.concatenate([real_dia[o][:k], rec[k:]])
        fijo = {c: fila[:k] for c, fila in plan.asignacion.items()}
        plan = generar_malla(asesores, dem, aht, n_slots, almuerzo, tiempo_s, historial=historial, fijo=fijo)
        versiones.append(plan)
    return plan, versiones
