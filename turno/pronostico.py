"""Pronóstico de llegadas por oficina, día y franja de 30 minutos.

Modelo multiplicativo, explicable y que funciona con pocas semanas de datos:

    llegadas(o, d, s) = Nivel(o) × FactorPosición(p(d)) × Perfil(o, tipo_día, s)

  - Nivel(o): llegadas diarias promedio de la oficina en un día de referencia.
  - FactorPosición: cuántas veces más (o menos) llega la gente según el lugar del día
    dentro de la semana hábil (1.º día hábil, 2.º, 3.º, 4.º, viernes). Los datos muestran que
    el primer día hábil después de un fin de semana o festivo es el más cargado.
  - Perfil(o, tipo_día, s): fracción de las llegadas del día que cae en la franja s,
    por oficina, suavizado hacia el perfil de toda la red (shrinkage) para no sobreajustar
    oficinas pequeñas. Tipo de día: lunes-jueves o viernes (jornada corta).
  - Calendario de eventos (idea I2): multiplicador opcional por fecha (facturación,
    quincena, festivos) que se puede alimentar cuando haya más meses de históricos.

Además se ofrece una recalibración intradía: a media mañana se compara lo que ha
llegado con lo pronosticado y se reescala el resto del día (uso en tiempo real).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import config

FESTIVOS_2026 = pd.to_datetime([
    "2026-01-01", "2026-01-12", "2026-03-23", "2026-04-02", "2026-04-03", "2026-05-01",
    "2026-05-18", "2026-06-08", "2026-06-15", "2026-06-29", "2026-07-20", "2026-08-07",
    "2026-08-17", "2026-10-12", "2026-11-02", "2026-11-16", "2026-12-08", "2026-12-25",
])


def posicion_en_semana(fecha: pd.Timestamp) -> int:
    """1 = primer día hábil de la semana, 2, 3, 4…; el viernes siempre es 5."""
    fecha = pd.Timestamp(fecha)
    if fecha.day_of_week == 4:
        return 5
    lunes = fecha - pd.Timedelta(days=fecha.day_of_week)
    habiles = [lunes + pd.Timedelta(days=i) for i in range(fecha.day_of_week + 1)
               if (lunes + pd.Timedelta(days=i)) not in FESTIVOS_2026]
    return min(len(habiles), 4)


def tipo_dia(fecha: pd.Timestamp) -> str:
    return "vie" if pd.Timestamp(fecha).day_of_week == 4 else "lj"


def n_slots(fecha: pd.Timestamp) -> int:
    return config.SLOTS_POR_DIA[pd.Timestamp(fecha).day_of_week]


def conteos(tur: pd.DataFrame) -> pd.DataFrame:
    """Matriz completa (oficina, fecha, slot) -> llegadas, con ceros explícitos."""
    oficinas = sorted(tur["oficina"].unique())
    fechas = sorted(tur["fecha"].unique())
    idx = pd.MultiIndex.from_product([oficinas, fechas, range(config.N_SLOTS)],
                                     names=["oficina", "fecha", "slot"])
    c = tur.groupby(["oficina", "fecha", "slot"]).size().reindex(idx, fill_value=0)
    return c.rename("llegadas").reset_index()


@dataclass
class ModeloDemanda:
    shrink: float = 6.0                       # peso (en días) del perfil de red
    vida_media_dias: float | None = 7.0       # ponderar más las semanas recientes (None = promedio simple)
    eventos: dict = field(default_factory=dict)   # {fecha: multiplicador}
    nivel_: pd.Series | None = None
    factor_pos_: pd.Series | None = None
    perfil_: dict | None = None

    def fit(self, tur: pd.DataFrame) -> "ModeloDemanda":
        c = conteos(tur)
        diario = c.groupby(["oficina", "fecha"])["llegadas"].sum().reset_index()
        diario["pos"] = diario["fecha"].map(posicion_en_semana)
        diario["mult"] = diario["fecha"].map(lambda f: self.eventos.get(pd.Timestamp(f), 1.0))
        diario["y"] = diario["llegadas"] / diario["mult"]
        # Factor por posición (de toda la red) relativo a la posición 3 (día "típico")
        red = diario.groupby(["fecha", "pos"])["y"].sum().reset_index()
        fpos = red.groupby("pos")["y"].mean()
        self.factor_pos_ = (fpos / fpos.loc[3]).rename("factor")
        # Nivel por oficina = promedio de y / factor
        diario["y_norm"] = diario["y"] / diario["pos"].map(self.factor_pos_)
        if self.vida_media_dias:
            edad = (diario["fecha"].max() - diario["fecha"]).dt.days
            diario["w"] = 0.5 ** (edad / self.vida_media_dias)
        else:
            diario["w"] = 1.0
        diario["wy"] = diario["w"] * diario["y_norm"]
        g = diario.groupby("oficina")
        self.nivel_ = g["wy"].sum() / g["w"].sum()
        # Perfiles intradía con shrinkage hacia la red
        c["td"] = c["fecha"].map(tipo_dia)
        self.perfil_ = {}
        for td, g in c.groupby("td"):
            ns = 12 if td == "vie" else config.N_SLOTS
            g = g[g["slot"] < ns]
            red_p = g.groupby("slot")["llegadas"].sum()
            red_p = red_p / red_p.sum()
            for of, go in g.groupby("oficina"):
                p = go.groupby("slot")["llegadas"].sum()
                n_dias = go["fecha"].nunique()
                p = (p / max(p.sum(), 1)) * n_dias + red_p * self.shrink
                self.perfil_[(of, td)] = (p / p.sum()).reindex(range(ns), fill_value=0).values
        return self

    def total_dia(self, oficina: str, fecha) -> float:
        fecha = pd.Timestamp(fecha)
        return float(self.nivel_[oficina] * self.factor_pos_[posicion_en_semana(fecha)]
                     * self.eventos.get(fecha, 1.0))

    def predecir(self, oficina: str, fecha) -> np.ndarray:
        """Llegadas esperadas por franja (vector de longitud n_slots(fecha))."""
        return self.total_dia(oficina, fecha) * self.perfil_[(oficina, tipo_dia(fecha))]

    def recalibrar(self, pred: np.ndarray, observado_hasta: np.ndarray, hasta_slot: int,
                   peso_max: float = 0.7) -> np.ndarray:
        """Reescala las franjas futuras según lo observado hasta `hasta_slot` (excluido)."""
        esp = pred[:hasta_slot].sum()
        if esp <= 0:
            return pred
        ratio = observado_hasta[:hasta_slot].sum() / esp
        w = min(peso_max, esp / (esp + 20))          # más confianza con más volumen
        out = pred.copy()
        out[hasta_slot:] *= (1 - w) + w * ratio
        return out


def wape(real, pred) -> float:
    real, pred = np.asarray(real, float), np.asarray(pred, float)
    return float(np.abs(real - pred).sum() / max(real.sum(), 1e-9) * 100)


def evaluar(tur: pd.DataFrame, corte: str, slot_recalibracion: int = 4, **kw_modelo) -> dict:
    """Entrena con fechas < corte y evalúa en fechas >= corte.

    Compara: (a) ingenuo = mismo día de la semana anterior, (b) modelo del día anterior,
    (c) modelo con recalibración intradía a las 09:30.
    """
    corte = pd.Timestamp(corte)
    train, test = tur[tur["fecha"] < corte], tur[tur["fecha"] >= corte]
    m = ModeloDemanda(**kw_modelo).fit(train)
    c_all = conteos(tur)
    c_test = c_all[c_all["fecha"] >= corte]
    filas = []
    for (of, f), g in c_test.groupby(["oficina", "fecha"]):
        ns = n_slots(f)
        real = g.sort_values("slot")["llegadas"].values[:ns]
        p = m.predecir(of, f)
        prev = c_all[(c_all["oficina"] == of) & (c_all["fecha"] == f - pd.Timedelta(days=7))]
        naive = prev.sort_values("slot")["llegadas"].values[:ns] if len(prev) else np.full(ns, np.nan)
        rec = m.recalibrar(p, real, slot_recalibracion)
        for s in range(ns):
            filas.append((of, f, s, real[s], p[s], naive[s], rec[s]))
    r = pd.DataFrame(filas, columns=["oficina", "fecha", "slot", "real", "modelo", "ingenuo", "recalibrado"])
    ok = r["ingenuo"].notna()
    dia = r.groupby(["oficina", "fecha"])[["real", "modelo", "ingenuo", "recalibrado"]].sum()
    dia_ok = r[ok].groupby(["oficina", "fecha"])[["real", "modelo", "ingenuo"]].sum()
    hora = r.assign(h=r["slot"] // 2).groupby(["oficina", "fecha", "h"])[
        ["real", "modelo", "ingenuo", "recalibrado"]].sum()
    hora_ok = r[ok].assign(h=r["slot"] // 2).groupby(["oficina", "fecha", "h"])[["real", "modelo", "ingenuo"]].sum()
    res = {
        "dias_test": int(r["fecha"].nunique()),
        "wape_dia_modelo": wape(dia["real"], dia["modelo"]),
        "wape_dia_ingenuo": wape(dia_ok["real"], dia_ok["ingenuo"]),
        "wape_dia_modelo_mismos_dias": wape(dia_ok["real"], dia_ok["modelo"]),
        "wape_hora_modelo": wape(hora["real"], hora["modelo"]),
        "wape_hora_recalibrado": wape(hora["real"], hora["recalibrado"]),
        "wape_hora_ingenuo": wape(hora_ok["real"], hora_ok["ingenuo"]),
        "wape_hora_modelo_mismos_dias": wape(hora_ok["real"], hora_ok["modelo"]),
        "sesgo_total_pct": float((dia["modelo"].sum() / dia["real"].sum() - 1) * 100),
    }
    return {"metricas": {k: (round(v, 1) if isinstance(v, float) else v) for k, v in res.items()},
            "detalle": r, "modelo": m}
