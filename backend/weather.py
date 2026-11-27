"""
Weather and rooftop-solar models for Greater Noida.

* Temperature: monthly climatological normals for Delhi NCR (approx. IMD Safdarjung
  1991-2020) interpolated by day, plus a reproducible day-to-day anomaly (AR(1) process)
  and a realistic daily cycle (minimum near 06:00, maximum near 15:00).
* Sun position: standard declination / equation-of-time / hour-angle formulas.
* PV output: Meinel clear-sky beam + diffuse on a south-facing panel tilted at the
  site latitude, scaled by a daily clearness index (fog in winter, monsoon in July-Aug).

In a deployment these would be replaced by a weather API and the inverter's own
readings; the rest of the system does not care where the numbers come from.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache

import numpy as np

from . import config
from .timeutil import hour_float

# Monthly normals, January..December
TMAX = [20.5, 24.0, 29.6, 35.9, 39.5, 38.9, 35.0, 33.6, 33.6, 32.6, 28.0, 22.6]
TMIN = [7.6, 10.6, 15.4, 21.0, 25.5, 27.4, 27.1, 26.5, 25.0, 19.7, 13.5, 8.9]
CLEARNESS = [0.60, 0.68, 0.73, 0.75, 0.72, 0.62, 0.50, 0.52, 0.62, 0.72, 0.70, 0.62]

LAT = config.SITE["latitude"]
LON = config.SITE["longitude"]
IST_MERIDIAN = 82.5
PANEL_TILT = round(LAT)            # tilt = latitude is the usual Indian rooftop practice

_EPOCH = date(2015, 1, 1)
_TABLE_DAYS = 365 * 30


@dataclass(frozen=True)
class DayWeather:
    day: date
    tmax: float
    tmin: float
    clearness: float
    sunrise: float   # clock hour, IST
    sunset: float    # clock hour, IST


@lru_cache(maxsize=1)
def _anomaly_tables() -> tuple[np.ndarray, np.ndarray]:
    """Reproducible day-to-day anomalies (temperature degC, clearness index)."""
    rng = np.random.default_rng(config.RANDOM_SEED + 101)
    temp = np.zeros(_TABLE_DAYS)
    clear = np.zeros(_TABLE_DAYS)
    for i in range(1, _TABLE_DAYS):
        temp[i] = 0.72 * temp[i - 1] + rng.normal(0.0, 1.25)
        clear[i] = 0.55 * clear[i - 1] + rng.normal(0.0, 0.09)
    return temp, clear


def _month_shift(year: int, month: int, delta: int) -> tuple[int, int]:
    m = month - 1 + delta
    return year + m // 12, m % 12 + 1


def _interp_month(values: list[float], d: date) -> float:
    """Linear interpolation between mid-month (15th) anchor values."""
    if d.day >= 15:
        y0, m0 = d.year, d.month
        y1, m1 = _month_shift(d.year, d.month, 1)
    else:
        y0, m0 = _month_shift(d.year, d.month, -1)
        y1, m1 = d.year, d.month
    t0, t1 = date(y0, m0, 15), date(y1, m1, 15)
    w = (d - t0).days / (t1 - t0).days
    return values[m0 - 1] * (1 - w) + values[m1 - 1] * w


def _declination(doy: int) -> float:
    return math.radians(23.45) * math.sin(math.radians(360.0 / 365.0 * (284 + doy)))


def _eot_minutes(doy: int) -> float:
    b = math.radians(360.0 * (doy - 81) / 364.0)
    return 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)


def _clock_to_solar_offset_h(doy: int) -> float:
    """Hours to add to IST clock time to get local apparent solar time."""
    return (4.0 * (LON - IST_MERIDIAN) + _eot_minutes(doy)) / 60.0


def sun_times(d: date) -> tuple[float, float]:
    doy = d.timetuple().tm_yday
    dec = _declination(doy)
    lat = math.radians(LAT)
    x = max(-1.0, min(1.0, -math.tan(lat) * math.tan(dec)))
    omega_s = math.degrees(math.acos(x))
    off = _clock_to_solar_offset_h(doy)
    return 12.0 - omega_s / 15.0 - off, 12.0 + omega_s / 15.0 - off


@lru_cache(maxsize=8192)
def day_weather(d: date) -> DayWeather:
    temp_anom, clear_anom = _anomaly_tables()
    idx = (d - _EPOCH).days % _TABLE_DAYS
    a = float(temp_anom[idx])
    tmax = _interp_month(TMAX, d) + a
    tmin = _interp_month(TMIN, d) + 0.7 * a
    clearness = float(np.clip(_interp_month(CLEARNESS, d) + clear_anom[idx], 0.12, 0.82))
    sunrise, sunset = sun_times(d)
    return DayWeather(d, round(tmax, 2), round(tmin, 2), round(clearness, 3), sunrise, sunset)


def _diurnal(h: np.ndarray, today: DayWeather, prev: DayWeather, nxt: DayWeather) -> np.ndarray:
    """Temperature at clock hours h (array) for one day, continuous across midnight."""
    out = np.empty_like(h, dtype=float)
    rise = (h >= 6) & (h <= 15)
    out[rise] = today.tmin + (today.tmax - today.tmin) * (0.5 - 0.5 * np.cos(np.pi * (h[rise] - 6) / 9))
    eve = h > 15
    f = 0.5 + 0.5 * np.cos(np.pi * (h[eve] - 15) / 15)
    out[eve] = nxt.tmin + (today.tmax - nxt.tmin) * f
    early = h < 6
    f = 0.5 + 0.5 * np.cos(np.pi * (h[early] + 9) / 15)
    out[early] = today.tmin + (prev.tmax - today.tmin) * f
    return out


def slot_mid_hours() -> np.ndarray:
    step = config.SLOT_MINUTES / 60.0
    return np.arange(config.SLOTS_PER_DAY) * step + step / 2


def day_temperatures(d: date) -> np.ndarray:
    """Outdoor temperature at the middle of each 15-minute slot of day d."""
    return _diurnal(slot_mid_hours(), day_weather(d), day_weather(d - timedelta(days=1)),
                    day_weather(d + timedelta(days=1)))


def temp_at(dt: datetime) -> float:
    d = dt.date()
    h = np.array([hour_float(dt)])
    return float(_diurnal(h, day_weather(d), day_weather(d - timedelta(days=1)),
                          day_weather(d + timedelta(days=1)))[0])


def forecast_temp(dt: datetime) -> float:
    """What a weather forecast would say: the true value plus a small, reproducible error."""
    rng = np.random.default_rng([config.RANDOM_SEED, dt.toordinal(), dt.hour, 7])
    return temp_at(dt) + float(rng.normal(0.0, 1.2))


def _poa_clear(hours: np.ndarray, d: date) -> np.ndarray:
    """Clear-sky plane-of-array irradiance (W/m2) on a south-facing tilted panel."""
    doy = d.timetuple().tm_yday
    dec = _declination(doy)
    lat = math.radians(LAT)
    beta = math.radians(PANEL_TILT)
    solar_t = hours + _clock_to_solar_offset_h(doy)
    omega = np.radians(15.0 * (solar_t - 12.0))
    sin_el = math.sin(lat) * math.sin(dec) + math.cos(lat) * math.cos(dec) * np.cos(omega)
    up = sin_el > 0.02
    poa = np.zeros_like(hours, dtype=float)
    am = 1.0 / sin_el[up]
    dni = 1353.0 * np.power(0.7, np.power(am, 0.678))
    dhi = 0.12 * dni * sin_el[up] + 20.0 * sin_el[up]
    cos_inc = (math.sin(dec) * math.sin(lat - beta)
               + math.cos(dec) * math.cos(lat - beta) * np.cos(omega[up]))
    poa[up] = dni * np.clip(cos_inc, 0, None) + dhi * (1 + math.cos(beta)) / 2
    return poa


def _cloud_scale(clearness: float) -> float:
    # clearness index 0.75 ~ a clear day; heavy cloud cuts output much more than linearly
    return float(np.clip((clearness / 0.75) ** 1.6, 0.05, 1.05))


def day_solar_kw(d: date, kwp: float | None = None, rng: np.random.Generator | None = None,
                 clearness: float | None = None) -> np.ndarray:
    """Average PV output (kW AC) in each 15-min slot of day d."""
    kwp = config.SITE["solar_kwp"] if kwp is None else kwp
    if kwp <= 0:
        return np.zeros(config.SLOTS_PER_DAY)
    w = day_weather(d)
    clr = w.clearness if clearness is None else clearness
    poa = _poa_clear(slot_mid_hours(), d) * _cloud_scale(clr)
    if rng is not None:
        # passing clouds: smoother on clear days, choppier on cloudy days
        sd = 0.04 + 0.30 * (1 - clr / 0.82)
        noise = np.zeros(config.SLOTS_PER_DAY)
        for i in range(1, config.SLOTS_PER_DAY):
            noise[i] = 0.6 * noise[i - 1] + rng.normal(0.0, sd)
        poa = poa * np.clip(1 + noise, 0.15, 1.12)
    return kwp * poa / 1000.0 * config.SITE["solar_performance_ratio"]


def solar_kw_at(dt: datetime, kwp: float | None = None, cloud: float = 1.0) -> float:
    kwp = config.SITE["solar_kwp"] if kwp is None else kwp
    if kwp <= 0:
        return 0.0
    w = day_weather(dt.date())
    poa = float(_poa_clear(np.array([hour_float(dt)]), dt.date())[0]) * _cloud_scale(w.clearness)
    return max(0.0, kwp * poa * cloud / 1000.0 * config.SITE["solar_performance_ratio"])


def expected_clearness(d: date) -> float:
    """Clearness expected for a future day (climatology), used by the solar forecast."""
    return float(np.clip(_interp_month(CLEARNESS, d), 0.12, 0.82))
