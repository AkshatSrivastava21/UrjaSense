"""
Live engine: produces a reading from every smart plug and the main meter every
TICK_SECONDS, accumulates them into 15-minute slots that are written to the database,
and runs the real-time alert rules.

The appliance schedule comes from the same habit model as the history, so what you see
live at 20:00 matches what the history says usually happens at 20:00. Within a session,
each appliance draws power the way the real thing does: an inverter AC modulates, a
fridge compressor cycles on and off, a geyser heats then cycles on its thermostat, an
induction hob pulses, a washing machine goes through fill / wash / drain / spin.

Demo faults can be injected from the dashboard to show the alert engine at work.
"""
from __future__ import annotations

import math
import threading
from collections import deque
from datetime import date, datetime, timedelta

import numpy as np

from . import config, tariff, weather
from .appliances import APPLIANCES, BY_ID, Appliance, duty
from .database import db, insert_slots, load_events
from .simulator import generate_day, sessions_for_day, site_rows
from .timeutil import SLOT, day_start, floor_slot, fmt, hour_float, now_ist

R = config.ALERT_RULES
FAULTS = {
    "overload": {"seconds": 60, "label": "Overload: geyser, both ACs, induction, pump, iron and EV at once"},
    "voltage_sag": {"seconds": 40, "label": "Supply voltage sag to ~196 V"},
    "fridge_fault": {"seconds": 90, "label": "Refrigerator compressor fault (2.6x rated power)"},
    "ac_left_on": {"seconds": 120, "label": "Living room AC left running"},
    "vampire_load": {"seconds": 120, "label": "Hidden 260 W load not on any smart plug"},
}


