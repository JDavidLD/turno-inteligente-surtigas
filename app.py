"""Piloto local multiusuario. Ejecute `python app.py` y abra http://127.0.0.1:8765.

No expone el servidor a la red por defecto. El Excel se procesa en memoria temporal
y no se conserva: solo quedan agregados, roster anonimizado y mallas en SQLite.
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import tempfile
import threading
import traceback
from datetime import datetime, timedelta
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
import pandas as pd

from turno import analisis, colas, config, etl, malla, pronostico, simulacion

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("TURNO_DB", ROOT / "work" / "turno.sqlite3"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8765"))
SETUP_TOKEN = os.environ.get("TURNO_SETUP_TOKEN", "")
MAX_BODY = 21 * 1024 * 1024  # 15 MB de Excel ocupan ~20 MB en base64.

# Procesamiento del Excel en segundo plano: la petición responde de inmediato y la página
# consulta /api/job. Solo un Excel a la vez, para no duplicar memoria en servidores pequeños.
JOBS: dict[str, dict] = {}
JOB_LOCK = threading.Lock()


def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, role TEXT NOT NULL,
        advisor TEXT, salt TEXT NOT NULL, password_hash TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
        expires TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS imports (id INTEGER PRIMARY KEY, imported_at TEXT NOT NULL,
        source_name TEXT NOT NULL, rows_count INTEGER NOT NULL, first_date TEXT NOT NULL,
        last_date TEXT NOT NULL, offices INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS dashboards (import_id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS schedules (day TEXT PRIMARY KEY, status TEXT NOT NULL,
        source_import INTEGER, plan TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY, at TEXT NOT NULL,
        username TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY, username TEXT NOT NULL,
        created_at TEXT NOT NULL, message TEXT NOT NULL, read_at TEXT);
    """)
    return con


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 260_000).hex()


def user_public(row):
    return {"username": row["username"], "role": row["role"], "advisor": row["advisor"]}


def next_business_day(last):
    day = pd.Timestamp(last) + pd.Timedelta(days=1)
    while day.day_of_week > 4 or day in pronostico.FESTIVOS_2026:
        day += pd.Timedelta(days=1)
    return day


def make_plan(at, tur, roster, observed=None):
    """Propuesta para el siguiente día hábil con dotación del último día comparable."""
    last = tur["fecha"].max()
    day = next_business_day(last)
    active = tur[tur["estado"] != "CAN"]
    model = pronostico.ModeloDemanda(shrink=4).fit(active)
    if observed is None:
        observed = analisis.dotacion_observada(at)
    comparable = observed.loc[observed["fecha"].dt.day_of_week == day.day_of_week, "fecha"]
    reference_day = comparable.max() if not comparable.empty else last
    present = set(observed.loc[observed["fecha"] == reference_day, "asesor"])
    advisors = [malla.Asesor(r.asesor, r.oficina_base) for r in roster.itertuples() if r.asesor in present]
    if not advisors:
        raise ValueError("No se encontraron asesores en el último día del reporte")
    ns = pronostico.n_slots(day)
    demand = {o: model.predecir(o, day) for o in config.OFICINAS}
    service = tur[(tur["atendido"]) & (tur["atencion_total_s"] > 0)].groupby("oficina")["atencion_total_s"].mean() / 60
    aht = {o: float(service.get(o, 10)) for o in config.OFICINAS}
    result = malla.generar_malla(advisors, demand, aht, ns, almuerzo=ns > 12)
    plan = {a.codigo: {"base": a.base, "slots": result.asignacion[a.codigo]} for a in advisors}
    forecast = {o: [round(float(x), 2) for x in demand[o]] for o in config.OFICINAS}
    return day.strftime("%Y-%m-%d"), plan, result.estado, forecast


