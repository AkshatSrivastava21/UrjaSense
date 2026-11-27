"""
Analytics over the stored readings: KPIs, time series, appliance breakdowns,
heatmaps, load profiles, bills and carbon.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np

from . import config, tariff
from .appliances import APPLIANCES, BY_ID
from .database import rows
from .timeutil import (day_start, days_in_month, floor_hour, floor_slot, fmt, month_start,
                       next_month_start, now_ist, parse)

EF = config.GRID_EMISSION_FACTOR
CATEGORY_LABEL = dict(config.CATEGORIES)


# ---------------------------------------------------------------------------- helpers
def _slots(start: datetime, end: datetime) -> dict[str, np.ndarray]:
    data = rows("""SELECT ts, load_wh, solar_wh, import_wh, export_wh, temp_c, voltage, pf
                   FROM site_readings WHERE ts >= ? AND ts < ? ORDER BY ts""", (fmt(start), fmt(end)))
    if not data:
        z = np.zeros(0)
        return {"ts": [], "hour": z, "load": z, "solar": z, "import": z, "export": z, "temp": z,
                "voltage": z, "pf": z}
    ts = [r[0] for r in data]
    arr = np.array([r[1:] for r in data], dtype=float)
    hour = np.array([int(t[11:13]) + int(t[14:16]) / 60.0 for t in ts])
    return {"ts": ts, "hour": hour, "load": arr[:, 0], "solar": arr[:, 1], "import": arr[:, 2],
            "export": arr[:, 3], "temp": arr[:, 4], "voltage": arr[:, 5], "pf": arr[:, 6]}


def _period_split(hours: np.ndarray, import_wh: np.ndarray) -> dict[str, float]:
    out = {"solar": 0.0, "normal": 0.0, "peak": 0.0}
    for h, w in zip(hours, import_wh):
        out[tariff.tod_period(h)["name"]] += w / 1000.0
    return out


def period_totals(start: datetime, end: datetime, partial: dict | None = None) -> dict:
    s = _slots(start, end)
    load = float(s["load"].sum()) / 1000
    solar = float(s["solar"].sum()) / 1000
    imp = float(s["import"].sum()) / 1000
    exp = float(s["export"].sum()) / 1000
    by_period = _period_split(s["hour"], s["import"])
    if partial:
        load += partial["load_wh"] / 1000
        solar += partial["solar_wh"] / 1000
        imp += partial["import_wh"] / 1000
        exp += partial["export_wh"] / 1000
        by_period[partial["period"]] += partial["import_wh"] / 1000
    peak_kw, peak_ts = 0.0, None
    if len(s["load"]):
        k = int(np.argmax(s["load"]))
        peak_kw = float(s["load"][k]) / 1000 / (config.SLOT_MINUTES / 60)
        peak_ts = s["ts"][k]
    return {"load_kwh": load, "solar_kwh": solar, "import_kwh": imp, "export_kwh": exp,
            "import_by_period": by_period, "peak_kw": peak_kw, "peak_ts": peak_ts,
            "slots": len(s["ts"])}


def cost_of(totals: dict, month_kwh: float) -> float:
    """Marginal-rate cost of a period's grid use (what it adds to the month's bill)."""
    mult = tariff.surcharge_multiplier()
    rate = tariff.marginal_rate(month_kwh)
    cost = 0.0
    for name, kwh in totals["import_by_period"].items():
        f = 1.0
        for p in config.TARIFF["tod_periods"]:
            if p["name"] == name and config.TARIFF["tod_enabled"]:
                f = p["factor"]
        cost += kwh * rate * f * mult
    return cost - totals["export_kwh"] * config.TARIFF["export_credit_per_kwh"]


def month_bill(any_day: datetime, upto: datetime | None = None, partial: dict | None = None,
               tod: bool | None = None) -> dict:
    m0 = month_start(any_day)
    m1 = next_month_start(any_day)
    end = min(m1, upto) if upto else m1
    tot = period_totals(m0, end, partial)
    days_billed = max((end - m0).total_seconds() / 86400.0, 1 / 96)
    b = tariff.bill(tot["import_by_period"], tot["export_kwh"], days_billed, days_in_month(m0), tod=tod)
    b.update({"month": m0.strftime("%Y-%m"), "label": m0.strftime("%B %Y"),
              "load_kwh": round(tot["load_kwh"], 2), "solar_kwh": round(tot["solar_kwh"], 2),
              "co2_kg": round(tot["import_kwh"] * EF, 1), "complete": end >= m1})
    return b


# ---------------------------------------------------------------------------- KPIs
def typical_kw_by_hour(now: datetime, days: int = 14) -> list[float]:
    start = day_start(now) - timedelta(days=days)
    data = rows("""SELECT CAST(substr(ts, 12, 2) AS INTEGER) h, AVG(load_wh)
                   FROM site_readings WHERE ts >= ? AND ts < ? GROUP BY h ORDER BY h""",
                (fmt(start), fmt(day_start(now))))
    out = [0.0] * 24
    for h, wh in data:
        out[int(h)] = round(float(wh) / 1000 / (config.SLOT_MINUTES / 60), 3)
    return out


def summary(now: datetime | None = None, partial: dict | None = None, projection: dict | None = None) -> dict:
    now = now or now_ist()
    today0 = day_start(now)
    today = period_totals(today0, floor_slot(now), partial)
    yday_same = period_totals(today0 - timedelta(days=1), floor_slot(now) - timedelta(days=1))
    mtd = period_totals(month_start(now), floor_slot(now), partial)
    bill_mtd = month_bill(now, upto=floor_slot(now), partial=partial)
    last_month = month_bill(month_start(now) - timedelta(days=1))
    cost_today = cost_of(today, mtd["import_kwh"])
    self_use = (today["solar_kwh"] - today["export_kwh"]) / today["solar_kwh"] if today["solar_kwh"] > 0 else 0.0
    self_suff = (today["load_kwh"] - today["import_kwh"]) / today["load_kwh"] if today["load_kwh"] > 0 else 0.0
    base = rows("""SELECT AVG(load_wh) FROM site_readings
                   WHERE ts >= ? AND CAST(substr(ts, 12, 2) AS INTEGER) BETWEEN 2 AND 4""",
                (fmt(today0 - timedelta(days=7)),))
    base_kw = float(base[0][0]) / 1000 / 0.25 if base and base[0][0] else 0.0
    if projection is None:
        elapsed = max((now - month_start(now)).total_seconds() / 86400, 0.5)
        dim = days_in_month(now)
        projection = {"import_kwh": mtd["import_kwh"] / elapsed * dim,
                      "export_kwh": mtd["export_kwh"] / elapsed * dim, "method": "run-rate"}
    proj_split = {k: v / max(mtd["import_kwh"], 1e-9) * projection["import_kwh"]
                  for k, v in mtd["import_by_period"].items()} if mtd["import_kwh"] > 0 else \
        {"normal": projection["import_kwh"], "solar": 0.0, "peak": 0.0}
    proj_bill = tariff.bill(proj_split, projection["export_kwh"], days_in_month(now), days_in_month(now))
    return {
        "now": fmt(now),
        "today": {
            "load_kwh": round(today["load_kwh"], 2), "import_kwh": round(today["import_kwh"], 2),
            "export_kwh": round(today["export_kwh"], 2), "solar_kwh": round(today["solar_kwh"], 2),
            "cost": round(cost_today, 2), "co2_kg": round(today["import_kwh"] * EF, 2),
            "peak_kw": round(today["peak_kw"], 2), "peak_ts": today["peak_ts"],
            "self_consumption": round(self_use, 3), "self_sufficiency": round(self_suff, 3),
        },
        "yesterday_same_time": {"load_kwh": round(yday_same["load_kwh"], 2),
                                "import_kwh": round(yday_same["import_kwh"], 2),
                                "cost": round(cost_of(yday_same, mtd["import_kwh"]), 2)},
        "month": {
            "label": month_start(now).strftime("%B %Y"),
            "load_kwh": round(mtd["load_kwh"], 1), "import_kwh": round(mtd["import_kwh"], 1),
            "export_kwh": round(mtd["export_kwh"], 1), "solar_kwh": round(mtd["solar_kwh"], 1),
            "bill_to_date": bill_mtd["total"], "co2_kg": round(mtd["import_kwh"] * EF, 1),
            "projected_import_kwh": round(projection["import_kwh"], 1),
            "projected_bill": proj_bill["total"], "projection_method": projection.get("method", "forecast"),
            "days_elapsed": round((now - month_start(now)).total_seconds() / 86400, 2),
            "days_in_month": days_in_month(now),
        },
        "last_month": {"label": last_month["label"], "bill": last_month["total"],
                       "import_kwh": last_month["units_imported"], "load_kwh": last_month["load_kwh"]},
        "base_load_kw": round(base_kw, 3),
        "typical_kw_by_hour": typical_kw_by_hour(now),
        "marginal_rate": tariff.marginal_rate(mtd["import_kwh"]),
        "tod_now": tariff.tod_period(now.hour + now.minute / 60.0),
    }


# ---------------------------------------------------------------------------- series
RANGES = {
    "24h": ("15min", timedelta(hours=24)),
    "7d": ("hour", timedelta(days=7)),
    "30d": ("day", timedelta(days=30)),
    "12m": ("month", None),
}


def _range_bounds(key: str, now: datetime) -> tuple[datetime, datetime, str]:
    if key not in RANGES:
        raise ValueError(f"range must be one of {list(RANGES)}")
    res, span = RANGES[key]
    end = floor_slot(now)
    if key == "12m":
        m = month_start(now)
        y, mo = m.year, m.month - 11
        while mo <= 0:
            mo += 12
            y -= 1
        return datetime(y, mo, 1), end, res
    if key == "30d":
        return day_start(now) - timedelta(days=29), end, res
    if key == "7d":
        return floor_hour(now) - timedelta(hours=7 * 24 - 1), end, res
    return end - span, end, res


def _bucket_expr(res: str) -> str:
    return {"15min": "ts", "hour": "substr(ts, 1, 13)", "day": "substr(ts, 1, 10)",
            "month": "substr(ts, 1, 7)"}[res]


def series(key: str, now: datetime | None = None) -> dict:
    now = now or now_ist()
    start, end, res = _range_bounds(key, now)
    b = _bucket_expr(res)
    data = rows(f"""SELECT {b} AS bucket, SUM(load_wh), SUM(solar_wh), SUM(import_wh), SUM(export_wh),
                           AVG(temp_c), MAX(temp_c), MAX(load_wh), COUNT(*)
                    FROM site_readings WHERE ts >= ? AND ts < ? GROUP BY bucket ORDER BY bucket""",
                (fmt(start), fmt(end)))
    out = defaultdict(list)
    for r in data:
        out["labels"].append(r[0] if res != "hour" else r[0] + ":00")
        out["load"].append(round(r[1] / 1000, 3))
        out["solar"].append(round(r[2] / 1000, 3))
        out["import"].append(round(r[3] / 1000, 3))
        out["export"].append(round(r[4] / 1000, 3))
        out["temp"].append(round(r[5], 1))
        out["temp_max"].append(round(r[6], 1))
        out["peak_kw"].append(round(r[7] / 1000 / 0.25, 2))
        out["slots"].append(r[8])
    rate = tariff.marginal_rate(150)
    # approximate cost per bucket for tooltips (marginal mid-slab rate incl. duty, minus export credit)
    out["cost"] = [round(i * rate * tariff.surcharge_multiplier() - e * config.TARIFF["export_credit_per_kwh"], 1)
                   for i, e in zip(out["import"], out["export"])]
    return {"range": key, "resolution": res, "unit": "kWh", "start": fmt(start), "end": fmt(end), **out}


def category_series(key: str, now: datetime | None = None) -> dict:
    now = now or now_ist()
    start, end, res = _range_bounds(key, now)
    cat_of = {a.id: a.category for a in APPLIANCES}
    if res in ("day", "month"):
        b = "day" if res == "day" else "substr(day, 1, 7)"
        data = rows(f"""SELECT {b} AS bucket, appliance_id, SUM(energy_wh) FROM appliance_daily
                        WHERE day >= ? AND day < ? GROUP BY bucket, appliance_id ORDER BY bucket""",
                    (start.strftime("%Y-%m-%d"), (end + timedelta(days=1)).strftime("%Y-%m-%d")))
    else:
        b = _bucket_expr(res)
        data = rows(f"""SELECT {b} AS bucket, appliance_id, SUM(energy_wh) FROM energy_readings
                        WHERE ts >= ? AND ts < ? GROUP BY bucket, appliance_id ORDER BY bucket""",
                    (fmt(start), fmt(end)))
    buckets: list[str] = []
    acc: dict[str, dict[str, float]] = {}
    for bucket, app_id, wh in data:
        if bucket not in acc:
            acc[bucket] = defaultdict(float)
            buckets.append(bucket)
        acc[bucket][cat_of.get(app_id, "electronics")] += wh / 1000
    cats = []
    for cid, label in config.CATEGORIES:
        cats.append({"id": cid, "label": label, "values": [round(acc[bk].get(cid, 0.0), 3) for bk in buckets]})
    labels = [bk + ":00" if res == "hour" else bk for bk in buckets]
    return {"range": key, "resolution": res, "labels": labels, "categories": cats}


def breakdown(key: str = "30d", now: datetime | None = None) -> dict:
    now = now or now_ist()
    if key == "today":
        start, end = day_start(now), floor_slot(now)
        data = rows("""SELECT appliance_id, SUM(energy_wh), SUM(CASE WHEN energy_wh > 0 THEN 1 ELSE 0 END)
                       FROM energy_readings WHERE ts >= ? AND ts < ? GROUP BY appliance_id""",
                    (fmt(start), fmt(end)))
        on_hours = {}
    else:
        start, end, _ = _range_bounds(key, now)
        data = rows("""SELECT appliance_id, SUM(energy_wh), SUM(on_slots) FROM appliance_daily
                       WHERE day >= ? AND day <= ? GROUP BY appliance_id""",
                    (start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")))
        on_hours = {r[0]: r[2] * config.SLOT_MINUTES / 60 for r in data}
    tot = period_totals(start, end)
    total_kwh = sum(r[1] for r in data) / 1000 or 1e-9
    b = tariff.bill(tot["import_by_period"], tot["export_kwh"], max((end - start).days, 1), 30)
    cost_per_kwh = b["total"] / total_kwh if total_kwh > 0 else 0
    apps = []
    for app_id, wh, _ in data:
        a = BY_ID.get(app_id)
        if not a:
            continue
        kwh = wh / 1000
        apps.append({"id": app_id, "name": a.name, "category": a.category, "room": a.room, "icon": a.icon,
                     "kwh": round(kwh, 2), "share": round(kwh / total_kwh, 4),
                     "cost": round(kwh * cost_per_kwh, 1), "hours_on": round(on_hours.get(app_id, 0), 1)})
    apps.sort(key=lambda x: -x["kwh"])
    cats = defaultdict(float)
    for x in apps:
        cats[x["category"]] += x["kwh"]
    return {"range": key, "start": fmt(start), "end": fmt(end), "total_kwh": round(total_kwh, 2),
            "cost_per_kwh": round(cost_per_kwh, 2), "appliances": apps,
            "categories": [{"id": c, "label": CATEGORY_LABEL[c], "kwh": round(cats.get(c, 0.0), 2),
                            "share": round(cats.get(c, 0.0) / total_kwh, 4)} for c, _ in config.CATEGORIES]}


def heatmap(days: int = 30, now: datetime | None = None) -> dict:
    now = now or now_ist()
    start = day_start(now) - timedelta(days=days - 1)
    data = rows("""SELECT substr(ts, 1, 10) d, CAST(substr(ts, 12, 2) AS INTEGER) h, SUM(load_wh)
                   FROM site_readings WHERE ts >= ? AND ts < ? GROUP BY d, h ORDER BY d, h""",
                (fmt(start), fmt(floor_hour(now))))
    day_labels = sorted({r[0] for r in data})
    idx = {d: i for i, d in enumerate(day_labels)}
    cells = [[h, idx[d], round(wh / 1000, 3)] for d, h, wh in data]
    vals = [c[2] for c in cells] or [0]
    return {"days": day_labels, "hours": list(range(24)), "cells": cells,
            "max": round(max(vals), 3), "min": round(min(vals), 3)}


def profiles(days: int = 60, now: datetime | None = None) -> dict:
    now = now or now_ist()
    start = day_start(now) - timedelta(days=days)
    data = rows("""SELECT CAST(substr(ts, 12, 2) AS INTEGER) h,
                          CASE WHEN strftime('%w', ts) IN ('0', '6') THEN 1 ELSE 0 END wk,
                          SUM(load_wh) / COUNT(DISTINCT substr(ts, 1, 10))
                   FROM site_readings WHERE ts >= ? AND ts < ? GROUP BY h, wk ORDER BY h""",
                (fmt(start), fmt(day_start(now))))
    wd, we = [0.0] * 24, [0.0] * 24
    for h, wk, wh in data:
        (we if wk else wd)[int(h)] = round(wh / 1000, 3)
    solar = rows("""SELECT CAST(substr(ts, 12, 2) AS INTEGER) h, SUM(solar_wh) / COUNT(DISTINCT substr(ts, 1, 10))
                    FROM site_readings WHERE ts >= ? AND ts < ? GROUP BY h ORDER BY h""",
                 (fmt(start), fmt(day_start(now))))
    sol = [0.0] * 24
    for h, wh in solar:
        sol[int(h)] = round(wh / 1000, 3)
    return {"days": days, "hours": list(range(24)), "weekday": wd, "weekend": we, "solar": sol}


def load_stats(days: int = 30, now: datetime | None = None) -> dict:
    now = now or now_ist()
    start = day_start(now) - timedelta(days=days)
    s = _slots(start, day_start(now))
    if not len(s["load"]):
        return {}
    kw = s["load"] / 1000 / 0.25
    k = int(np.argmax(kw))
    night = kw[(s["hour"] >= 2) & (s["hour"] < 5)]
    daily_kwh = s["load"].sum() / 1000 / max(days, 1)
    v = s["voltage"]
    return {
        "days": days, "peak_kw": round(float(kw[k]), 2), "peak_ts": s["ts"][k],
        "average_kw": round(float(kw.mean()), 3), "load_factor": round(float(kw.mean() / kw[k]), 3),
        "base_load_kw": round(float(np.median(night)), 3) if len(night) else None,
        "daily_kwh": round(float(daily_kwh), 2),
        "voltage_min": round(float(v.min()), 1), "voltage_max": round(float(v.max()), 1),
        "voltage_mean": round(float(v.mean()), 1), "pf_mean": round(float(s["pf"].mean()), 3),
        "solar_kwh": round(float(s["solar"].sum()) / 1000, 1),
        "self_consumption": round(float(1 - s["export"].sum() / s["solar"].sum()), 3) if s["solar"].sum() else 0,
    }


def bill_history(months: int = 12, now: datetime | None = None) -> list[dict]:
    now = now or now_ist()
    out = []
    m = month_start(now)
    for _ in range(months):
        b = month_bill(m, upto=floor_slot(now))
        flat = month_bill(m, upto=floor_slot(now), tod=False)
        out.append({"month": b["month"], "label": b["label"], "total": b["total"], "flat_total": flat["total"],
                    "import_kwh": b["units_imported"], "export_kwh": b["units_exported"],
                    "load_kwh": b["load_kwh"], "solar_kwh": b["solar_kwh"], "co2_kg": b["co2_kg"],
                    "complete": b["complete"]})
        m = month_start(m - timedelta(days=1))
    first = rows("SELECT MIN(ts) FROM site_readings")[0][0]
    out = [x for x in out if first and x["month"] >= first[:7]]
    return list(reversed(out))


def appliance_daily_matrix(days: int, now: datetime | None = None) -> tuple[list[str], dict[str, np.ndarray]]:
    """Daily kWh per appliance for the last `days` complete days."""
    now = now or now_ist()
    start = day_start(now) - timedelta(days=days)
    data = rows("""SELECT day, appliance_id, energy_wh FROM appliance_daily
                   WHERE day >= ? AND day < ? ORDER BY day""",
                (start.strftime("%Y-%m-%d"), day_start(now).strftime("%Y-%m-%d")))
    day_list = sorted({r[0] for r in data})
    idx = {d: i for i, d in enumerate(day_list)}
    mat = {a.id: np.zeros(len(day_list)) for a in APPLIANCES}
    for d, app_id, wh in data:
        if app_id in mat:
            mat[app_id][idx[d]] = wh / 1000
    return day_list, mat


def export_rows(days: int, now: datetime | None = None) -> tuple[list[str], list[list]]:
    """15-minute readings with one column per appliance, for CSV download."""
    now = now or now_ist()
    start = day_start(now) - timedelta(days=days)
    site = rows("""SELECT ts, load_wh, solar_wh, import_wh, export_wh, temp_c, voltage, pf
                   FROM site_readings WHERE ts >= ? ORDER BY ts""", (fmt(start),))
    per = rows("SELECT ts, appliance_id, energy_wh FROM energy_readings WHERE ts >= ?", (fmt(start),))
    by_ts: dict[str, dict[str, float]] = defaultdict(dict)
    for ts, a, wh in per:
        by_ts[ts][a] = wh
    ids = [a.id for a in APPLIANCES]
    header = ["timestamp_ist", "load_wh", "solar_wh", "grid_import_wh", "grid_export_wh", "temp_c",
              "voltage_v", "power_factor"] + [f"{i}_wh" for i in ids]
    out = [list(r) + [by_ts[r[0]].get(i, "") for i in ids] for r in site]
    return header, out
