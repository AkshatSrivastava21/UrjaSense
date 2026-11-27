"""
Smart-plug / smart-meter simulator.

Generates 15-minute energy readings for every appliance (the history the analytics and
machine-learning modules learn from) and plants a small set of realistic faults in that
history - an AC left on all day, a failing refrigerator, a stuck geyser thermostat, a
pump running dry, a forgotten heater, a hidden standby load and two voltage sags. These
"injected events" are stored as ground truth so the anomaly detectors can be scored.

Everything is reproducible: a given day always produces the same readings because each
appliance/day pair draws from its own seeded random generator.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

from . import config
from .appliances import APPLIANCES, BY_ID, INDEX, Appliance, mean_power_w, season_factor
from .weather import day_solar_kw, day_temperatures, day_weather

SLOT_H = config.SLOT_MINUTES / 60.0
N_SLOTS = config.SLOTS_PER_DAY
SLOT_STARTS = np.arange(N_SLOTS) * SLOT_H
SLOT_ENDS = SLOT_STARTS + SLOT_H


# ---------------------------------------------------------------------------- sessions
def sessions_for_day(app: Appliance, d: date) -> list[tuple[float, float, float]]:
    """Usage intervals (start_h, end_h, scale) for day d, in clock hours of that day.

    end_h may exceed 24 (the session runs past midnight). Always the same for a given
    (appliance, day): the generator draws a fixed number of random numbers per session.
    """
    if app.always_on:
        return [(0.0, 24.0, 1.0)]
    rng = np.random.default_rng([config.RANDOM_SEED, d.toordinal(), INDEX[app.id]])
    w = day_weather(d)
    weekend = d.weekday() >= 5
    out = []
    for s in app.sessions:
        u, z_start, z_dur = rng.random(), rng.normal(), rng.normal()
        p = (s.p_weekend if weekend else s.p_weekday) * season_factor(s.season, w)
        if u >= p:
            continue
        base = w.sunset + s.start if s.anchor == "sunset" else s.start
        start = max(0.0, base + s.start_sd * z_start)
        if s.end_at is not None:
            end = s.end_at + s.duration_sd * z_dur
            if end - start < s.min_duration:
                continue
        else:
            end = start + max(s.min_duration, s.duration + s.duration_sd * z_dur)
        out.append((start, min(end, 47.0), s.scale))
    return out


def _coverage(intervals: list[tuple[float, float, float]], shift: float = 0.0):
    """Fraction of each slot covered by the intervals, and the coverage-weighted scale."""
    cov = np.zeros(N_SLOTS)
    weighted = np.zeros(N_SLOTS)
    for start, end, scale in intervals:
        s, e = start + shift, end + shift
        if e <= 0 or s >= 24:
            continue
        ov = np.clip(np.minimum(e, SLOT_ENDS) - np.maximum(s, SLOT_STARTS), 0, SLOT_H) / SLOT_H
        cov += ov
        weighted += ov * scale
    scale_eff = np.divide(weighted, cov, out=np.ones(N_SLOTS), where=cov > 0)
    return np.clip(cov, 0, 1), scale_eff


def day_intervals(app: Appliance, d: date) -> list[tuple[float, float, float]]:
    """Intervals active during day d, including sessions that started the previous evening."""
    own = sessions_for_day(app, d)
    if app.always_on:
        return own
    prev = [(s - 24.0, e - 24.0, k) for (s, e, k) in sessions_for_day(app, d - timedelta(days=1)) if e > 24.0]
    return prev + own


# ---------------------------------------------------------------------------- injected faults
@dataclass
class InjectedEvent:
    kind: str
    appliance_id: str | None
    start: datetime
    end: datetime
    description: str

    def overlap_fraction(self, d: date) -> np.ndarray:
        """Per-slot share of day d covered by this event."""
        day0 = datetime(d.year, d.month, d.day)
        s = (self.start - day0).total_seconds() / 3600.0
        e = (self.end - day0).total_seconds() / 3600.0
        return np.clip(np.minimum(e, SLOT_ENDS) - np.maximum(s, SLOT_STARTS), 0, SLOT_H) / SLOT_H

    def as_row(self) -> tuple:
        from .timeutil import fmt
        return (self.kind, self.appliance_id, fmt(self.start), fmt(self.end), self.description)


def plan_injected_events(first_day: date, last_day: date) -> list[InjectedEvent]:
    """Choose reproducible, season-appropriate days for the planted faults."""
    n = (last_day - first_day).days + 1
    if n < 45:
        return []
    rng = np.random.default_rng([config.RANDOM_SEED, first_day.toordinal(), 4242])
    days = [first_day + timedelta(days=i) for i in range(30, n - 3)]
    taken: list[date] = []

    def free(d: date) -> bool:
        return all(abs((d - t).days) > 6 for t in taken)

    def pick(pool: list[date]) -> date | None:
        pool = [d for d in pool if free(d)]
        if not pool:
            return None
        d = pool[int(rng.integers(len(pool)))]
        taken.append(d)
        return d

    def at(d: date, h: float) -> datetime:
        return datetime(d.year, d.month, d.day) + timedelta(hours=h)

    hot = [d for d in days if day_weather(d).tmax >= 35.0]
    cold = [d for d in days if day_weather(d).tmin <= 12.0]
    very_cold = [d for d in days if day_weather(d).tmin <= 9.0]
    events: list[InjectedEvent] = []

    for app_id, label in (("ac_bedroom", "Bedroom AC"), ("ac_living", "Living room AC")):
        d = pick(hot)
        if d:
            events.append(InjectedEvent("ac_left_on", app_id, at(d, 9.0), at(d, 21.5),
                                        f"{label} left running all day while the family was out"))
    d = pick(days)
    if d:
        events.append(InjectedEvent("fridge_fault", "fridge", at(d, 14.0), at(d, 14.0 + 60),
                                    "Refrigerator compressor running almost non-stop (door seal failure)"))
    d = pick(cold or days)
    if d:
        events.append(InjectedEvent("geyser_stuck", "geyser", at(d, 6.5), at(d, 10.75),
                                    "Geyser thermostat stuck - heated for over 4 hours"))
    d = pick(very_cold)
    if d:
        events.append(InjectedEvent("heater_overnight", "room_heater", at(d, 22.0), at(d, 32.5),
                                    "Room heater left on through the night"))
    d = pick(days)
    if d:
        events.append(InjectedEvent("pump_dry_run", "water_pump", at(d, 6.3), at(d, 9.7),
                                    "Water pump ran dry for over 3 hours (float switch failure)"))
    d = pick(days)
    if d:
        events.append(InjectedEvent("vampire_load", "other", at(d, 10.0), at(d, 10.0 + 96),
                                    "Hidden 150 W load for four days (an old device left plugged in)"))
    for _ in range(2):
        d = pick(days)
        if d:
            events.append(InjectedEvent("voltage_sag", None, at(d, 19.0), at(d, 20.25),
                                        "Supply voltage sagged below 207 V during the evening peak"))
    events.sort(key=lambda e: e.start)
    return events


# ---------------------------------------------------------------------------- one day
@dataclass
class DayData:
    day: date
    app_wh: np.ndarray      # (n_appliances, 96) energy per slot
    solar_wh: np.ndarray
    temp_c: np.ndarray
    voltage: np.ndarray
    pf: np.ndarray

    @property
    def load_wh(self) -> np.ndarray:
        return self.app_wh.sum(axis=0)


def generate_day(d: date, events: list[InjectedEvent] | None = None) -> DayData:
    temps = day_temperatures(d)
    n_app = len(APPLIANCES)
    app_wh = np.zeros((n_app, N_SLOTS))
    events = [e for e in (events or []) if e.start.date() <= d <= e.end.date()]

    for i, app in enumerate(APPLIANCES):
        intervals = day_intervals(app, d)
        extra = 0.0 * temps
        for ev in events:
            if ev.appliance_id != app.id:
                continue
            frac = ev.overlap_fraction(d)
            if ev.kind in ("ac_left_on", "geyser_stuck", "heater_overnight", "pump_dry_run"):
                day0 = datetime(d.year, d.month, d.day)
                s = (ev.start - day0).total_seconds() / 3600.0
                e = (ev.end - day0).total_seconds() / 3600.0
                intervals = intervals + [(max(0.0, s), min(24.0, e), 1.0)]
            elif ev.kind == "fridge_fault":
                # compressor duty rises to ~0.88 instead of ~0.3
                extra = extra + frac * (0.88 * app.rated_w - mean_power_w(app, temps)) * SLOT_H
            elif ev.kind == "vampire_load":
                extra = extra + frac * 150.0 * SLOT_H
        cov, scale = _coverage(intervals)
        if app.kind == "geyser":
            power = app.rated_w * np.where(cov > 0, 0.88, 0.0)
        else:
            power = mean_power_w(app, temps, 1.0) * (scale if app.kind != "compressor" else 1.0)
        rng = np.random.default_rng([config.RANDOM_SEED, d.toordinal(), i, 1])
        noise = 1.0 + rng.normal(0.0, 0.03, N_SLOTS)
        energy = cov * power * SLOT_H * noise + (1.0 - cov) * app.standby_w * SLOT_H
        app_wh[i] = np.maximum(energy + extra, 0.0)

    solar_rng = np.random.default_rng([config.RANDOM_SEED, d.toordinal(), 999])
    solar_wh = day_solar_kw(d, rng=solar_rng) * 1000.0 * SLOT_H

    load_kw = app_wh.sum(axis=0) / 1000.0 / SLOT_H
    hours = SLOT_STARTS
    doy = d.timetuple().tm_yday
    dip = np.where((hours >= 18.5) & (hours < 22.5), 2.5, np.where((hours >= 7) & (hours < 10), 1.0, 0.0))
    v_rng = np.random.default_rng([config.RANDOM_SEED, d.toordinal(), 998])
    voltage = (231.5 + 1.2 * np.sin(2 * np.pi * (doy - 80) / 365) - 0.45 * load_kw - dip
               + v_rng.normal(0.0, 0.9, N_SLOTS))
    for ev in events:
        if ev.kind == "voltage_sag":
            frac = ev.overlap_fraction(d)
            sag = 201.0 + v_rng.normal(0.0, 2.0, N_SLOTS)
            voltage = np.where(frac > 0, sag, voltage)

    watts = app_wh / SLOT_H
    pfs = np.array([a.pf for a in APPLIANCES])[:, None]
    apparent = (watts / pfs).sum(axis=0)
    pf = np.divide(watts.sum(axis=0), apparent, out=np.ones(N_SLOTS), where=apparent > 0)
    return DayData(d, app_wh, solar_wh, temps, voltage, pf)


def site_rows(dd: DayData, slot_from: int = 0, slot_to: int = N_SLOTS):
    """Rows for the site_readings and energy_readings tables for a slice of one day."""
    from .timeutil import fmt
    day0 = datetime(dd.day.year, dd.day.month, dd.day.day)
    load = dd.load_wh
    site, per_app = [], []
    for k in range(slot_from, slot_to):
        ts = fmt(day0 + timedelta(minutes=k * config.SLOT_MINUTES))
        imp = max(load[k] - dd.solar_wh[k], 0.0)
        exp = max(dd.solar_wh[k] - load[k], 0.0)
        site.append((ts, round(float(load[k]), 2), round(float(dd.solar_wh[k]), 2), round(float(imp), 2),
                     round(float(exp), 2), round(float(dd.temp_c[k]), 2), round(float(dd.voltage[k]), 2),
                     round(float(dd.pf[k]), 3)))
        for i, app in enumerate(APPLIANCES):
            per_app.append((ts, app.id, round(float(dd.app_wh[i, k]), 2)))
    return site, per_app


def appliance_by_id(app_id: str) -> Appliance:
    return BY_ID[app_id]