def dashboard_from_report(at, tur, roster, forecast_day, forecast, dot=None):
    """Agregados anonimizados de la exportación, sin eventos individuales."""
    if dot is None:
        dot = analisis.dotacion_observada(at)
    staff = dot.groupby(["fecha", "oficina", "slot"])["asesor"].nunique()
    advisor_slots = dot.groupby(["fecha", "oficina", "slot"])["asesor"].apply(lambda x: sorted(set(x)))
    groups = {(pd.Timestamp(d), o): g for (d, o), g in tur.groupby(["fecha", "oficina"])}
    days = []
    for date in sorted(tur["fecha"].unique()):
        date = pd.Timestamp(date)
        ns = pronostico.n_slots(date)
        offices = {}
        for office in config.OFICINAS:
            g = groups.get((date, office))
            if g is None:
                g = tur.iloc[:0]
            active = g[g["estado"] != "CAN"]
            finished = active[active["atendido"]]
            arrivals = active.groupby("slot").size()
            served_slots = finished.groupby("slot").size()
            waits = (finished.groupby("slot")["espera_s"].mean() / 60)
            abandoned = active[active["estado"] == "ABA"].groupby("slot").size()
            arrival_minutes = ((active["llegada"] - date).dt.total_seconds() / 60).to_numpy()
            leave_minutes = arrival_minutes + active["espera_s"].to_numpy() / 60
            queue = [int(((arrival_minutes <= 450 + k * 30) & (leave_minutes > 450 + k * 30)).sum()) for k in range(ns)]
            offices[office] = {
                "arrivals": [int(arrivals.get(k, 0)) for k in range(ns)],
                "served_slots": [int(served_slots.get(k, 0)) for k in range(ns)],
                "queue": queue,
                "wait": [round(float(waits.get(k, 0)), 1) for k in range(ns)],
                "staff": [int(staff.get((date, office, k), 0)) for k in range(ns)],
                "advisors": [advisor_slots.get((date, office, k), []) for k in range(ns)],
                "abandoned": [int(abandoned.get(k, 0)) for k in range(ns)],
                "total": int(len(active)),
                "served": int(len(finished)),
                "mean_wait": round(float(finished["espera_s"].mean() / 60), 1) if len(finished) else 0,
            }
        days.append({"date": str(date.date()), "slots": ns, "offices": offices})
    served = tur[tur["atendido"]]
    active = tur[tur["estado"] != "CAN"]
    last = pd.Timestamp(tur["fecha"].max())
    training = active[active["fecha"] < last] if last.date() == datetime.now().date() else active
    model = pronostico.ModeloDemanda(shrink=4).fit(training)
    service = served[served["atencion_total_s"] > 0].groupby("oficina")["atencion_total_s"].mean() / 60
    aht = {o: round(float(service.get(o, 10)), 2) for o in config.OFICINAS}
    availability = {}
    for weekday in range(5):
        candidates = dot.loc[dot["fecha"].dt.day_of_week == weekday, "fecha"]
        ref = candidates.max() if not candidates.empty else last
        availability[str(weekday)] = sorted(set(dot.loc[dot["fecha"] == ref, "asesor"]))
    future = {}
    required = {}
    starts = [last]
    today = pd.Timestamp(datetime.now().date())
    if today > last + pd.Timedelta(days=14):
        starts.append(today)
    for start in starts:
        for offset in range(15):
            day = start + pd.Timedelta(days=offset)
            if day.day_of_week < 5 and day not in pronostico.FESTIVOS_2026:
                future[str(day.date())] = {o: [round(float(x), 2) for x in model.predecir(o, day)] for o in config.OFICINAS}
                required[str(day.date())] = {o: colas.requeridos_vector(np.asarray(future[str(day.date())][o]), aht[o]).tolist() for o in config.OFICINAS}
    # Evaluación retrospectiva: entrenar antes de los últimos cinco días para evitar fuga de datos.
    backtest = None
    test_days = sorted(active["fecha"].unique())[-5:]
    if len(active["fecha"].unique()) >= 10 and len(test_days) == 5:
        try:
            evaluation = pronostico.evaluar(active, str(pd.Timestamp(test_days[0]).date()), shrink=4)
            details = {}
            for (office, date), g in evaluation["detalle"].groupby(["oficina", "fecha"]):
                g = g.sort_values("slot")
                details.setdefault(office, {})[str(pd.Timestamp(date).date())] = {
                    "real": g["real"].astype(int).tolist(),
                    "model": g["modelo"].round(2).tolist(),
                    "recalibrated": g["recalibrado"].round(2).tolist()}
            backtest = {"metrics": evaluation["metricas"], "details": details,
                        "train_end": str((pd.Timestamp(test_days[0]) - pd.Timedelta(days=1)).date())}
        except (ValueError, KeyError, ZeroDivisionError):
            pass
    return {"days": days, "forecast_day": forecast_day, "forecast": forecast,
        "future": future, "required": required, "aht": aht,
        "locations": {o: {"lat": v["lat"], "lon": v["lon"]} for o, v in config.OFICINAS.items()},
        "roster": {r.asesor: r.oficina_base for r in roster.itertuples()},
        "availability": availability, "backtest": backtest,
        "summary": {"turns": int(len(tur)), "served": int(len(served)),
                    "abandoned": int((tur["estado"] == "ABA").sum()),
                    "cancelled": int((tur["estado"] == "CAN").sum()),
                    "mean_wait": round(float(served["espera_s"].mean() / 60), 1) if len(served) else 0},
        "slot_labels": config.SLOT_LABELS}


