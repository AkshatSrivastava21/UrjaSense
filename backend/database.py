"""
SQLite storage.

Tables
    appliances        smart-plug inventory
    site_readings     one row per 15-minute slot: load, solar, grid import/export, weather, power quality
    energy_readings   one row per slot per appliance (Wh)
    appliance_daily   daily roll-up per appliance (kept in step on every insert, for fast yearly queries)
    injected_events   ground-truth faults planted in the history (used to score the detectors)
    alerts            live alerts raised by the rule engine
    device_readings   raw readings posted by real hardware (ESP32 + PZEM-004T)
    meta              key/value settings (creation date, history start...)

Timestamps are IST strings 'YYYY-MM-DD HH:MM:SS' marking the start of the slot.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Iterator

from . import config
from .appliances import APPLIANCES
from .simulator import InjectedEvent, generate_day, plan_injected_events, site_rows
from .timeutil import SLOT, floor_slot, fmt, now_ist, parse

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS appliances (
    id TEXT PRIMARY KEY, name TEXT, category TEXT, room TEXT, icon TEXT,
    rated_w REAL, standby_w REAL, pf REAL, flexible INTEGER, metered INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS site_readings (
    ts TEXT PRIMARY KEY, load_wh REAL, solar_wh REAL, import_wh REAL, export_wh REAL,
    temp_c REAL, voltage REAL, pf REAL, source TEXT DEFAULT 'history');
CREATE TABLE IF NOT EXISTS energy_readings (
    ts TEXT NOT NULL, appliance_id TEXT NOT NULL, energy_wh REAL NOT NULL,
    PRIMARY KEY (ts, appliance_id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS appliance_daily (
    day TEXT NOT NULL, appliance_id TEXT NOT NULL, energy_wh REAL NOT NULL, on_slots INTEGER NOT NULL,
    PRIMARY KEY (day, appliance_id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS injected_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, appliance_id TEXT,
    start_ts TEXT, end_ts TEXT, description TEXT);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, rule TEXT, severity TEXT, appliance_id TEXT,
    title TEXT, message TEXT, value REAL, threshold REAL, acknowledged INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS device_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, device_id TEXT, voltage REAL, current REAL,
    power REAL, energy_kwh REAL, frequency REAL, pf REAL);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts);
CREATE INDEX IF NOT EXISTS idx_device_ts ON device_readings(device_id, ts);
"""


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.DB_PATH), timeout=30, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, value))


def load_events(conn: sqlite3.Connection) -> list[InjectedEvent]:
    rows = conn.execute("SELECT kind, appliance_id, start_ts, end_ts, description FROM injected_events ORDER BY start_ts")
    return [InjectedEvent(k, a, parse(s), parse(e), desc) for k, a, s, e, desc in rows]


def _refresh_daily(conn: sqlite3.Connection, first_day: str, last_day: str) -> None:
    conn.execute("""
        INSERT INTO appliance_daily(day, appliance_id, energy_wh, on_slots)
        SELECT substr(e.ts, 1, 10), e.appliance_id, SUM(e.energy_wh),
               SUM(CASE WHEN a.standby_w >= a.rated_w OR
                             e.energy_wh > (a.standby_w * 0.25 + 0.05 * a.rated_w * 0.25) THEN 1 ELSE 0 END)
        FROM energy_readings e JOIN appliances a ON a.id = e.appliance_id
        WHERE e.ts >= ? AND e.ts < ?
        GROUP BY substr(e.ts, 1, 10), e.appliance_id
        ON CONFLICT(day, appliance_id) DO UPDATE SET energy_wh=excluded.energy_wh, on_slots=excluded.on_slots
    """, (first_day + " 00:00:00", last_day + " 99"))


