"""Parámetros del prototipo Turno Inteligente.

Todo lo que es un supuesto (umbral de espera, nivel de servicio, horario) está aquí
para que Surtigas pueda cambiarlo sin tocar los modelos.
"""

# --- Horario de oficina (observado en los históricos: llegadas de 7:30 a 16:00) ---
APERTURA = "07:30"
CIERRE_LLEGADAS = "16:00"
FIN_JORNADA = "16:30"          # el personal termina de atender a los que quedan en sala
SLOT_MIN = 30                  # franjas de 30 minutos
N_SLOTS = 18                   # 07:30 .. 16:30

# Viernes: jornada corta (los históricos muestran llegadas solo hasta ~12:30)
SLOTS_POR_DIA = {0: 18, 1: 18, 2: 18, 3: 18, 4: 12}   # lunes..viernes
HORAS_EFECTIVAS = {d: n * SLOT_MIN / 60 - (1 if n > 12 else 0) for d, n in SLOTS_POR_DIA.items()}

# La malla se planea en bloques de 1 hora (2 franjas) desde las 07:30
SLOTS_POR_BLOQUE = 2

# Almuerzo (no aplica a la jornada corta del viernes): 1 bloque de 1 h, escalonado
DURACION_ALMUERZO_SLOTS = 2
INICIOS_ALMUERZO = [8, 10, 12]   # 11:30, 12:30, 13:30

# --- Nivel de servicio (SUPUESTO a validar con Surtigas) ---
ESPERA_OBJETIVO_MIN = 15       # meta: atender en 15 min o menos...
NIVEL_SERVICIO = 0.80          # ...al 80 % de los clientes

# --- Semáforo del tablero (espera estimada en minutos) ---
SEMAFORO_AMARILLO = 15
SEMAFORO_ROJO = 30

# --- Redistribución ---
DISTANCIA_PRESENCIAL_KM = 35   # por encima de esto solo se propone atención virtual
MAX_REASIGNACIONES_MES = 8     # regla de equidad por colaborador

OPERADORES_EXCLUIDOS = {"Administrador CIEL"}   # usuario de sistema, no es colaborador

# Oficinas: código, nombre corto, departamento, coordenadas aproximadas (cabecera municipal)
OFICINAS = {
    "Cartagena":         {"codigo": "CTG", "depto": "Bolívar",   "lat": 10.391, "lon": -75.479},
    "Turbaco":           {"codigo": "TUR", "depto": "Bolívar",   "lat": 10.332, "lon": -75.413},
    "Magangué":          {"codigo": "MAG", "depto": "Bolívar",   "lat": 9.241,  "lon": -74.753},
    "Mompox":            {"codigo": "MOM", "depto": "Bolívar",   "lat": 9.242,  "lon": -74.427},
    "Carmen de Bolivar": {"codigo": "CAR", "depto": "Bolívar",   "lat": 9.717,  "lon": -75.122},
    "Monteria":          {"codigo": "MTR", "depto": "Córdoba",   "lat": 8.748,  "lon": -75.881},
    "Cereté":            {"codigo": "CER", "depto": "Córdoba",   "lat": 8.885,  "lon": -75.790},
    "Lorica":            {"codigo": "LOR", "depto": "Córdoba",   "lat": 9.236,  "lon": -75.814},
    "Sahagún":           {"codigo": "SAH", "depto": "Córdoba",   "lat": 8.946,  "lon": -75.443},
    "Planeta Rica":      {"codigo": "PLR", "depto": "Córdoba",   "lat": 8.408,  "lon": -75.585},
    "Caucasia":          {"codigo": "CAU", "depto": "Antioquia", "lat": 7.986,  "lon": -75.198},
    "Sincelejo":         {"codigo": "SIN", "depto": "Sucre",     "lat": 9.304,  "lon": -75.397},
    "Corozal":           {"codigo": "COR", "depto": "Sucre",     "lat": 9.318,  "lon": -75.293},
    "Tolú":              {"codigo": "TOL", "depto": "Sucre",     "lat": 9.524,  "lon": -75.582},
}


def slot_label(i: int) -> str:
    m = 7 * 60 + 30 + i * SLOT_MIN
    return f"{m // 60:02d}:{m % 60:02d}"


SLOT_LABELS = [slot_label(i) for i in range(N_SLOTS)]
