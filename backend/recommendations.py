"""
Personalised saving recommendations, each computed from this home's own data over the
last 12 months (so seasonal appliances are judged on a full year).
"""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np

from . import config, tariff
from .appliances import APPLIANCES, BY_ID
from .database import rows
from .timeutil import day_start, fmt, now_ist

EF = config.GRID_EMISSION_FACTOR


def _annual(now: datetime) -> dict[str, dict]:
    start = day_start(now) - timedelta(days=365)
    data = rows("""SELECT appliance_id, SUM(energy_wh), SUM(on_slots), COUNT(*) FROM appliance_daily
                   WHERE day >= ? AND day < ? GROUP BY appliance_id""",
                (start.strftime("%Y-%m-%d"), day_start(now).strftime("%Y-%m-%d")))
    out = {}
    for app_id, wh, on_slots, ndays in data:
        scale = 365.0 / max(ndays, 1)
        out[app_id] = {"kwh": wh / 1000 * scale, "on_hours": on_slots * config.SLOT_MINUTES / 60 * scale,
                       "days": ndays}
    return out


def _geyser_avg_session_min(now: datetime) -> float | None:
    start = day_start(now) - timedelta(days=120)
    data = rows("""SELECT ts, energy_wh FROM energy_readings WHERE appliance_id = 'geyser' AND ts >= ?
                   ORDER BY ts""", (fmt(start),))
    runs, n = [], 0
    for _, wh in data:
        if wh > 100:
            n += 1
        elif n:
            runs.append(n)
            n = 0
    if not runs:
        return None
    return float(np.mean(runs)) * config.SLOT_MINUTES


def recommendations(now: datetime | None = None, optimization: dict | None = None,
                    anomalies: dict | None = None) -> list[dict]:
    now = now or now_ist()
    year = _annual(now)
    rate = tariff.marginal_rate(250) * tariff.surcharge_multiplier()   # value of one avoided grid kWh
    recs = []

    def add(rid, title, detail, kwh, inr, effort, category, source=None, extra=None):
        if inr < 1:
            return
        recs.append({"id": rid, "title": title, "detail": detail, "kwh_year": round(kwh, 0),
                     "inr_year": round(inr, 0), "co2_kg_year": round(kwh * EF, 0), "effort": effort,
                     "category": category, "source": source, **(extra or {})})

    if optimization:
        s = optimization["savings"]
        moved = [t for t in optimization["tasks"] if t["moved"]]
        shifted_kwh = sum(t["energy_kwh"] * t["runs_per_month"] for t in moved) * 12
        nouns = {"washing_machine": "washing machine", "water_pump": "water pump", "iron": "ironing",
                 "ev_charger": "EV charging"}
        parts = [nouns.get(t["id"], t["name"].lower()) for t in moved] or ["flexible appliances"]
        names = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
        add("shift", "Run flexible appliances in cheaper hours",
            f"Moving the {names} to the optimizer's times uses more of your own solar and avoids the "
            f"evening peak rate. Check the plan on the Optimizer page each evening.",
            s["co2_kg_month"] * 12 / EF if EF else shifted_kwh, s["yearly"], "No cost", "Scheduling",
            extra={"shifted_kwh_year": round(shifted_kwh, 0)})

    ac_kwh = sum(year.get(a, {}).get("kwh", 0) for a in ("ac_bedroom", "ac_living"))
    if ac_kwh > 0:
        save = ac_kwh * config.AC_SAVING_PER_DEGREE * 2
        add("ac_setpoint", "Set the ACs 2 °C warmer (24 °C)",
            f"Your two ACs used {ac_kwh:.0f} kWh in the last year. BEE estimates each degree warmer saves "
            f"about 6% - 24 °C is the BEE default setting.",
            save, save * rate, "No cost", "Cooling", "Bureau of Energy Efficiency (BEE)")

    standby_kwh = 0.0
    for a in APPLIANCES:
        if a.always_on or not a.standby_w or a.id not in year:
            continue
        off_hours = max(0.0, 8760 - year[a.id]["on_hours"])
        standby_kwh += a.standby_w * off_hours / 1000
    if standby_kwh > 0:
        save = standby_kwh * config.STANDBY_CUT_FRACTION
        add("standby", "Cut standby power with auto-off smart plugs",
            f"Appliances on standby (TV, set-top box, chargers, ACs) drew about {standby_kwh:.0f} kWh in a year. "
            f"Auto-off schedules remove most of it.", save, save * rate, "Low cost", "Standby")

    fans = year.get("fans", {}).get("kwh", 0)
    if fans > 0:
        frac = 1 - config.BLDC_FAN_WATTS / (BY_ID["fans"].rated_w / 4)
        save = fans * frac
        add("bldc", "Replace ceiling fans with BLDC fans",
            f"The four fans used {fans:.0f} kWh in a year at ~72 W each. BLDC fans give the same air flow at "
            f"about {config.BLDC_FAN_WATTS:.0f} W, so the same hours cost {frac * 100:.0f}% less.",
            save, save * rate, "One-time purchase", "Cooling")

    geyser = year.get("geyser", {}).get("kwh", 0)
    avg_min = _geyser_avg_session_min(now)
    if geyser > 0 and avg_min and avg_min > 30:
        frac = 1 - 30.0 / avg_min
        save = geyser * frac
        add("geyser", "Put the geyser on a 30-minute timer",
            f"Each geyser session runs about {avg_min:.0f} minutes. A 15 L tank heats in roughly 15-20 minutes, "
            f"so a 30-minute timer covers a bath and cuts {frac * 100:.0f}% of heating.",
            save, save * rate, "Low cost", "Water heating")

    if anomalies and anomalies.get("incidents"):
        cutoff = fmt(day_start(now) - timedelta(days=365))
        inc = [i for i in anomalies["incidents"] if i["start"] >= cutoff and i["excess_kwh"] > 0]
        kwh = sum(i["excess_kwh"] for i in inc)
        if kwh > 0:
            add("faults", f"Fix the {len(inc)} energy-wasting faults in your history",
                f"Appliances left on, a failing fridge seal and a pump running dry wasted {kwh:.0f} kWh. Enable "
                f"live alerts so the next one is caught within minutes.", kwh, kwh * rate, "Maintenance",
                "Faults")
    recs.sort(key=lambda r: -r["inr_year"])
    return recs
