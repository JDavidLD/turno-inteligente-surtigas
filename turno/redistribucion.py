"""Motor de redistribución dinámica (tiempo real) y semáforo del tablero.

Cada pocos minutos recibe el estado de las 14 oficinas (fila actual, asesores atendiendo,
pronóstico recalibrado de la próxima hora) y devuelve:
  - el semáforo de cada oficina (espera estimada para quien llega ahora);
  - recomendaciones de movimiento (quién, desde dónde, hacia dónde, modo y por qué).

El coordinador acepta, modifica o rechaza cada recomendación: el sistema recomienda,
el coordinador decide.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import config
from .malla import distancia_km


@dataclass
class EstadoOficina:
    oficina: str
    en_fila: int
    asesores: list[str]                 # códigos de asesores atendiendo esta fila ahora
    aht_min: float                      # tiempo medio de atención
    llegadas_prox_hora: float           # pronóstico (recalibrado) de los próximos 60 min


@dataclass
class Recomendacion:
    asesor: str
    desde: str
    hacia: str
    modo: str
    espera_destino_antes: float
    espera_destino_despues: float
    espera_origen_antes: float
    espera_origen_despues: float
    razon: str


@dataclass
class Motor:
    reasignaciones_mes: dict = field(default_factory=dict)   # asesor -> nº de movimientos
    base: dict = field(default_factory=dict)                 # asesor -> oficina base

    # --- métricas ---
    @staticmethod
    def espera_estimada(en_fila: float, n_asesores: int, aht: float, llegadas_hora: float = 0.0) -> float:
        """Espera (min) de quien llega ahora + presión de la próxima hora (aprox. de fluido)."""
        if n_asesores <= 0:
            return 999.0 if (en_fila + llegadas_hora) > 0 else 0.0
        capacidad_hora = n_asesores * 60 / aht
        cola_media = en_fila + max(0.0, llegadas_hora - capacidad_hora) / 2
        return cola_media * aht / n_asesores

    @staticmethod
    def color(espera: float) -> str:
        if espera >= config.SEMAFORO_ROJO:
            return "rojo"
        if espera >= config.SEMAFORO_AMARILLO:
            return "amarillo"
        return "verde"

    def semaforo(self, estados: list[EstadoOficina]) -> dict[str, dict]:
        out = {}
        for e in estados:
            w = self.espera_estimada(e.en_fila, len(e.asesores), e.aht_min, e.llegadas_prox_hora)
            out[e.oficina] = {"espera_min": round(w, 1), "color": self.color(w),
                              "en_fila": e.en_fila, "asesores": len(e.asesores)}
        return out

    # --- recomendaciones ---
    def recomendar(self, estados: list[EstadoOficina], max_recs: int = 5) -> list[Recomendacion]:
        est = {e.oficina: e for e in estados}
        n = {o: len(e.asesores) for o, e in est.items()}
        disp = {o: list(e.asesores) for o, e in est.items()}

        def w(o: str, extra: int = 0) -> float:
            e = est[o]
            return self.espera_estimada(e.en_fila, n[o] + extra, e.aht_min, e.llegadas_prox_hora)

        recs: list[Recomendacion] = []
        for _ in range(max_recs):
            receptores = sorted([o for o in est if w(o) >= config.SEMAFORO_AMARILLO], key=w, reverse=True)
            if not receptores:
                break
            hecho = False
            for dst in receptores:
                candidatos = []
                for src in est:
                    if src == dst or n[src] < 2:
                        continue                    # siempre queda un asesor presencial
                    if w(src, -1) >= config.SEMAFORO_AMARILLO:
                        continue                    # el origen no puede quedar en amarillo
                    for a in disp[src]:
                        if self.base.get(a, src) != src:
                            continue                # ya está prestado
                        usados = self.reasignaciones_mes.get(a, 0)
                        if usados >= config.MAX_REASIGNACIONES_MES:
                            continue                # regla de equidad
                        ganancia = w(dst) - w(dst, +1)
                        costo = w(src, -1) - w(src)
                        candidatos.append((ganancia - costo - 0.5 * usados, src, a))
                if not candidatos:
                    continue
                _, src, a = max(candidatos)
                d = distancia_km(src, dst)
                modo = "presencial" if d <= config.DISTANCIA_PRESENCIAL_KM else "virtual"
                r = Recomendacion(
                    asesor=a, desde=src, hacia=dst, modo=modo,
                    espera_destino_antes=round(w(dst), 1), espera_destino_despues=round(w(dst, +1), 1),
                    espera_origen_antes=round(w(src), 1), espera_origen_despues=round(w(src, -1), 1),
                    razon=(f"{dst} tiene {est[dst].en_fila} personas en fila y ~{w(dst):.0f} min de espera; "
                           f"{src} está en verde y queda en ~{w(src, -1):.0f} min sin {a}. "
                           f"{a} lleva {self.reasignaciones_mes.get(a, 0)} movimientos este mes "
                           f"(límite {config.MAX_REASIGNACIONES_MES}). "
                           + (f"Distancia {d:.0f} km: puede ir presencial." if modo == "presencial"
                              else f"Distancia {d:.0f} km: atención virtual."))
                )
                recs.append(r)
                n[src] -= 1
                n[dst] += 1
                disp[src].remove(a)
                hecho = True
                break
            if not hecho:
                break
        return recs

    def aceptar(self, r: Recomendacion) -> None:
        self.reasignaciones_mes[r.asesor] = self.reasignaciones_mes.get(r.asesor, 0) + 1
