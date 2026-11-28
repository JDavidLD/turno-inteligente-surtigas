"""Lectura, limpieza y anonimización del reporte de históricos de Digiturno.

Entrada: el Excel que exporta el sistema de turnos (116 columnas, una fila por
atención; los servicios adicionales de un mismo turno vienen como filas 'ADI').
Salida: dos tablas limpias
  - atenciones: una fila por atención (TUR + ADI), sin datos del cliente
  - turnos:     una fila por turno (cliente que llega), con espera, atención total
                (suma de sus servicios) y estado final
"""
from __future__ import annotations

import re
import unicodedata

import pandas as pd

from . import config

COLS = {
    "IdTurno": "id_turno",
    "NombreOficina": "oficina",
    "OrigenTurno": "origen",
    "Tipo": "tipo",
    "Estado": "estado",
    "Secuencia": "secuencia",
    "NombreCola": "cola",
    "NombreElementoNodoNivel2": "tipo_cliente",
    "NombreElementoNodoNivel3": "servicio",
    "NombreElementoNodoNivel4": "subservicio",
    "TiempoInicioEspera": "llegada",
    "TiempoInicioAtencion": "inicio_atencion",
    "TiempoFinAtencion": "fin_atencion",
    "TiempoEspera": "espera_s",
    "TiempoLlamado": "llamado_s",
    "TiempoAtencion": "atencion_s",
    "NombreOperador": "operador",
    "NombreTerminal": "terminal",
}


def _parse_dt(s: pd.Series) -> pd.Series:
    """'4/05/2026 8:09:38 a. m.' -> Timestamp (formato del reporte, día/mes/año)."""
    s = s.astype("string").str.strip()
    s = s.str.replace("a. m.", "AM", regex=False).str.replace("p. m.", "PM", regex=False)
    return pd.to_datetime(s, format="%d/%m/%Y %I:%M:%S %p", errors="coerce")


def _norm(txt: str) -> str:
    t = unicodedata.normalize("NFKD", str(txt)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", t).strip().lower()


def _oficina_canonica(nombre: str) -> str:
    """Empata el nombre del reporte con las llaves de config.OFICINAS."""
    n = _norm(re.sub(r"^Oficina Surtigas - (Sede )?", "", str(nombre)))
    for k in config.OFICINAS:
        if _norm(k) == n:
            return k
    raise ValueError(f"Oficina desconocida en el reporte: {nombre!r}")


def slot_de(ts: pd.Series) -> pd.Series:
    """Índice de franja de 30 min contando desde las 07:30 (acotado a 0..N_SLOTS-1)."""
    minutos = ts.dt.hour * 60 + ts.dt.minute - (7 * 60 + 30)
    return (minutos // config.SLOT_MIN).clip(0, config.N_SLOTS - 1).astype("Int64")


def leer_reporte(path: str) -> pd.DataFrame:
    # La exportación trae más de cien columnas; solo hacen falta las del modelo.
    raw = pd.read_excel(path, usecols=lambda column: column in COLS)
    # El reporte trae dos columnas 'Fecha'; usamos los tiempos completos.
    df = raw[list(COLS)].rename(columns=COLS).copy()
    for c in ("llegada", "inicio_atencion", "fin_atencion"):
        df[c] = _parse_dt(df[c])
    df = df[df["llegada"].notna()].copy()
    df["oficina"] = df["oficina"].map(_oficina_canonica)
    df["fecha"] = df["llegada"].dt.normalize()
    df["slot"] = slot_de(df["llegada"])
    for c in ("espera_s", "llamado_s", "atencion_s"):
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype(int)
    return df


def anonimizar(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Reemplaza el nombre del asesor por un código ‘OFI-NN’ según su oficina base.

    Oficina base = la oficina en la que más atenciones registró en el periodo.
    Devuelve (df_anonimizado, roster) — el roster NO contiene nombres.
    """
    df = df.copy()
    validos = df[~df["operador"].isin(config.OPERADORES_EXCLUIDOS) & df["operador"].notna()]
    base = (validos.groupby(["operador", "oficina"]).size().reset_index(name="n")
            .sort_values(["operador", "n"], ascending=[True, False])
            .drop_duplicates("operador"))
    total = validos.groupby("operador").size().rename("atenciones")
    base = base.merge(total, on="operador").sort_values(["oficina", "atenciones"], ascending=[True, False])
    codigos = {}
    for of, g in base.groupby("oficina", sort=False):
        pref = config.OFICINAS[of]["codigo"]
        for i, op in enumerate(g["operador"], start=1):
            codigos[op] = f"{pref}-{i:02d}"
    df["asesor"] = df["operador"].map(codigos)
    df.loc[df["operador"].isin(config.OPERADORES_EXCLUIDOS), "asesor"] = "SISTEMA"
    otras = (validos.assign(asesor=validos["operador"].map(codigos))
             .groupby("asesor")["oficina"].nunique().rename("oficinas_atendidas"))
    roster = (base.assign(asesor=base["operador"].map(codigos))
              [["asesor", "oficina", "atenciones"]]
              .rename(columns={"oficina": "oficina_base"})
              .merge(otras, on="asesor")
              .sort_values("asesor").reset_index(drop=True))
    df = df.drop(columns=["operador", "terminal"])
    return df, roster


def construir_turnos(at: pd.DataFrame) -> pd.DataFrame:
    """Una fila por cliente (turno). Atención = suma de todos sus servicios."""
    tur = at[at["tipo"] == "TUR"].copy()
    carga = at.groupby("id_turno").agg(atencion_total_s=("atencion_s", "sum"),
                                       servicios=("secuencia", "max"))
    tur = tur.merge(carga, on="id_turno", how="left")
    tur["atendido"] = tur["estado"].eq("FIN")
    return tur[["id_turno", "oficina", "fecha", "slot", "llegada", "origen", "tipo_cliente", "servicio",
                "estado", "atendido", "espera_s", "atencion_s", "atencion_total_s", "servicios", "asesor"]]


def cargar(path_xlsx: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Atajo: (atenciones, turnos, roster) ya limpios y anonimizados."""
    at, roster = anonimizar(leer_reporte(path_xlsx))
    return at, construir_turnos(at), roster