class LiveEngine:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rng = np.random.default_rng()
        self.buffer: deque = deque(maxlen=int(config.LIVE_BUFFER_SECONDS / config.TICK_SECONDS))
        self.faults: list[dict] = []
        self.devices: dict[str, dict] = {}
        self.forecast_kw: dict[str, float] = {}
        self.pending_alerts: list[dict] = []
        self.counters: dict[str, int] = {}
        self.last_alert: dict[str, datetime] = {}
        self.on_since: dict[str, datetime | None] = {a.id: None for a in APPLIANCES}
        self.offsets = {a.id: float(self.rng.uniform(0, 3600)) for a in APPLIANCES}
        self.cloud = 1.0
        self.freq = 50.0
        self.recent_load: deque = deque(maxlen=int(120 / config.TICK_SECONDS))
        self._sessions: dict[date, dict[str, list[tuple[datetime, datetime, float]]]] = {}
        now = now_ist()
        self.last_tick = now
        self.slot_start = floor_slot(now)
        self._reset_acc()
        self.today: dict = {}
        self.month_import_kwh = 0.0
        self.refresh_totals(now)
        self.last_sample: dict | None = None

    # ------------------------------------------------------------------ bookkeeping
    def _reset_acc(self) -> None:
        self.acc = np.zeros(len(APPLIANCES))
        self.acc_solar = self.acc_import = self.acc_export = 0.0
        self.v_sum = self.pf_sum = 0.0
        self.n = 0
        self.covered = 0.0

    def refresh_totals(self, now: datetime) -> None:
        """Totals of today's completed slots (the live tick adds the slot in progress)."""
        with db() as conn:
            rws = conn.execute("""SELECT ts, load_wh, solar_wh, import_wh, export_wh FROM site_readings
                                  WHERE ts >= ? AND ts < ?""", (fmt(day_start(now)), fmt(floor_slot(now)))).fetchall()
            m = conn.execute("SELECT COALESCE(SUM(import_wh), 0) FROM site_readings WHERE ts >= ?",
                             (now.strftime("%Y-%m-01 00:00:00"),)).fetchone()[0]
        self.month_import_kwh = m / 1000.0
        load = solar = imp = exp = cost = 0.0
        for ts, l, s, i, e in rws:
            h = int(ts[11:13]) + int(ts[14:16]) / 60
            load, solar, imp, exp = load + l, solar + s, imp + i, exp + e
            cost += i / 1000 * tariff.price_per_kwh(h, self.month_import_kwh) - e / 1000 * config.TARIFF["export_credit_per_kwh"]
        self.today = {"day": now.date(), "load_wh": load, "solar_wh": solar, "import_wh": imp,
                      "export_wh": exp, "cost": cost}

    def partial(self) -> dict:
        """The slot in progress, for the summary endpoint."""
        with self.lock:
            return {"load_wh": float(self.acc.sum()), "solar_wh": self.acc_solar, "import_wh": self.acc_import,
                    "export_wh": self.acc_export,
                    "period": tariff.tod_period(hour_float(self.slot_start))["name"]}

    def set_forecast(self, fc: dict) -> None:
        if fc and fc.get("ready"):
            self.forecast_kw = {h[:13]: (p50, p90) for h, p50, p90 in zip(fc["hours"], fc["p50"], fc["p90"])}

    # ------------------------------------------------------------------ schedule
    def _day_sessions(self, d: date) -> dict[str, list[tuple[datetime, datetime, float]]]:
        if d not in self._sessions:
            day0 = datetime(d.year, d.month, d.day)
            out = {}
            for a in APPLIANCES:
                out[a.id] = [(day0 + timedelta(hours=s), day0 + timedelta(hours=e), k)
                             for s, e, k in sessions_for_day(a, d)]
            self._sessions[d] = out
            for old in [k for k in self._sessions if k < d - timedelta(days=2)]:
                del self._sessions[old]
        return self._sessions[d]

    def active_session(self, app: Appliance, t: datetime) -> tuple[datetime, datetime, float] | None:
        for d in (t.date(), t.date() - timedelta(days=1)):
            for s in self._day_sessions(d)[app.id]:
                if s[0] <= t < s[1]:
                    return s
        return None

    # ------------------------------------------------------------------ physics
    def _instant_w(self, app: Appliance, t: datetime, temp: float, sess) -> float:
        ts = t.timestamp() + self.offsets[app.id]
        noise = 1.0 + self.rng.normal(0, 0.015)
        if sess is None:
            return app.standby_w * (1 + self.rng.normal(0, 0.03)) if app.standby_w else 0.0
        start, _, scale = sess
        r = app.rated_w
        k = app.kind
        if k == "inverter_ac":
            return r * float(duty(k, temp)) * scale * (1 + 0.05 * math.sin(2 * math.pi * ts / 240)) * noise
        if k == "compressor":
            d = float(duty(k, temp))
            period = 24 * 60
            on = (ts % period) < d * period
            return r * noise if on else 3.0
        if k == "geyser":
            if (t - start).total_seconds() < 20 * 60:
                return r * noise
            return r * noise if (ts % 360) < 0.78 * 360 else 0.0
        if k == "heater":
            d = float(duty(k, temp))
            return r * noise if (ts % 600) < d * 600 else 1.0
        if k == "fan":
            return r * float(duty(k, temp)) * scale * noise
        if k == "pulsed":
            u = (math.sin(math.floor(ts / 20) * 12.9898) * 43758.5453) % 1.0
            return r * (0.3 + 0.7 * u) * scale * noise
        if k == "iron":
            return r * noise if (ts % 60) < 0.55 * 60 else 0.0
        if k == "washer":
            p = ((t - start).total_seconds() / 60.0) % 15
            if p < 3:
                return 60 * noise
            if p < 10:
                return r * (0.55 + 0.15 * math.sin(ts / 7.0)) * noise
            if p < 13:
                return 120 * noise
            return r * noise
        return r * scale * noise

    # ------------------------------------------------------------------ faults
    def inject(self, kind: str) -> dict:
        if kind not in FAULTS:
            raise ValueError(f"unknown fault '{kind}'. Choose from: {', '.join(FAULTS)}")
        now = now_ist()
        with self.lock:
            self.faults = [f for f in self.faults if f["kind"] != kind]
            f = {"kind": kind, "label": FAULTS[kind]["label"], "started": fmt(now),
                 "until": now + timedelta(seconds=FAULTS[kind]["seconds"])}
            self.faults.append(f)
        return {"kind": kind, "label": f["label"], "seconds": FAULTS[kind]["seconds"], "until": fmt(f["until"])}

    def clear_faults(self) -> None:
        with self.lock:
            self.faults = []

    def _active_faults(self, t: datetime) -> set[str]:
        with self.lock:
            self.faults = [f for f in self.faults if f["until"] > t]
            return {f["kind"] for f in self.faults}

    # ------------------------------------------------------------------ hardware
    def ingest(self, device_id: str, reading: dict) -> None:
        with self.lock:
            dev = self.devices.setdefault(device_id, {"device_id": device_id, "first_seen": fmt(now_ist()),
                                                      "offline_alerted": False})
            dev.update(reading)
            dev["last_seen_dt"] = now_ist()
            dev["last_seen"] = fmt(dev["last_seen_dt"])
            dev["offline_alerted"] = False
            dev["count"] = dev.get("count", 0) + 1

    def hardware(self, t: datetime) -> list[dict]:
        out = []
        with self.lock:
            for d in self.devices.values():
                age = (t - d["last_seen_dt"]).total_seconds()
                out.append({k: v for k, v in d.items() if k not in ("last_seen_dt", "offline_alerted")} |
                           {"online": age <= 30, "age_seconds": round(age, 1)})
        return out

    # ------------------------------------------------------------------ the tick
    def tick(self, t: datetime | None = None) -> dict:
        t = t or now_ist()
        dt = min(max((t - self.last_tick).total_seconds(), 0.0), 3 * config.TICK_SECONDS)
        if floor_slot(t) > self.slot_start:
            self._close_slot(floor_slot(t))
        if self.today.get("day") != t.date():
            self.refresh_totals(t)
        faults = self._active_faults(t)
        temp = weather.temp_at(t)
        watts = np.zeros(len(APPLIANCES))
        for i, app in enumerate(APPLIANCES):
            watts[i] = self._instant_w(app, t, temp, self.active_session(app, t))
        idx = {a.id: i for i, a in enumerate(APPLIANCES)}
        if "overload" in faults:
            for a_id in ("geyser", "ac_bedroom", "ac_living", "kitchen", "ev_charger", "water_pump", "iron"):
                watts[idx[a_id]] = BY_ID[a_id].rated_w * (1 + self.rng.normal(0, 0.01))
        if "fridge_fault" in faults:
            watts[idx["fridge"]] = BY_ID["fridge"].rated_w * 2.6 * (1 + self.rng.normal(0, 0.02))
        if "ac_left_on" in faults:
            watts[idx["ac_living"]] = 1100 * (1 + self.rng.normal(0, 0.02))
        if "vampire_load" in faults:
            watts[idx["other"]] += 260.0
        watts = np.maximum(watts, 0.0)

        self.cloud = float(np.clip(self.cloud + 0.08 * (1 - self.cloud) + self.rng.normal(0, 0.012), 0.55, 1.05))
        solar = weather.solar_kw_at(t, cloud=self.cloud) * 1000.0
        load = float(watts.sum())
        imp, exp = max(load - solar, 0.0), max(solar - load, 0.0)
        pfs = np.array([a.pf for a in APPLIANCES])
        va = float((watts / pfs).sum())
        pf = load / va if va > 0 else 1.0
        doy = t.timetuple().tm_yday
        h = hour_float(t)
        dip = 2.5 if 18.5 <= h < 22.5 else (1.0 if 7 <= h < 10 else 0.0)
        voltage = 231.5 + 1.2 * math.sin(2 * math.pi * (doy - 80) / 365) - 0.45 * load / 1000 - dip \
            + float(self.rng.normal(0, 0.5))
        if "voltage_sag" in faults:
            voltage = 196.0 + float(self.rng.normal(0, 1.2))
        current = va / voltage if voltage > 0 else 0.0
        self.freq = float(np.clip(self.freq + 0.15 * (50.0 - self.freq) + self.rng.normal(0, 0.008), 49.85, 50.1))

        with self.lock:
            self.acc += watts * dt / 3600.0
            self.acc_solar += solar * dt / 3600.0
            self.acc_import += imp * dt / 3600.0
            self.acc_export += exp * dt / 3600.0
            self.v_sum += voltage
            self.pf_sum += pf
            self.n += 1
            self.covered += dt
        self.last_tick = t

        period = tariff.tod_period(h)
        price = tariff.price_per_kwh(h, self.month_import_kwh)
        part_cost = self.acc_import / 1000 * price - self.acc_export / 1000 * config.TARIFF["export_credit_per_kwh"]
        today_load = (self.today["load_wh"] + float(self.acc.sum())) / 1000
        today_import = (self.today["import_wh"] + self.acc_import) / 1000
        sample = {
            "type": "tick", "ts": fmt(t), "load_w": round(load, 1), "solar_w": round(solar, 1),
            "import_w": round(imp, 1), "export_w": round(exp, 1), "voltage": round(voltage, 1),
            "current": round(current, 2), "pf": round(pf, 3), "frequency": round(self.freq, 3),
            "temp_c": round(temp, 1), "price": round(price, 3), "tod": period["name"],
            "apps": {a.id: [round(float(w), 1), int(w > max(a.standby_w * 2, a.rated_w * 0.08))]
                     for a, w in zip(APPLIANCES, watts)},
            "today": {"load_kwh": round(today_load, 3), "import_kwh": round(today_import, 3),
                      "export_kwh": round((self.today["export_wh"] + self.acc_export) / 1000, 3),
                      "solar_kwh": round((self.today["solar_wh"] + self.acc_solar) / 1000, 3),
                      "cost": round(self.today["cost"] + part_cost, 2),
                      "co2_kg": round(today_import * config.GRID_EMISSION_FACTOR, 3)},
            "faults": sorted(faults),
            "hardware": self.hardware(t),
        }
        self._rules(t, sample, watts)
        self.buffer.append({k: sample[k] for k in ("ts", "load_w", "solar_w", "import_w", "voltage")})
        self.last_sample = sample
        return sample

    def _close_slot(self, new_slot: datetime) -> None:
        """Write the finished slot (and fill any slots missed while the computer slept)."""
        with self.lock:
            covered, acc = self.covered, self.acc.copy()
            solar, imp, exp = self.acc_solar, self.acc_import, self.acc_export
            v = self.v_sum / self.n if self.n else config.SITE["nominal_voltage"]
            pf = self.pf_sum / self.n if self.n else 0.95
            self._reset_acc()
        slot = self.slot_start
        with db() as conn:
            if covered >= 120:
                f = (config.SLOT_MINUTES * 60) / covered
                load = acc.sum() * f
                site = [(fmt(slot), round(load, 2), round(solar * f, 2), round(imp * f, 2), round(exp * f, 2),
                         round(weather.temp_at(slot + SLOT / 2), 2), round(v, 2), round(pf, 3))]
                per = [(fmt(slot), a.id, round(float(acc[i] * f), 2)) for i, a in enumerate(APPLIANCES)]
                insert_slots(conn, site, per, source="live")
                cursor = slot + SLOT
            else:
                cursor = slot
            events = load_events(conn)
            while cursor < new_slot:      # slots the live loop did not see (start-up or sleep)
                d = cursor.date()
                day0 = datetime(d.year, d.month, d.day)
                k0 = int((cursor - day0).total_seconds() // (config.SLOT_MINUTES * 60))
                stop = min(new_slot, day0 + timedelta(days=1))
                k1 = int((stop - day0).total_seconds() // (config.SLOT_MINUTES * 60))
                site, per = site_rows(generate_day(d, events), k0, k1)
                existing = {r[0] for r in conn.execute("SELECT ts FROM site_readings WHERE ts >= ? AND ts < ?",
                                                       (fmt(cursor), fmt(stop)))}
                site = [r for r in site if r[0] not in existing]
                per = [r for r in per if r[0] not in existing]
                insert_slots(conn, site, per)
                cursor = stop
        self.slot_start = new_slot
        self.refresh_totals(new_slot)

    # ------------------------------------------------------------------ alert rules
    def _streak(self, key: str, cond: bool) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1 if cond else 0
        return self.counters[key]

    def _raise(self, t: datetime, key: str, rule: str, severity: str, appliance_id: str | None,
               title: str, message: str, value: float, threshold: float) -> None:
        last = self.last_alert.get(key)
        if last and (t - last).total_seconds() < R["cooldown_seconds"]:
            return
        self.last_alert[key] = t
        alert = {"ts": fmt(t), "rule": rule, "severity": severity, "appliance_id": appliance_id,
                 "title": title, "message": message, "value": round(value, 2), "threshold": round(threshold, 2),
                 "acknowledged": 0}
        with db() as conn:
            cur = conn.execute("""INSERT INTO alerts(ts, rule, severity, appliance_id, title, message, value,
                                  threshold) VALUES (?,?,?,?,?,?,?,?)""",
                               (alert["ts"], rule, severity, appliance_id, title, message, alert["value"],
                                alert["threshold"]))
            alert["id"] = cur.lastrowid
        self.pending_alerts.append(alert)

    def take_alerts(self) -> list[dict]:
        out, self.pending_alerts = self.pending_alerts, []
        return out

    def _rules(self, t: datetime, s: dict, watts: np.ndarray) -> None:
        limit_w = config.SITE["sanctioned_load_kw"] * 1000
        if self._streak("overload", s["import_w"] > limit_w) >= 3:
            self._raise(t, "overload", "overload", "critical", None, "Grid import above sanctioned load",
                        f"Drawing {s['import_w'] / 1000:.1f} kW from the grid against a sanctioned load of "
                        f"{limit_w / 1000:.0f} kW. The main breaker may trip - switch off the geyser or an AC.",
                        s["import_w"] / 1000, limit_w / 1000)
        v = s["voltage"]
        if self._streak("v_crit_low", v < R["voltage_crit_low"]) >= 2:
            self._raise(t, "v_crit_low", "voltage", "critical", None, "Severe under-voltage",
                        f"Supply at {v:.0f} V, more than 10% below 230 V. Motors and compressors can overheat; "
                        f"switch off the AC and fridge until it recovers.", v, R["voltage_crit_low"])
        elif self._streak("v_warn_low", v < R["voltage_warn_low"]) >= 3:
            self._raise(t, "v_warn_low", "voltage", "warning", None, "Low voltage",
                        f"Supply at {v:.0f} V, outside the +/-6% band.", v, R["voltage_warn_low"])
        if self._streak("v_crit_high", v > R["voltage_crit_high"]) >= 2:
            self._raise(t, "v_crit_high", "voltage", "critical", None, "Severe over-voltage",
                        f"Supply at {v:.0f} V, more than 10% above 230 V.", v, R["voltage_crit_high"])
        elif self._streak("v_warn_high", v > R["voltage_warn_high"]) >= 3:
            self._raise(t, "v_warn_high", "voltage", "warning", None, "High voltage",
                        f"Supply at {v:.0f} V, outside the +/-6% band.", v, R["voltage_warn_high"])

        for i, app in enumerate(APPLIANCES):
            w = float(watts[i])
            if app.metered and self._streak(f"draw_{app.id}", w > R["abnormal_draw_factor"] * app.rated_w) >= 3:
                self._raise(t, f"draw_{app.id}", "abnormal_draw", "serious", app.id,
                            f"{app.name} drawing {w / app.rated_w:.1f}x its rated power",
                            f"{w:.0f} W against a rating of {app.rated_w:.0f} W - possible fault or short. "
                            f"Switch it off and get it checked.", w, app.rated_w * R["abnormal_draw_factor"])
            on = w > max(app.standby_w * 2, app.rated_w * 0.15)
            if on and self.on_since[app.id] is None:
                self.on_since[app.id] = t
            elif not on:
                self.on_since[app.id] = None
            if app.max_continuous_min and self.on_since[app.id] is not None:
                mins = (t - self.on_since[app.id]).total_seconds() / 60
                if mins > app.max_continuous_min:
                    self._raise(t, f"long_{app.id}", "left_on", "warning", app.id,
                                f"{app.name} running for {mins:.0f} minutes",
                                f"Longer than the usual maximum of {app.max_continuous_min:.0f} minutes without a break.",
                                mins, app.max_continuous_min)
        for ac in ("ac_bedroom", "ac_living"):
            w = float(watts[[a.id for a in APPLIANCES].index(ac)])
            if self._streak(f"cool_{ac}", w > 300 and s["temp_c"] < R["ac_cool_weather_c"]) >= 5:
                self._raise(t, f"cool_{ac}", "ac_cool_weather", "warning", ac,
                            f"{BY_ID[ac].name} running in cool weather",
                            f"It is {s['temp_c']:.0f} °C outside - the AC was probably left on.", w, 300)
        other = s["apps"]["other"][0]
        if self._streak("unmetered", other > R["unmetered_load_w"]) >= 8:
            self._raise(t, "unmetered", "unmetered", "warning", "other", f"Unmetered load of about {other:.0f} W",
                        f"The main meter reads {other:.0f} W more than all smart plugs combined - something not on "
                        f"a smart plug is drawing power.", other, R["unmetered_load_w"])
        self.recent_load.append(s["load_w"])
        fc = self.forecast_kw.get(s["ts"][:13])
        if fc and len(self.recent_load) >= self.recent_load.maxlen // 2:
            mean_kw = float(np.mean(self.recent_load)) / 1000
            limit = fc[1] * 1.5 + 0.8
            if self._streak("above_fc", mean_kw > limit) >= int(60 / config.TICK_SECONDS):
                self._raise(t, "above_fc", "above_forecast", "warning", None, "Consumption far above forecast",
                            f"Running at {mean_kw:.1f} kW for the last two minutes; the forecast for this hour was "
                            f"{fc[0]:.1f} kW (upper bound {fc[1]:.1f} kW).", mean_kw, limit)
        with self.lock:
            devs = list(self.devices.values())
        for d in devs:
            age = (t - d["last_seen_dt"]).total_seconds()
            if age > 30 and not d.get("offline_alerted"):
                d["offline_alerted"] = True
                self._raise(t, f"offline_{d['device_id']}", "device_offline", "warning", None,
                            f"Hardware node {d['device_id']} went offline",
                            f"No reading for {age:.0f} seconds. Check the ESP32's Wi-Fi and power.", age, 30)