def insert_slots(conn: sqlite3.Connection, site: list[tuple], per_app: list[tuple], source: str = "history") -> None:
    if not site:
        return
    conn.executemany("""INSERT OR REPLACE INTO site_readings
        (ts, load_wh, solar_wh, import_wh, export_wh, temp_c, voltage, pf, source)
        VALUES (?,?,?,?,?,?,?,?,'%s')""" % source, site)
    conn.executemany("INSERT OR REPLACE INTO energy_readings(ts, appliance_id, energy_wh) VALUES (?,?,?)", per_app)
    _refresh_daily(conn, site[0][0][:10], site[-1][0][:10])


def initialise(progress=print) -> dict:
    """Create tables, generate the history on first run and backfill any gap up to now."""
    info = {"created": False, "backfilled_slots": 0}
    with db() as conn:
        conn.executescript(SCHEMA)
        conn.executemany("""INSERT OR REPLACE INTO appliances
            (id, name, category, room, icon, rated_w, standby_w, pf, flexible, metered, note)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                         [(a.id, a.name, a.category, a.room, a.icon, a.rated_w, a.standby_w, a.pf,
                           int(a.flexible), int(a.metered), a.note) for a in APPLIANCES])
        now = now_ist()
        end = floor_slot(now)
        if get_meta(conn, "history_start") is None:
            start = datetime(end.year, end.month, end.day) - timedelta(days=config.HISTORY_DAYS)
            events = plan_injected_events(start.date(), (end - timedelta(days=1)).date())
            conn.executemany("INSERT INTO injected_events(kind, appliance_id, start_ts, end_ts, description) "
                             "VALUES (?,?,?,?,?)", [e.as_row() for e in events])
            set_meta(conn, "history_start", fmt(start))
            set_meta(conn, "created", fmt(now))
            set_meta(conn, "seed", str(config.RANDOM_SEED))
            info["created"] = True
            progress(f"  Generating {config.HISTORY_DAYS} days of smart-meter history for "
                     f"{len(APPLIANCES)} appliances ...")
        last = conn.execute("SELECT MAX(ts) FROM site_readings").fetchone()[0]
        cursor = parse(last) + SLOT if last else parse(get_meta(conn, "history_start"))
        events = load_events(conn)
        n = 0
        while cursor < end:
            d = cursor.date()
            day0 = datetime(d.year, d.month, d.day)
            k0 = int((cursor - day0).total_seconds() // (config.SLOT_MINUTES * 60))
            day_end = min(end, day0 + timedelta(days=1))
            k1 = int((day_end - day0).total_seconds() // (config.SLOT_MINUTES * 60))
            site, per_app = site_rows(generate_day(d, events), k0, k1)
            insert_slots(conn, site, per_app)
            n += len(site)
            cursor = day_end
            if info["created"] and d.day == 1:
                conn.commit()
        info["backfilled_slots"] = n
        info["history_start"] = get_meta(conn, "history_start")
        info["rows"] = conn.execute("SELECT COUNT(*) FROM energy_readings").fetchone()[0]
    return info


def rows(sql: str, params: tuple = ()) -> list[tuple]:
    with db() as conn:
        return conn.execute(sql, params).fetchall()


def scalar(sql: str, params: tuple = (), default=None):
    with db() as conn:
        r = conn.execute(sql, params).fetchone()
    return default if r is None or r[0] is None else r[0]


def db_stats() -> dict:
    with db() as conn:
        out = {
            "site_rows": conn.execute("SELECT COUNT(*) FROM site_readings").fetchone()[0],
            "appliance_rows": conn.execute("SELECT COUNT(*) FROM energy_readings").fetchone()[0],
            "alerts": conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0],
            "device_rows": conn.execute("SELECT COUNT(*) FROM device_readings").fetchone()[0],
            "first_ts": conn.execute("SELECT MIN(ts) FROM site_readings").fetchone()[0],
            "last_ts": conn.execute("SELECT MAX(ts) FROM site_readings").fetchone()[0],
        }
    try:
        out["size_mb"] = round(config.DB_PATH.stat().st_size / 1e6, 1)
    except OSError:
        out["size_mb"] = None
    return out