def process_upload(job_id, name, tmp_path, username):
    """Corre en un hilo aparte: ETL, malla, tablero y guardado en SQLite."""
    job = JOBS[job_id]
    try:
        job["paso"] = "Leyendo el Excel de Digiturno…"
        at, tur, roster = etl.cargar(str(tmp_path))
        if tur.empty or tur["fecha"].nunique() < 5:
            raise ValueError("Se requieren al menos cinco días hábiles de datos")
        dot = analisis.dotacion_observada(at)
        job["paso"] = "Calculando la malla propuesta…"
        day, plan, solver, forecast = make_plan(at, tur, roster, dot)
        job["paso"] = "Preparando el tablero…"
        dashboard = dashboard_from_report(at, tur, roster, day, forecast, dot)
        rows, first, last, offices = len(tur), str(tur["fecha"].min().date()), str(tur["fecha"].max().date()), int(tur["oficina"].nunique())
        validate_plan(day, plan)
        del at, tur, roster, dot
        with connect() as con:
            if con.execute("SELECT 1 FROM schedules WHERE day=? AND status='publicada'", (day,)).fetchone():
                raise ValueError("Ya existe una malla publicada para ese día; no se reemplazó")
            cursor = con.execute("INSERT INTO imports(imported_at,source_name,rows_count,first_date,last_date,offices) VALUES (?,?,?,?,?,?)",
                (now(), name, rows, first, last, offices))
            con.execute("INSERT INTO dashboards(import_id,payload) VALUES (?,?)", (cursor.lastrowid, json.dumps(dashboard, ensure_ascii=False)))
            con.execute("INSERT OR REPLACE INTO schedules VALUES (?,?,?,?,?)", (day, "borrador", cursor.lastrowid, json.dumps(plan, ensure_ascii=False), now()))
            con.execute("INSERT INTO decisions(at,username,action,detail) VALUES (?,?,?,?)", (now(), username, "importación", f"{name}: {rows} turnos; propuesta {day} ({solver})"))
        job.update(estado="listo", paso="Listo", resultado={"day": day, "advisors": len(plan),
                   "solver": solver, "rows_count": rows, "offices": offices})
    except (ValueError, KeyError, RuntimeError) as exc:
        job.update(estado="error", error=str(exc)[:240])
    except Exception:
        traceback.print_exc()
        job.update(estado="error", error="Error interno al procesar el Excel. Revise los logs del servidor.")
    finally:
        try:
            Path(tmp_path).unlink(missing_ok=True)
        finally:
            JOB_LOCK.release()


