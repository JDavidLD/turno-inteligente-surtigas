"""Diagnóstico descriptivo de la operación a partir de los históricos."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import config

DIAS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes"]


def kpis(tur: pd.DataFrame) -> dict:
    esp = tur.loc[tur["atendido"], "espera_s"] / 60
    return {
        "turnos": int(len(tur)),
        "dias_habiles": int(tur["fecha"].nunique()),
        "turnos_dia": round(len(tur) / tur["fecha"].nunique(), 1),
        "pct_atendidos": round(tur["atendido"].mean() * 100, 1),
        "pct_abandono": round(tur["estado"].eq("ABA").mean() * 100, 1),
        "pct_cancelado": round(tur["estado"].eq("CAN").mean() * 100, 1),
        "espera_prom_min": round(esp.mean(), 1),
        "espera_mediana_min": round(esp.median(), 1),
        "pct_en_meta": round((esp <= config.ESPERA_OBJETIVO_MIN).mean() * 100, 1),
        "atencion_prom_min": round(tur.loc[tur["atendido"], "atencion_total_s"].mean() / 60, 1),
    }


def por_oficina(tur: pd.DataFrame, dotacion: pd.DataFrame) -> pd.DataFrame:
    at = tur[tur["atendido"]]
    g = tur.groupby("oficina")
    out = pd.DataFrame({
        "turnos": g.size(),
        "turnos_dia": g.size() / tur["fecha"].nunique(),
        "abandono_pct": g["estado"].apply(lambda s: (s == "ABA").mean() * 100),
        "espera_prom_min": at.groupby("oficina")["espera_s"].mean() / 60,
        "espera_mediana_min": at.groupby("oficina")["espera_s"].median() / 60,
        "en_meta_pct": at.groupby("oficina")["espera_s"].apply(
            lambda s: (s <= config.ESPERA_OBJETIVO_MIN * 60).mean() * 100),
        "atencion_prom_min": at.groupby("oficina")["atencion_total_s"].mean() / 60,
    })
    out["asesores_dia"] = dotacion.groupby(["oficina", "fecha"])["asesor"].nunique().groupby("oficina").mean()
    # Utilización aproximada: horas de atención / horas-asesor disponibles en la jornada
    horas_at = tur.groupby("oficina")["atencion_total_s"].sum() / 3600
    ad = dotacion.groupby(["oficina", "fecha"])["asesor"].nunique().reset_index()
    ad["horas"] = ad["asesor"] * ad["fecha"].dt.dayofweek.map(config.HORAS_EFECTIVAS)
    out["utilizacion_pct"] = horas_at / ad.groupby("oficina")["horas"].sum() * 100
    return out.round(1).sort_values("turnos", ascending=False)


def dotacion_observada(at: pd.DataFrame) -> pd.DataFrame:
    """Asesores atendiendo en cada oficina/día/franja (según los intervalos de atención).

    Devuelve filas (oficina, fecha, slot, asesor, virtual) donde virtual=True si el asesor
    atendió una oficina distinta de su oficina base (atención a distancia).
    """
    a = at[at["inicio_atencion"].notna() & at["asesor"].notna() & (at["asesor"] != "SISTEMA")].copy()
    base = (a.groupby(["asesor", "oficina"]).size().reset_index(name="n")
            .sort_values("n", ascending=False).drop_duplicates("asesor").set_index("asesor")["oficina"])
    a["s0"] = _slot(a["inicio_atencion"])
    a["s1"] = _slot(a["fin_atencion"].fillna(a["inicio_atencion"]))
    filas = []
    for r in a[["oficina", "fecha", "asesor", "s0", "s1"]].itertuples(index=False):
        for s in range(int(r.s0), int(r.s1) + 1):
            filas.append((r.oficina, r.fecha, s, r.asesor))
    d = pd.DataFrame(filas, columns=["oficina", "fecha", "slot", "asesor"]).drop_duplicates()
    d["virtual"] = d["asesor"].map(base) != d["oficina"]
    return d


def _slot(ts: pd.Series) -> pd.Series:
    m = ts.dt.hour * 60 + ts.dt.minute - (7 * 60 + 30)
    return (m // config.SLOT_MIN).clip(0, config.N_SLOTS - 1)


def matriz_llegadas(tur: pd.DataFrame, oficina: str | None = None) -> pd.DataFrame:
    """Llegadas promedio por día de la semana × franja (para el mapa de calor)."""
    t = tur if oficina is None else tur[tur["oficina"] == oficina]
    dias = tur.groupby(tur["fecha"].dt.dayofweek)["fecha"].nunique()
    m = t.groupby([t["fecha"].dt.dayofweek, "slot"]).size().unstack(fill_value=0)
    m = m.reindex(columns=range(config.N_SLOTS), fill_value=0).div(dias, axis=0)
    m.index = [DIAS[i] for i in m.index]
    m.columns = config.SLOT_LABELS
    return m.round(1)


def atencion_virtual(at: pd.DataFrame, roster: pd.DataFrame) -> dict:
    a = at[at["asesor"].isin(roster["asesor"])]
    base = roster.set_index("asesor")["oficina_base"]
    fuera = a["oficina"] != a["asesor"].map(base)
    return {
        "pct_atenciones_fuera_de_base": round(fuera.mean() * 100, 1),
        "asesores_que_apoyan_otras": int(a[fuera]["asesor"].nunique()),
        "flujos": (a[fuera].groupby([a["asesor"].map(base).rename("desde"), "oficina"])
                   .size().rename("atenciones").reset_index()
                   .rename(columns={"oficina": "hacia"})
                   .sort_values("atenciones", ascending=False).to_dict("records")),
    }
