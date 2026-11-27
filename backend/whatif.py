"""
What-if simulator.

The dashboard's What-If Lab runs entirely in the browser (frontend/assets/js/whatif.js)
on a compact "basis": a typical day for every calendar month - average kWh per appliance
per hour and average solar per hour - built from the last 12 months of readings.
`compute()` below is the identical Python reference; tests check the two agree.

For each month m and hour h:
    load_h   = sum over appliances of kWh x scenario factor
               (AC x (1 - 6% per degC), fans x BLDC ratio, standby removed, flexible energy
               moved into solar hours)
    solar_h  = typical solar x (scenario kWp / current kWp)
    import_h = max(0, load_h - solar_h),  export_h = max(0, solar_h - load_h)
then the month's bill uses the real tariff (slabs, ToD, fixed, duty, export credit).
"""
from __future__ import annotations

from datetime import timedelta

import numpy as np

from . import config, tariff
from .appliances import APPLIANCES, FLEXIBLE
from .database import rows
from .timeutil import day_start, now_ist

MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def basis(now=None) -> dict:
    now = now or now_ist()
    start = day_start(now) - timedelta(days=365)
    end = day_start(now)
    apps = rows("""SELECT CAST(substr(ts, 6, 2) AS INTEGER) m, CAST(substr(ts, 12, 2) AS INTEGER) h, appliance_id,
                          SUM(energy_wh) FROM energy_readings WHERE ts >= ? AND ts < ? GROUP BY m, h, appliance_id""",
                (start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")))
    site = rows("""SELECT CAST(substr(ts, 6, 2) AS INTEGER) m, CAST(substr(ts, 12, 2) AS INTEGER) h, SUM(solar_wh),
                          COUNT(DISTINCT substr(ts, 1, 10)) FROM site_readings WHERE ts >= ? AND ts < ?
                   GROUP BY m, h""", (start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")))
    ndays = {}
    solar = {m: [0.0] * 24 for m in range(1, 13)}
    for m, h, wh, nd in site:
        ndays[m] = max(ndays.get(m, 0), nd)
        solar[m][h] = wh / 1000
    per = {m: {a.id: [0.0] * 24 for a in APPLIANCES} for m in range(1, 13)}
    for m, h, app_id, wh in apps:
        if app_id in per[m]:
            per[m][app_id][h] = wh / 1000
    standby = rows("""SELECT CAST(substr(day, 6, 2) AS INTEGER) m, appliance_id, SUM(on_slots), COUNT(*)
                      FROM appliance_daily WHERE day >= ? AND day < ? GROUP BY m, appliance_id""",
                   (start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")))
    stand_kwh = {m: 0.0 for m in range(1, 13)}
    by_id = {a.id: a for a in APPLIANCES}
    for m, app_id, on_slots, nd in standby:
        a = by_id.get(app_id)
        if a and a.standby_w and not a.always_on:
            off_h = max(0.0, 24 * nd - on_slots * config.SLOT_MINUTES / 60)
            stand_kwh[m] += a.standby_w * off_h / 1000
    months = []
    for m in range(1, 13):
        nd = ndays.get(m, 0)
        if nd == 0:
            continue
        months.append({
            "month": m, "label": MONTH_LABELS[m - 1], "days_sampled": nd,
            "days": [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1],
            "apps": {k: [round(v / nd, 4) for v in vals] for k, vals in per[m].items()},
            "solar": [round(v / nd, 4) for v in solar[m]],
            "standby_kwh_day": round(stand_kwh[m] / nd, 4),
        })
    return {
        "months": months,
        "tariff": tariff.tariff_info(),
        "sanctioned_kw": config.SITE["sanctioned_load_kw"],
        "solar_kwp": config.SITE["solar_kwp"],
        "emission_factor": config.GRID_EMISSION_FACTOR,
        "groups": {"ac": ["ac_bedroom", "ac_living"], "fans": ["fans"],
                   "flexible": [a.id for a in FLEXIBLE]},
        "assumptions": {
            "ac_saving_per_degree": config.AC_SAVING_PER_DEGREE,
            "bldc_ratio": round(config.BLDC_FAN_WATTS / (by_id["fans"].rated_w / 4), 4),
            "solar_cost_per_kwp": config.SOLAR_COST_PER_KWP,
            "subsidy": config.SOLAR_SUBSIDY,
            "solar_window": [10, 16],
        },
    }


def subsidy(kwp: float) -> float:
    s = config.SOLAR_SUBSIDY
    v = s["per_kw_first_2"] * min(kwp, 2.0) + s["per_kw_third"] * min(max(kwp - 2.0, 0.0), 1.0)
    return min(v, s["cap"])


def compute(b: dict, p: dict) -> dict:
    """Annual totals for scenario p (see module doc). Mirrors whatif.js exactly."""
    a = b["assumptions"]
    ac_f = 1 - a["ac_saving_per_degree"] * p.get("ac_delta", 0)
    fan_f = a["bldc_ratio"] if p.get("bldc") else 1.0
    cut = p.get("standby_cut", 0.0)
    shift = p.get("shift", 0.0)
    kwp = p.get("solar_kwp", b["solar_kwp"])
    k_ratio = kwp / b["solar_kwp"] if b["solar_kwp"] > 0 else 0.0
    w0, w1 = a["solar_window"]
    tod = p.get("tod", b["tariff"]["tod_enabled"])
    months = []
    tot = {"bill": 0.0, "import_kwh": 0.0, "export_kwh": 0.0, "load_kwh": 0.0, "solar_kwh": 0.0}
    for m in b["months"]:
        load = np.zeros(24)
        flex = np.zeros(24)
        for app_id, vals in m["apps"].items():
            v = np.array(vals)
            if app_id in b["groups"]["ac"]:
                v = v * ac_f
            elif app_id in b["groups"]["fans"]:
                v = v * fan_f
            if app_id in b["groups"]["flexible"]:
                flex += v
            else:
                load += v
        load = np.maximum(load - cut * m["standby_kwh_day"] / 24.0, 0.0)
        in_win = np.array([w0 <= h < w1 for h in range(24)])
        moved = shift * flex[~in_win].sum()
        flex_new = flex.copy()
        flex_new[~in_win] *= (1 - shift)
        flex_new[in_win] += moved / in_win.sum()
        load = load + flex_new
        solar = np.array(m["solar"]) * k_ratio
        imp = np.maximum(load - solar, 0.0)
        exp = np.maximum(solar - load, 0.0)
        by_period = {"solar": 0.0, "normal": 0.0, "peak": 0.0}
        for h in range(24):
            by_period[tariff.tod_period(h + 0.0)["name"] if tod else "normal"] += imp[h] * m["days"]
        bill = tariff.bill(by_period, exp.sum() * m["days"], m["days"], m["days"], tod=tod)
        months.append({"month": m["label"], "bill": bill["total"], "import_kwh": round(imp.sum() * m["days"], 1),
                       "export_kwh": round(exp.sum() * m["days"], 1)})
        tot["bill"] += bill["total"]
        tot["import_kwh"] += imp.sum() * m["days"]
        tot["export_kwh"] += exp.sum() * m["days"]
        tot["load_kwh"] += load.sum() * m["days"]
        tot["solar_kwh"] += solar.sum() * m["days"]
    tot = {k: round(v, 1) for k, v in tot.items()}
    tot["co2_kg"] = round(tot["import_kwh"] * b["emission_factor"], 0)
    return {"annual": tot, "months": months}
