"""
UrjaSense web application (FastAPI).

Start with `python run.py`, then open http://localhost:8000
Interactive API documentation: http://localhost:8000/docs
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Optional

import numpy as np
from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import analytics, config, database, optimizer, recommendations, tariff, whatif
from .anomaly import AnomalyDetector
from .appliances import APPLIANCES
from .forecasting import Forecaster
from .live import FAULTS, LiveEngine
from .timeutil import day_start, days_in_month, floor_hour, fmt, month_start, next_month_start, now_ist

log = logging.getLogger("urjasense")


def _np_default(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, datetime):
        return fmt(o)
    raise TypeError(f"not JSON serialisable: {type(o)}")


class NumpyJSON(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, default=_np_default, allow_nan=False, separators=(",", ":")).encode("utf-8")


# --------------------------------------------------------------------------- shared state
class State:
    def __init__(self) -> None:
        self.forecaster = Forecaster()
        self.detector = AnomalyDetector()
        self.engine: LiveEngine | None = None
        self.started = now_ist()
        self.init_info: dict = {}
        self.cache: dict[str, tuple[float, object]] = {}
        self.cache_lock = threading.Lock()
        self.warm = False
        self.retraining = False

    def cached(self, key: str, ttl: float, fn):
        now = time.monotonic()
        with self.cache_lock:
            hit = self.cache.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
        value = fn()
        with self.cache_lock:
            self.cache[key] = (now, value)
        return value

    def invalidate(self, prefix: str = "") -> None:
        with self.cache_lock:
            for k in [k for k in self.cache if k.startswith(prefix)]:
                del self.cache[k]

    def warm_up(self) -> None:
        """Train the models and run the detectors in the background after start-up."""
        try:
            log.info("Training forecasting models ...")
            info = self.forecaster.train()
            log.info("Forecaster ready: %s (MAE %.3f kWh/h) in %.1fs", info["selected_model"],
                     next(r["mae"] for r in self.forecaster.leaderboard if r["selected"]), info["seconds"])
            if self.engine:
                self.engine.set_forecast(self.forecaster.forecast())
            log.info("Running anomaly detection ...")
            r = self.detector.run()
            ev = r["evaluation"]
            if ev.get("available"):
                log.info("Anomaly detection: %d incidents, recall %.0f%%, precision %.0f%%",
                         r["summary"]["count"], ev["recall"] * 100, ev["precision"] * 100)
            self.invalidate()
            self.warm = True
        except Exception:  # pragma: no cover - logged, the dashboard shows the status
            log.exception("Background warm-up failed")

    def maintenance(self) -> None:
        """Hourly forecast refresh and nightly retraining."""
        last_hour, last_day = floor_hour(now_ist()), now_ist().date()
        while True:
            time.sleep(30)
            try:
                now = now_ist()
                if floor_hour(now) != last_hour and self.forecaster.ready and self.engine:
                    last_hour = floor_hour(now)
                    self.engine.set_forecast(self.forecaster.forecast())
                    self.invalidate("opt")
                if now.date() != last_day and now.hour >= 0 and now.minute >= 5:
                    last_day = now.date()
                    self.forecaster.train()
                    self.detector.run()
                    self.invalidate()
            except Exception:  # pragma: no cover
                log.exception("Maintenance step failed")


state = State()


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def broadcast(self, msg: dict) -> None:
        if not self.clients:
            return
        text = json.dumps(msg, default=_np_default, separators=(",", ":"))
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                self.disconnect(ws)


hub = Hub()


async def live_loop() -> None:
    while True:
        t0 = time.monotonic()
        try:
            sample = await asyncio.to_thread(state.engine.tick)
            await hub.broadcast(sample)
            for alert in state.engine.take_alerts():
                await hub.broadcast({"type": "alert", **alert})
        except Exception:  # pragma: no cover - keep streaming whatever happens
            log.exception("Live tick failed")
        await asyncio.sleep(max(0.05, config.TICK_SECONDS - (time.monotonic() - t0)))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    t = time.perf_counter()
    state.init_info = await asyncio.to_thread(database.initialise, log.info)
    log.info("Database ready (%s rows) in %.1fs", f"{state.init_info.get('rows', 0):,}", time.perf_counter() - t)
    state.engine = LiveEngine()
    threading.Thread(target=state.warm_up, daemon=True, name="warm-up").start()
    threading.Thread(target=state.maintenance, daemon=True, name="maintenance").start()
    task = asyncio.create_task(live_loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(
    title="UrjaSense API",
    version=config.APP_VERSION,
    description=f"{config.APP_TAGLINE}. Live data streams over the WebSocket at `/ws/live`.",
    default_response_class=NumpyJSON,
    lifespan=lifespan,
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# --------------------------------------------------------------------------- helpers
def _projection(now: datetime) -> dict:
    """Month-end grid import/export: actuals so far + ML forecast + 7-day run-rate beyond it."""
    m0, m1 = month_start(now), next_month_start(now)
    part = state.engine.partial() if state.engine else None
    mtd = analytics.period_totals(m0, analytics.floor_slot(now), part)
    imp, exp = mtd["import_kwh"], mtd["export_kwh"]
    method = "run-rate"
    covered_until = now
    if state.forecaster.ready:
        fc = state.forecaster.forecast(now)
        for h, p50, sol in zip(fc["hours"], fc["p50"], fc["solar"]):
            ht = datetime.strptime(h, "%Y-%m-%d %H:%M:%S")
            if ht < floor_hour(now) or ht >= m1:
                continue
            frac = 1.0 if ht > floor_hour(now) else 1 - now.minute / 60
            imp += max(p50 - sol, 0) * frac
            exp += max(sol - p50, 0) * frac
            covered_until = max(covered_until, ht + timedelta(hours=1))
        method = "ML forecast + 7-day run-rate"
    remaining_days = max((m1 - max(covered_until, now)).total_seconds() / 86400, 0.0)
    if remaining_days > 0:
        last7 = analytics.period_totals(day_start(now) - timedelta(days=7), day_start(now))
        imp += last7["import_kwh"] / 7 * remaining_days
        exp += last7["export_kwh"] / 7 * remaining_days
    return {"import_kwh": imp, "export_kwh": exp, "method": method}


def _need_ready(component, name: str):
    if not component.ready:
        return NumpyJSON({"ready": False, "status": component.status, "component": name})
    return None


# --------------------------------------------------------------------------- pages
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(config.FRONTEND_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/assets", StaticFiles(directory=str(config.FRONTEND_DIR / "assets")), name="assets")


# --------------------------------------------------------------------------- system
@app.get("/api/health", tags=["system"])
def health():
    return {"status": "ok", "time": fmt(now_ist()), "uptime_s": round((now_ist() - state.started).total_seconds()),
            "forecaster": state.forecaster.status, "detector": state.detector.status,
            "clients": len(hub.clients)}


@app.get("/api/meta", tags=["system"])
def meta():
    return {
        "app": {"name": config.APP_NAME, "tagline": config.APP_TAGLINE, "version": config.APP_VERSION},
        "site": config.SITE,
        "appliances": [{"id": a.id, "name": a.name, "category": a.category, "room": a.room, "icon": a.icon,
                        "rated_w": a.rated_w, "standby_w": a.standby_w, "pf": a.pf, "flexible": a.flexible,
                        "metered": a.metered, "note": a.note} for a in APPLIANCES],
        "categories": [{"id": c, "label": l} for c, l in config.CATEGORIES],
        "tariff": tariff.tariff_info(),
        "emission_factor": config.GRID_EMISSION_FACTOR, "emission_source": config.EMISSION_SOURCE,
        "kg_co2_per_tree_year": config.KG_CO2_PER_TREE_YEAR,
        "tick_seconds": config.TICK_SECONDS, "alert_rules": config.ALERT_RULES,
        "faults": [{"kind": k, "label": v["label"], "seconds": v["seconds"]} for k, v in FAULTS.items()],
        "database": database.db_stats(), "history_start": state.init_info.get("history_start"),
        "server_time": fmt(now_ist()), "mode": "live",
        "ingest": {"endpoint": "/api/ingest", "header": "X-API-Key",
                   "key_hint": config.API_KEY[:4] + "..." + config.API_KEY[-2:]},
        "models": {"forecaster": state.forecaster.status, "detector": state.detector.status},
    }


# --------------------------------------------------------------------------- analytics
@app.get("/api/summary", tags=["analytics"])
def summary():
    now = now_ist()
    proj = state.cached(f"proj:{now.strftime('%Y-%m-%d %H')}:{now.minute // 5}", 120, lambda: _projection(now))
    return analytics.summary(now, state.engine.partial() if state.engine else None, proj)


@app.get("/api/series", tags=["analytics"])
def series(range: str = Query("24h", pattern="^(24h|7d|30d|12m)$")):
    return state.cached(f"series:{range}:{now_ist().strftime('%H:%M')[:4]}", 60, lambda: analytics.series(range))


@app.get("/api/categories", tags=["analytics"])
def categories(range: str = Query("30d", pattern="^(24h|7d|30d|12m)$")):
    return state.cached(f"cat:{range}", 120, lambda: analytics.category_series(range))


@app.get("/api/breakdown", tags=["analytics"])
def breakdown(range: str = Query("30d", pattern="^(today|7d|30d|12m)$")):
    return state.cached(f"brk:{range}", 120, lambda: analytics.breakdown(range))


@app.get("/api/heatmap", tags=["analytics"])
def heatmap(days: int = Query(30, ge=7, le=120)):
    return state.cached(f"heat:{days}", 300, lambda: analytics.heatmap(days))


@app.get("/api/profiles", tags=["analytics"])
def profiles(days: int = Query(60, ge=7, le=365)):
    return state.cached(f"prof:{days}", 600, lambda: analytics.profiles(days))


@app.get("/api/stats", tags=["analytics"])
def stats(days: int = Query(30, ge=1, le=365)):
    return state.cached(f"stats:{days}", 300, lambda: analytics.load_stats(days))


# --------------------------------------------------------------------------- AI
@app.get("/api/forecast", tags=["ai"])
def forecast(hours: int = Query(48, ge=24, le=48)):
    nr = _need_ready(state.forecaster, "forecaster")
    if nr:
        return nr
    now = now_ist()
    fc = state.forecaster.forecast(now, hours)
    actual = database.rows("""SELECT substr(ts, 1, 13) h, SUM(load_wh) / 1000.0, COUNT(*) FROM site_readings
                              WHERE ts >= ? GROUP BY h ORDER BY h""", (fmt(floor_hour(now) - timedelta(hours=48)),))
    return {**fc, "actual": {"hours": [r[0] + ":00:00" for r in actual], "kwh": [round(r[1], 3) for r in actual],
                             "complete": [r[2] == 4 for r in actual]},
            "projection": state.cached(f"proj:{now.strftime('%Y-%m-%d %H')}:{now.minute // 5}", 120,
                                       lambda: _projection(now))}


@app.get("/api/model", tags=["ai"])
def model():
    return state.forecaster.describe()


@app.post("/api/model/retrain", tags=["ai"], status_code=202)
def retrain():
    if state.retraining:
        return {"started": False, "status": "already training"}

    def job():
        state.retraining = True
        try:
            state.forecaster.train()
            if state.engine:
                state.engine.set_forecast(state.forecaster.forecast())
            state.invalidate()
        finally:
            state.retraining = False

    threading.Thread(target=job, daemon=True).start()
    return {"started": True, "status": "training"}


@app.get("/api/anomalies", tags=["ai"])
def anomalies():
    nr = _need_ready(state.detector, "detector")
    if nr:
        return nr
    daily = database.rows("""SELECT substr(ts, 1, 10) d, SUM(load_wh) / 1000.0 FROM site_readings
                             WHERE ts < ? GROUP BY d ORDER BY d""", (fmt(day_start(now_ist())),))
    return {**state.detector.describe(),
            "daily": {"days": [r[0] for r in daily], "kwh": [round(r[1], 2) for r in daily]}}


@app.get("/api/optimize", tags=["ai"])
def optimize(tasks: Optional[str] = None, limit_kw: float = Query(None, gt=0.5, le=50),
             comfort: float = Query(None, ge=0, le=20)):
    include = [t for t in tasks.split(",") if t] if tasks else None
    key = f"opt:{tasks}:{limit_kw}:{comfort}:{floor_hour(now_ist())}:{state.forecaster.ready}"
    try:
        return state.cached(key, 600, lambda: optimizer.optimize(
            forecaster=state.forecaster, include=include, limit_kw=limit_kw, comfort_weight=comfort))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/recommendations", tags=["ai"])
def recs():
    def build():
        opt = optimizer.optimize(forecaster=state.forecaster)
        return {"recommendations": recommendations.recommendations(
            optimization=opt, anomalies=state.detector.result if state.detector.ready else None),
            "rate_used": round(tariff.marginal_rate(250) * tariff.surcharge_multiplier(), 2)}
    return state.cached(f"recs:{state.detector.ready}:{state.forecaster.ready}", 900, build)


# --------------------------------------------------------------------------- billing
@app.get("/api/bill", tags=["billing"])
def bill(month: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$")):
    now = now_ist()
    when = datetime.strptime(month + "-01", "%Y-%m-%d") if month else now
    part = state.engine.partial() if state.engine and not month else None
    b = analytics.month_bill(when, upto=analytics.floor_slot(now), partial=part)
    flat = analytics.month_bill(when, upto=analytics.floor_slot(now), partial=part, tod=False)
    b["flat_total"] = flat["total"]
    b["tod_difference"] = round(b["total"] - flat["total"], 2)
    b["tariff"] = tariff.tariff_info()
    return b


@app.get("/api/bills", tags=["billing"])
def bills(months: int = Query(12, ge=1, le=24)):
    return state.cached(f"bills:{months}", 300, lambda: {"months": analytics.bill_history(months)})


@app.get("/api/whatif/basis", tags=["billing"])
def whatif_basis():
    return state.cached("whatif", 3600, whatif.basis)


# --------------------------------------------------------------------------- alerts & simulation
@app.get("/api/alerts", tags=["alerts"])
def alerts(limit: int = Query(50, ge=1, le=500)):
    rws = database.rows("""SELECT id, ts, rule, severity, appliance_id, title, message, value, threshold, acknowledged
                           FROM alerts ORDER BY id DESC LIMIT ?""", (limit,))
    keys = ["id", "ts", "rule", "severity", "appliance_id", "title", "message", "value", "threshold", "acknowledged"]
    return {"alerts": [dict(zip(keys, r)) for r in rws]}


@app.post("/api/alerts/{alert_id}/ack", tags=["alerts"])
def ack(alert_id: int):
    with database.db() as conn:
        n = conn.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,)).rowcount
    if not n:
        raise HTTPException(404, "No alert with that id")
    return {"id": alert_id, "acknowledged": True}


@app.post("/api/alerts/ack-all", tags=["alerts"])
def ack_all():
    with database.db() as conn:
        n = conn.execute("UPDATE alerts SET acknowledged = 1 WHERE acknowledged = 0").rowcount
    return {"acknowledged": n}


class FaultRequest(BaseModel):
    kind: str = Field(..., description="overload | voltage_sag | fridge_fault | ac_left_on | vampire_load")


@app.post("/api/simulate/fault", tags=["simulation"])
def simulate_fault(req: FaultRequest):
    try:
        return state.engine.inject(req.kind)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/simulate/clear", tags=["simulation"])
def simulate_clear():
    state.engine.clear_faults()
    return {"cleared": True}


# --------------------------------------------------------------------------- hardware
class Reading(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_.\-]+$")
    voltage: float = Field(..., ge=0, le=300, description="RMS volts")
    current: float = Field(..., ge=0, le=100, description="RMS amperes")
    power: float = Field(..., ge=0, le=25000, description="Active power, watts")
    energy_kwh: Optional[float] = Field(None, ge=0, description="Meter's cumulative energy")
    frequency: Optional[float] = Field(None, ge=40, le=70)
    pf: Optional[float] = Field(None, ge=0, le=1)


@app.post("/api/ingest", tags=["hardware"], status_code=201)
def ingest(reading: Reading, x_api_key: Optional[str] = Header(None)):
    if x_api_key != config.API_KEY:
        raise HTTPException(401, "Missing or wrong X-API-Key header")
    ts = fmt(now_ist())
    with database.db() as conn:
        conn.execute("""INSERT INTO device_readings(ts, device_id, voltage, current, power, energy_kwh, frequency, pf)
                        VALUES (?,?,?,?,?,?,?,?)""",
                     (ts, reading.device_id, reading.voltage, reading.current, reading.power, reading.energy_kwh,
                      reading.frequency, reading.pf))
    state.engine.ingest(reading.device_id, reading.model_dump())
    return {"stored": True, "ts": ts}


@app.get("/api/devices", tags=["hardware"])
def devices():
    live = state.engine.hardware(now_ist()) if state.engine else []
    recent = {}
    for d in live:
        rws = database.rows("""SELECT ts, power, voltage FROM device_readings WHERE device_id = ?
                               ORDER BY id DESC LIMIT 120""", (d["device_id"],))
        recent[d["device_id"]] = [{"ts": r[0], "power": r[1], "voltage": r[2]} for r in reversed(rws)]
    return {"devices": live, "recent": recent}


# --------------------------------------------------------------------------- downloads
def _csv(header: list[str], data: list[list], filename: str) -> StreamingResponse:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(data)
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/export/readings.csv", tags=["downloads"])
def export_readings(days: int = Query(7, ge=1, le=90)):
    header, data = analytics.export_rows(days)
    return _csv(header, data, f"urjasense_readings_{days}d.csv")


@app.get("/api/export/daily.csv", tags=["downloads"])
def export_daily(days: int = Query(365, ge=7, le=1000)):
    start = day_start(now_ist()) - timedelta(days=days)
    site = database.rows("""SELECT substr(ts, 1, 10) d, SUM(load_wh) / 1000.0, SUM(solar_wh) / 1000.0,
                                   SUM(import_wh) / 1000.0, SUM(export_wh) / 1000.0, MIN(temp_c), MAX(temp_c),
                                   MIN(voltage), MAX(voltage)
                            FROM site_readings WHERE ts >= ? GROUP BY d ORDER BY d""", (fmt(start),))
    header = ["date", "load_kwh", "solar_kwh", "grid_import_kwh", "grid_export_kwh", "temp_min_c", "temp_max_c",
              "voltage_min", "voltage_max"]
    return _csv(header, [[r[0]] + [round(x, 3) for x in r[1:]] for r in site], f"urjasense_daily_{days}d.csv")


# --------------------------------------------------------------------------- websocket
@app.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    await hub.connect(ws)
    try:
        recent = alerts(limit=20)["alerts"]
        await ws.send_text(json.dumps({"type": "hello", "tick_seconds": config.TICK_SECONDS,
                                       "buffer": list(state.engine.buffer) if state.engine else [],
                                       "last": state.engine.last_sample if state.engine else None,
                                       "alerts": recent}, default=_np_default))
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(ws)
