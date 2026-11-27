"""
Appliance catalogue and power models for a typical 3-BHK home in Greater Noida
(family of four, two ACs, geyser, rooftop solar, an electric scooter).

Each appliance has
* a smart-plug identity (name, room, rating, standby draw, power factor),
* usage *sessions* - habits such as "TV around 19:30 for ~3 hours on most evenings",
  with weekday/weekend probabilities and an optional season (AC only when it is hot),
* a power *kind* that says how it draws power while on (an inverter AC modulates with
  outdoor temperature, a fridge compressor cycles, a geyser thermostat cycles...).

The same definitions drive both the year of generated history and the live stream,
so the two are statistically consistent.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .weather import DayWeather


@dataclass(frozen=True)
class Session:
    start: float               # mean start, clock hours (or offset from sunset when anchor='sunset')
    start_sd: float
    duration: float            # mean duration, hours
    duration_sd: float
    p_weekday: float
    p_weekend: float
    season: str | None = None  # 'hot' | 'warm' | 'cold' | 'very_cold'
    anchor: str | None = None  # 'sunset'
    end_at: float | None = None  # if set, session ends at this clock hour (+/- duration_sd)
    scale: float = 1.0         # share of rated power used (e.g. not every light is on)
    min_duration: float = 0.15


@dataclass(frozen=True)
class Appliance:
    id: str
    name: str
    category: str
    room: str
    icon: str
    rated_w: float
    standby_w: float
    pf: float
    kind: str
    sessions: tuple[Session, ...] = ()
    always_on: bool = False
    metered: bool = True               # False = not on a smart plug (main meter residual)
    flexible: bool = False             # can be rescheduled by the optimizer
    window_weekday: tuple[float, float] | None = None   # (start, end); end < start wraps midnight
    window_weekend: tuple[float, float] | None = None
    max_continuous_min: float | None = None              # live "left on" rule
    note: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)


APPLIANCES: list[Appliance] = [
    Appliance(
        "ac_bedroom", "Bedroom AC", "cooling", "Master bedroom", "air-vent",
        rated_w=1500, standby_w=4, pf=0.95, kind="inverter_ac",
        sessions=(
            Session(22.5, 0.6, 7.0, 1.0, 0.95, 0.95, season="hot"),
            Session(14.0, 1.0, 2.5, 1.0, 0.35, 0.75, season="hot"),
        ),
        note="1.5 ton 3-star inverter split AC",
    ),
    Appliance(
        "ac_living", "Living room AC", "cooling", "Living room", "air-vent",
        rated_w=1150, standby_w=4, pf=0.95, kind="inverter_ac",
        sessions=(
            Session(18.5, 0.8, 4.0, 1.2, 0.75, 0.85, season="hot"),
            Session(13.0, 1.0, 3.0, 1.0, 0.15, 0.60, season="hot"),
        ),
        note="1 ton inverter split AC",
    ),
    Appliance(
        "fans", "Ceiling fans (4)", "cooling", "Whole home", "fan",
        rated_w=290, standby_w=0, pf=0.90, kind="fan",
        sessions=(
            Session(22.0, 0.5, 8.5, 0.7, 0.95, 0.95, season="warm", scale=0.6),
            Session(17.0, 1.0, 5.0, 1.0, 0.85, 0.90, season="warm", scale=0.8),
            Session(11.0, 1.5, 5.0, 1.5, 0.55, 0.85, season="warm", scale=0.7),
        ),
        note="Four conventional 72 W fans",
    ),
    Appliance(
        "fridge", "Refrigerator", "kitchen", "Kitchen", "refrigerator",
        rated_w=125, standby_w=3, pf=0.80, kind="compressor", always_on=True,
        max_continuous_min=60, note="260 L frost-free, compressor cycles all day",
    ),
    Appliance(
        "geyser", "Geyser", "heating", "Bathroom", "shower-head",
        rated_w=2000, standby_w=0, pf=1.0, kind="geyser",
        sessions=(
            Session(6.6, 0.4, 0.75, 0.2, 0.95, 0.90, season="cold"),
            Session(8.2, 0.5, 0.5, 0.15, 0.65, 0.75, season="cold"),
            Session(20.5, 0.8, 0.4, 0.15, 0.25, 0.35, season="cold"),
        ),
        max_continuous_min=75, note="15 L storage water heater",
    ),
    Appliance(
        "room_heater", "Room heater", "heating", "Bedroom 2", "heater",
        rated_w=1500, standby_w=1, pf=1.0, kind="heater",
        sessions=(
            Session(21.0, 0.7, 3.0, 1.0, 0.75, 0.80, season="very_cold"),
            Session(6.0, 0.5, 1.5, 0.5, 0.40, 0.50, season="very_cold"),
        ),
        max_continuous_min=300, note="Oil-filled radiator, thermostat controlled",
    ),
    Appliance(
        "lighting", "LED lighting", "lighting", "Whole home", "lightbulb",
        rated_w=190, standby_w=0, pf=0.92, kind="constant",
        sessions=(
            Session(-0.25, 0.2, 0.0, 0.4, 0.98, 0.98, anchor="sunset", end_at=23.1, scale=0.65),
            Session(6.0, 0.3, 1.2, 0.3, 0.75, 0.60, scale=0.35),
            Session(23.1, 0.3, 0.8, 0.3, 0.50, 0.60, scale=0.15),
        ),
        note="All LED fittings in the home",
    ),
    Appliance(
        "tv", "TV & set-top box", "electronics", "Living room", "tv",
        rated_w=140, standby_w=9, pf=0.92, kind="constant",
        sessions=(
            Session(19.6, 0.7, 2.8, 0.9, 0.92, 0.95),
            Session(13.0, 1.2, 2.2, 0.8, 0.20, 0.70),
            Session(7.4, 0.3, 0.7, 0.2, 0.35, 0.20),
        ),
    ),
    Appliance(
        "workstation", "Laptop & desktop", "electronics", "Study", "monitor",
        rated_w=130, standby_w=2, pf=0.90, kind="constant",
        sessions=(
            Session(10.0, 1.0, 4.0, 1.5, 0.60, 0.35),
            Session(21.0, 0.8, 2.0, 0.8, 0.60, 0.50),
        ),
    ),
    Appliance(
        "router", "Wi-Fi router & ONT", "electronics", "Living room", "router",
        rated_w=16, standby_w=16, pf=0.90, kind="constant", always_on=True,
    ),
    Appliance(
        "kitchen", "Induction & microwave", "kitchen", "Kitchen", "cooking-pot",
        rated_w=1800, standby_w=3, pf=0.98, kind="pulsed",
        sessions=(
            Session(7.4, 0.35, 0.45, 0.15, 0.60, 0.50, scale=0.8),
            Session(12.9, 0.45, 0.55, 0.20, 0.45, 0.60, scale=0.9),
            Session(20.1, 0.45, 0.70, 0.20, 0.75, 0.80),
        ),
    ),
    Appliance(
        "washing_machine", "Washing machine", "laundry", "Utility", "washing-machine",
        rated_w=650, standby_w=2, pf=0.85, kind="washer", flexible=True,
        sessions=(
            Session(19.2, 0.8, 1.5, 0.2, 0.30, 0.00),
            Session(10.5, 1.2, 1.5, 0.2, 0.00, 0.70),
        ),
        window_weekday=(7.0, 22.0), window_weekend=(7.0, 22.0),
        max_continuous_min=150, note="7 kg front loader",
    ),
    Appliance(
        "water_pump", "Water pump (1 HP)", "laundry", "Terrace", "droplets",
        rated_w=746, standby_w=0, pf=0.82, kind="constant", flexible=True,
        sessions=(
            Session(6.5, 0.35, 0.5, 0.1, 0.90, 0.90),
            Session(18.5, 0.5, 0.4, 0.1, 0.45, 0.45),
        ),
        window_weekday=(5.0, 20.0), window_weekend=(5.0, 20.0),
        max_continuous_min=60, note="Fills the overhead tank",
    ),
    Appliance(
        "iron", "Clothes iron", "laundry", "Bedroom 2", "shirt",
        rated_w=1000, standby_w=0, pf=1.0, kind="iron", flexible=True,
        sessions=(
            Session(8.2, 0.3, 0.33, 0.1, 0.50, 0.00),
            Session(11.0, 1.0, 0.5, 0.15, 0.00, 0.55),
        ),
        window_weekday=(7.0, 21.0), window_weekend=(7.0, 21.0),
        max_continuous_min=45,
    ),
    Appliance(
        "ev_charger", "EV charger (scooter)", "ev", "Parking", "plug-zap",
        rated_w=750, standby_w=1, pf=0.98, kind="constant", flexible=True,
        sessions=(
            Session(19.5, 0.9, 3.5, 0.6, 0.55, 0.00),
            Session(18.5, 1.5, 3.5, 0.6, 0.00, 0.45),
        ),
        window_weekday=(18.0, 7.0), window_weekend=(8.0, 8.0),
        note="Portable 750 W charger; scooter is home evenings and weekends",
    ),
    Appliance(
        "other", "Other (unmetered)", "electronics", "Whole home", "plug",
        rated_w=30, standby_w=30, pf=0.85, kind="constant", always_on=True, metered=False,
        note="Main-meter reading minus all smart plugs: chargers, clocks, small gadgets",
    ),
]

BY_ID: dict[str, Appliance] = {a.id: a for a in APPLIANCES}
INDEX: dict[str, int] = {a.id: i for i, a in enumerate(APPLIANCES)}
FLEXIBLE = [a for a in APPLIANCES if a.flexible]


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def season_factor(season: str | None, w: DayWeather) -> float:
    if season is None:
        return 1.0
    if season == "hot":
        return _sigmoid((w.tmax - 32.5) / 1.6)
    if season == "warm":
        return _sigmoid((w.tmax - 27.0) / 2.0)
    if season == "cold":
        return _sigmoid((17.0 - w.tmin) / 2.0)
    if season == "very_cold":
        return _sigmoid((9.0 - w.tmin) / 1.5)
    raise ValueError(f"unknown season {season}")


def duty(kind: str, temp_c):
    """Average share of rated power drawn while an appliance is in use."""
    t = np.asarray(temp_c, dtype=float)
    if kind == "inverter_ac":
        return np.clip(0.30 + 0.055 * (t - 24.0), 0.22, 1.0)
    if kind == "compressor":
        return np.clip(0.30 + 0.008 * (t - 25.0), 0.22, 0.50)
    if kind == "heater":
        return np.clip(0.75 - 0.03 * (t - 5.0), 0.30, 0.90)
    if kind == "fan":
        return np.clip(0.35 + 0.06 * (t - 26.0), 0.35, 1.0)
    constant = {"geyser": 0.88, "pulsed": 0.65, "iron": 0.55, "washer": 0.48, "constant": 1.0}
    return np.full_like(t, constant[kind])


def mean_power_w(app: Appliance, temp_c, scale: float = 1.0):
    """Average watts while the appliance is in a usage session."""
    d = duty(app.kind, temp_c)
    if app.kind == "compressor":
        # compressor on for share d, controller/light ~3 W otherwise
        return app.rated_w * d + 3.0 * (1 - d)
    return app.rated_w * d * scale