def validate_plan(day, plan):
    ns = pronostico.n_slots(pd.Timestamp(day))
    if not plan:
        raise ValueError("La malla no tiene asesores")
    for advisor, record in plan.items():
        slots = record["slots"]
        if len(slots) != ns or any(o not in (*config.OFICINAS, "") for o in slots):
            raise ValueError(f"Asignación inválida para {advisor}")
        if ns > 12 and (slots.count("") != 2 or "".join("1" if o == "" else "0" for o in slots).find("11") < 0):
            raise ValueError(f"{advisor} necesita un almuerzo continuo de una hora")


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data, cookie=None):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(payload)

    def page(self):
        path = ROOT / "app.html"
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def script(self, name):
        data = (ROOT / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def current_user(self, con):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            token = cookie["turno_session"].value
        except (KeyError, ValueError):
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        return con.execute("""SELECT u.* FROM sessions s JOIN users u ON u.username=s.username
            WHERE s.token_hash=? AND s.expires>?""", (digest, now())).fetchone()

    def do_GET(self):
        if urlparse(self.path).path == "/":
            return self.page()
        if urlparse(self.path).path == "/ui.css":
            data = (ROOT / "ui.css").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/css; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(data)
        if urlparse(self.path).path == "/surtigas-logo.png":
            data = (ROOT / "surtigas-logo.png").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            return self.wfile.write(data)
        if urlparse(self.path).path in ("/app.js", "/dashboard.js", "/analytics.js"):
            return self.script(urlparse(self.path).path[1:])
        with connect() as con:
            path = urlparse(self.path).path
            if path == "/api/bootstrap":
                return self.reply(200, {"setup_needed": con.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None})
            user = self.current_user(con)
            if not user:
                return self.reply(401, {"error": "Inicie sesión"})
            if path == "/analitica":
                if user["role"] != "coordinador":
                    return self.reply(403, {"error": "Solo el coordinador puede ver la analítica de toda la red"})
                data = (ROOT / "analytics.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' https://tile.openstreetmap.org")
                self.end_headers()
                return self.wfile.write(data)
            if path == "/api/job":
                from urllib.parse import parse_qs
                job = JOBS.get(parse_qs(urlparse(self.path).query).get("id", [""])[0])
                if not job or job["usuario"] != user["username"]:
                    return self.reply(404, {"error": "Proceso no encontrado (el servidor pudo reiniciarse); cargue el Excel de nuevo"})
                return self.reply(200, {k: v for k, v in job.items() if k != "usuario"})
            if path == "/api/state":
                imp = con.execute("SELECT * FROM imports ORDER BY id DESC LIMIT 1").fetchone()
                dashboard = con.execute("SELECT payload FROM dashboards WHERE import_id=?", (imp["id"],)).fetchone() if imp and user["role"] == "coordinador" else None
                schedules = con.execute("SELECT * FROM schedules ORDER BY day DESC").fetchall()
                if user["role"] == "colaborador":
                    schedules = [s for s in schedules if s["status"] == "publicada" and user["advisor"] in json.loads(s["plan"])]
                data = [{"day": s["day"], "status": s["status"], "updated_at": s["updated_at"],
                         "plan": json.loads(s["plan"]) if user["role"] == "coordinador" else {user["advisor"]: json.loads(s["plan"])[user["advisor"]]}}
                        for s in schedules]
                decisions = con.execute("SELECT at,username,action,detail FROM decisions ORDER BY id DESC LIMIT 30").fetchall()
                return self.reply(200, {"user": user_public(user), "import": dict(imp) if imp else None,
                    "dashboard": json.loads(dashboard["payload"]) if dashboard else None,
                    "schedules": data, "decisions": [dict(x) for x in decisions] if user["role"] == "coordinador" else [],
                    "notifications": [dict(x) for x in con.execute("SELECT id,created_at,message FROM notifications WHERE username=? AND read_at IS NULL ORDER BY id DESC", (user["username"],))],
                    "users": [user_public(x) for x in con.execute("SELECT * FROM users ORDER BY username")] if user["role"] == "coordinador" else []})
        self.reply(404, {"error": "Ruta no encontrada"})

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BODY:
            return self.reply(413, {"error": "Archivo demasiado grande (máximo 15 MB de Excel)"})
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.reply(415, {"error": "Se requiere JSON"})
        origin = self.headers.get("Origin")
        allowed_origins = {f"{scheme}://{self.headers.get('Host')}" for scheme in ("http", "https")}
        if origin and origin not in allowed_origins:
            return self.reply(403, {"error": "Origen no permitido"})
        try:
            body = json.loads(self.rfile.read(length))
            with connect() as con:
                return self.action(con, path, body)
        except (ValueError, KeyError, TypeError, sqlite3.IntegrityError) as exc:
            return self.reply(400, {"error": str(exc)[:240]})
        except Exception:
            traceback.print_exc()
            self.log_error("Error interno en %s", path)
            return self.reply(500, {"error": "Error interno. Revise la consola del servidor."})

    def action(self, con, path, body):
        if path == "/api/setup":
            if con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                return self.reply(403, {"error": "Configuración inicial completada"})
            if HOST not in ("127.0.0.1", "localhost", "::1"):
                supplied = str(body.get("setup_token", ""))
                if not SETUP_TOKEN or not hmac.compare_digest(supplied, SETUP_TOKEN):
                    return self.reply(403, {"error": "Se requiere la clave de instalación de Render"})
            username, password = str(body["username"]).strip(), str(body["password"])
            if len(username) < 3 or len(password) < 6:
                raise ValueError("Usuario mínimo 3 caracteres y contraseña mínimo 6")
            salt = secrets.token_hex(16)
            con.execute("INSERT INTO users VALUES (?,?,?,?,?)", (username, "coordinador", None, salt, password_hash(password, salt)))
            return self.reply(200, {"ok": True})
        if path == "/api/login":
            user = con.execute("SELECT * FROM users WHERE username=?", (str(body["username"]),)).fetchone()
            if not user or not hmac.compare_digest(user["password_hash"], password_hash(str(body["password"]), user["salt"])):
                return self.reply(401, {"error": "Credenciales incorrectas"})
            token = secrets.token_urlsafe(32)
            con.execute("INSERT INTO sessions VALUES (?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), user["username"],
                (datetime.now().astimezone() + timedelta(hours=12)).isoformat(timespec="seconds")))
            return self.reply(200, {"ok": True}, f"turno_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200")
        user = self.current_user(con)
        if not user:
            return self.reply(401, {"error": "Inicie sesión"})
        if path == "/api/logout":
            cookie = SimpleCookie(); cookie.load(self.headers.get("Cookie", ""))
            if "turno_session" in cookie:
                con.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(cookie["turno_session"].value.encode()).hexdigest(),))
            return self.reply(200, {"ok": True}, "turno_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
        if path == "/api/read-notifications":
            con.execute("UPDATE notifications SET read_at=? WHERE username=? AND read_at IS NULL", (now(), user["username"]))
            return self.reply(200, {"ok": True})
        if user["role"] != "coordinador":
            return self.reply(403, {"error": "Solo el coordinador puede realizar esta acción"})
        if path == "/api/users":
            username, password, advisor = str(body["username"]).strip(), str(body["password"]), str(body["advisor"]).strip()
            if len(username) < 3 or len(password) < 6 or not advisor:
                raise ValueError("Indique usuario, código de asesor y contraseña de al menos 6 caracteres")
            latest = con.execute("SELECT plan FROM schedules ORDER BY day DESC LIMIT 1").fetchone()
            if latest and advisor not in json.loads(latest["plan"]):
                raise ValueError("El código de asesor no aparece en la malla más reciente")
            salt = secrets.token_hex(16)
            con.execute("INSERT INTO users VALUES (?,?,?,?,?)", (username, "colaborador", advisor, salt, password_hash(password, salt)))
            con.execute("INSERT INTO decisions(at,username,action,detail) VALUES (?,?,?,?)", (now(), user["username"], "cuenta creada", username + " → " + advisor))
            return self.reply(200, {"ok": True})
        if path == "/api/upload":
            name = Path(str(body["name"])).name
            if not name.lower().endswith(".xlsx"):
                raise ValueError("Seleccione un archivo .xlsx")
            payload = base64.b64decode(body["data"], validate=True)
            if len(payload) > 15 * 1024 * 1024:
                raise ValueError("Excel demasiado grande (máximo 15 MB)")
            if not JOB_LOCK.acquire(blocking=False):
                return self.reply(409, {"error": "Ya se está procesando un Excel. Espere a que termine."})
            try:
                with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
                    tmp.write(payload); tmp_path = Path(tmp.name)
                del payload, body
                job_id = secrets.token_urlsafe(12)
                JOBS[job_id] = {"estado": "procesando", "paso": "En cola…", "usuario": user["username"], "inicio": now()}
                threading.Thread(target=process_upload, args=(job_id, name, tmp_path, user["username"]), daemon=True).start()
            except Exception:
                JOB_LOCK.release()
                raise
            return self.reply(202, {"ok": True, "job": job_id})
        if path in ("/api/plan", "/api/simulate"):
            latest = con.execute("SELECT i.id,d.payload FROM imports i JOIN dashboards d ON d.import_id=i.id ORDER BY i.id DESC LIMIT 1").fetchone()
            if not latest:
                raise ValueError("Cargue una exportación primero")
            context = json.loads(latest["payload"])
            target = str(body["day"])
            if target not in context["future"]:
                raise ValueError("Elija un día hábil disponible en el pronóstico")
            office_forecast = context["future"][target]
            if path == "/api/plan":
                if con.execute("SELECT 1 FROM schedules WHERE day=? AND status='publicada'", (target,)).fetchone():
                    raise ValueError("Ya hay una malla publicada para esta fecha")
                absent = set(map(str, body.get("absent", [])))
                if not absent.issubset(context["roster"].keys()):
                    raise ValueError("Hay un asesor desconocido en la lista de ausencias")
                weekday = pd.Timestamp(target).day_of_week
                advisors = [malla.Asesor(code, context["roster"][code]) for code in context["availability"][str(weekday)] if code not in absent]
                if not advisors:
                    raise ValueError("No quedaron asesores disponibles")
                ns = pronostico.n_slots(pd.Timestamp(target))
                demand = {o: np.asarray(v, dtype=float) for o, v in office_forecast.items()}
                result = malla.generar_malla(advisors, demand, context["aht"], ns, almuerzo=ns > 12)
                plan = {a.codigo: {"base": a.base, "slots": result.asignacion[a.codigo]} for a in advisors}
                con.execute("INSERT OR REPLACE INTO schedules VALUES (?,?,?,?,?)", (target, "borrador", latest["id"], json.dumps(plan, ensure_ascii=False), now()))
                con.execute("INSERT INTO decisions(at,username,action,detail) VALUES (?,?,?,?)", (now(), user["username"], "malla regenerada", f"{target}: {len(advisors)} asesores; {len(absent)} ausencias ({result.estado})"))
                return self.reply(200, {"ok": True, "day": target, "advisors": len(advisors), "solver": result.estado})
            office = str(body["office"])
            if office not in config.OFICINAS:
                raise ValueError("Oficina desconocida")
            demand_factor = float(body.get("demand_factor", 1))
            missing_first_hour = int(body.get("missing_first_hour", 0))
            if not 0.5 <= demand_factor <= 2 or not 0 <= missing_first_hour <= 10:
                raise ValueError("Parámetros de simulación fuera de rango")
            weekday = pd.Timestamp(target).day_of_week
            default_staff = sum(context["roster"].get(a) == office for a in context["availability"][str(weekday)])
            advisors_count = int(body.get("advisors", default_staff))
            if not 1 <= advisors_count <= 30 or missing_first_hour > advisors_count:
                raise ValueError("Indique entre 1 y 30 asesores y una ausencia válida")
            demand = np.asarray(office_forecast[office]) * demand_factor
            cap = np.full(len(demand), advisors_count, dtype=int)
            cap[:2] = max(0, advisors_count - missing_first_hour)
            aht = float(context["aht"][office])
            samples = np.array([max(1, aht * x) for x in (0.5, 0.75, 1, 1.25, 1.75)])
            result = simulacion.simular_escenario(demand, cap, samples, n_rep=30)
            queue = []; waiting = 0.0
            for arrivals, available in zip(demand, cap):
                waiting = max(0.0, waiting + arrivals - available * 30 / aht)
                queue.append(round(waiting, 1))
            return self.reply(200, {"metrics": {k: round(v, 1) for k, v in result.items()}, "queue_estimate": queue,
                                    "demand": demand.round(1).tolist(), "capacity": cap.tolist()})
        day = str(body["day"])
        row = con.execute("SELECT * FROM schedules WHERE day=?", (day,)).fetchone()
        if not row:
            raise ValueError("No existe malla para esa fecha")
        if path == "/api/edit":
            if row["status"] != "borrador":
                raise ValueError("La malla publicada no se edita; cargue una nueva propuesta")
            advisor, slot, office = str(body["advisor"]), int(body["slot"]), str(body["office"])
            plan = json.loads(row["plan"])
            if advisor not in plan or slot < 0 or slot >= len(plan[advisor]["slots"]) or office not in (*config.OFICINAS, ""):
                raise ValueError("Asignación inválida")
            before = plan[advisor]["slots"][slot]
            plan[advisor]["slots"][slot] = office
            con.execute("UPDATE schedules SET plan=?,updated_at=? WHERE day=?", (json.dumps(plan, ensure_ascii=False), now(), day))
            con.execute("INSERT INTO decisions(at,username,action,detail) VALUES (?,?,?,?)", (now(), user["username"], "ajuste", f"{day} {advisor} {config.slot_label(slot)}: {before or 'descanso'} → {office or 'descanso'}"))
            return self.reply(200, {"ok": True})
        if path == "/api/publish":
            if row["status"] != "borrador":
                raise ValueError("La malla ya está publicada")
            validate_plan(day, json.loads(row["plan"]))
            con.execute("UPDATE schedules SET status='publicada',updated_at=? WHERE day=?", (now(), day))
            con.execute("INSERT INTO decisions(at,username,action,detail) VALUES (?,?,?,?)", (now(), user["username"], "publicación", day))
            advisors = tuple(json.loads(row["plan"]))
            for account in con.execute("SELECT username,advisor FROM users WHERE role='colaborador'"):
                if account["advisor"] in advisors:
                    con.execute("INSERT INTO notifications(username,created_at,message) VALUES (?,?,?)",
                        (account["username"], now(), f"Su programación para {day} está publicada."))
            return self.reply(200, {"ok": True})
        return self.reply(404, {"error": "Ruta no encontrada"})


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--reset-password":
        username = sys.argv[2]
        with connect() as con:
            if not con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                print("Usuario no encontrado. Cuentas: " + ", ".join(r[0] for r in con.execute("SELECT username FROM users")))
                raise SystemExit(1)
            password = getpass.getpass("Nueva contraseña (mínimo 6 caracteres): ")
            if len(password) < 6 or password != getpass.getpass("Confirme la contraseña: "):
                print("Las contraseñas no coinciden o son demasiado cortas.")
                raise SystemExit(1)
            salt = secrets.token_hex(16)
            con.execute("UPDATE users SET salt=?,password_hash=? WHERE username=?", (salt, password_hash(password, salt), username))
            con.execute("DELETE FROM sessions WHERE username=?", (username,))
            con.execute("INSERT INTO decisions(at,username,action,detail) VALUES (?,?,?,?)", (now(), username, "contraseña restablecida", "desde este equipo"))
        print("Contraseña actualizada.")
        raise SystemExit(0)
    if len(sys.argv) != 1:
        raise SystemExit("Uso: python app.py [--reset-password USUARIO]")
    connect().close()
    print(f"Turno Inteligente: http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
