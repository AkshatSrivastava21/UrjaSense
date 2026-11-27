"""
Anomaly and fault detection on the stored history.

Three complementary detectors:

1. Appliance-day detector (temperature-adjusted robust z-score)
   For every appliance a small gradient-boosting model learns how much energy it
   normally uses on a day with a given max/min temperature and weekday. Each day's
   residual (actual - expected) is scaled by the median absolute deviation (MAD) of the
   residuals on days the appliance is in use. A day is flagged when z > 5.5 and the excess
   is material (> 0.5 kWh and > 60 % above expected). Because the
   expectation follows the weather, a hot day of AC use is normal but an AC running on
   a mild day, or a fridge using triple its usual energy, is not.

2. Whole-home Isolation Forest (Liu, Ting & Zhou, 2008)
   Hourly points described by load, time of day, weekend, temperature and the deviation
   from the usual load for that hour. Isolation Forest isolates points that are easy to
   separate from the rest; consecutive flagged hours become one event.

3. Power-quality rule
   15-minute voltage outside the +/-6 % (warning) or +/-10 % (critical) band of 230 V.

Detections are merged into incidents and scored against the faults that the simulator
planted in the history (ground truth): recall, precision and F1.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor, IsolationForest

from . import config, tariff, weather
from .appliances import APPLIANCES, BY_ID
from .database import load_events, rows, db
from .timeutil import day_start, fmt, now_ist, parse

Z_THRESHOLD = 5.5
IF_CONTAMINATION = 0.003
R = config.ALERT_RULES


def _rate() -> float:
    return tariff.marginal_rate(200) * tariff.surcharge_multiplier()


def _severity(excess_kwh: float, z: float) -> str:
    cost = excess_kwh * _rate()
    if cost >= 60 or z >= 12:
        return "critical"
    if cost >= 25 or z >= 7:
        return "serious"
    return "warning"


class AnomalyDetector:
    def __init__(self) -> None:
        self.ready = False
        self.status = "not run"
        self.lock = threading.Lock()
        self.result: dict = {}

    # ------------------------------------------------------------------ detector 1
    def appliance_days(self, until: datetime) -> list[dict]:
        data = rows("SELECT day, appliance_id, energy_wh FROM appliance_daily WHERE day < ? ORDER BY day",
                    (until.strftime("%Y-%m-%d"),))
        if not data:
            return []
        df = pd.DataFrame(data, columns=["day", "app", "wh"])
        df["kwh"] = df["wh"] / 1000.0
        piv = df.pivot_table(index="day", columns="app", values="kwh", aggfunc="sum").fillna(0.0)
        days = [datetime.strptime(d, "%Y-%m-%d").date() for d in piv.index]
        feats = pd.DataFrame({
            "tmax": [weather.day_weather(d).tmax for d in days],
            "tmin": [weather.day_weather(d).tmin for d in days],
            "dow": [d.weekday() for d in days],
            "weekend": [int(d.weekday() >= 5) for d in days],
        }, index=piv.index)
        events = []
        for app in APPLIANCES:
            if app.id not in piv.columns:
                continue
            y = piv[app.id].values
            if y.max() - y.min() < 0.05:
                continue
            def fit(mask: np.ndarray):
                m = HistGradientBoostingRegressor(max_iter=150, learning_rate=0.06, min_samples_leaf=25,
                                                  random_state=7)
                m.fit(feats.values[mask], y[mask])
                exp_ = np.clip(m.predict(feats.values), 0, None)
                res_ = y - exp_
                # spread is measured only on days the appliance is (or should be) in use; months of
                # off-season zeros would otherwise shrink it and make every winter day look abnormal
                use = (exp_ > 0.15) | (y > 0.15)
                r_use = res_[use & mask] if (use & mask).sum() >= 20 else res_[mask]
                mad = np.median(np.abs(r_use - np.median(r_use))) * 1.4826
                return exp_, res_, max(mad, 0.08)

            # two-pass robust fit: days that look abnormal in pass 1 are left out of pass 2,
            # so a multi-day fault cannot teach the model that the fault is normal
            expected, resid, scale = fit(np.ones(len(y), dtype=bool))
            clean = resid / scale < 3.5
            if clean.sum() >= 30:
                expected, resid, scale = fit(clean)
            z = resid / scale
            for i in np.where((z > Z_THRESHOLD) & (resid > np.maximum(0.5, 0.6 * expected)))[0]:
                excess = float(resid[i])
                events.append({
                    "kind": "appliance_day", "appliance_id": app.id, "appliance": app.name,
                    "start": piv.index[i] + " 00:00:00", "end": piv.index[i] + " 23:59:59",
                    "actual_kwh": round(float(y[i]), 2), "expected_kwh": round(float(expected[i]), 2),
                    "excess_kwh": round(excess, 2), "z": round(float(z[i]), 1),
                    "detectors": ["Robust z-score (temperature-adjusted)"],
                })
        return self._merge_consecutive(events)

    @staticmethod
    def _merge_consecutive(events: list[dict]) -> list[dict]:
        """Join flagged days of the same appliance that follow each other into one incident."""
        events.sort(key=lambda e: (e["appliance_id"], e["start"]))
        merged: list[dict] = []
        for e in events:
            last = merged[-1] if merged else None
            if (last and last["appliance_id"] == e["appliance_id"]
                    and (parse(e["start"]) - parse(last["end"])) <= timedelta(seconds=1)):
                last["end"] = e["end"]
                last["actual_kwh"] = round(last["actual_kwh"] + e["actual_kwh"], 2)
                last["expected_kwh"] = round(last["expected_kwh"] + e["expected_kwh"], 2)
                last["excess_kwh"] = round(last["excess_kwh"] + e["excess_kwh"], 2)
                last["z"] = max(last["z"], e["z"])
                last["days"] = last.get("days", 1) + 1
            else:
                merged.append(dict(e, days=1))
        return merged

    # ------------------------------------------------------------------ detector 2
    def isolation_forest(self, until: datetime, days: int = 180) -> tuple[list[dict], dict]:
        start = day_start(until) - timedelta(days=days)
        data = rows("""SELECT substr(ts, 1, 13) h, SUM(load_wh) / 1000.0, AVG(temp_c), COUNT(*)
                       FROM site_readings WHERE ts >= ? AND ts < ? GROUP BY h ORDER BY h""",
                    (fmt(start), fmt(day_start(until))))
        df = pd.DataFrame(data, columns=["h", "load", "temp", "n"])
        df = df[df["n"] == 4]
        if len(df) < 24 * 30:
            return [], {}
        idx = pd.DatetimeIndex(pd.to_datetime(df["h"] + ":00:00"))
        df.index = idx
        hour = idx.hour
        typical = df.groupby(hour)["load"].transform(lambda s: s.rolling(28, min_periods=7).median().shift(1))
        typical = typical.fillna(df.groupby(hour)["load"].transform("median"))
        dev = df["load"] - typical
        X = np.column_stack([df["load"], np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24),
                             (idx.day_of_week >= 5).astype(int), df["temp"], dev])
        model = IsolationForest(n_estimators=300, contamination=IF_CONTAMINATION, random_state=11)
        flags = model.fit_predict(X) == -1
        scores = -model.score_samples(X)
        flags &= dev.values > 0.6               # only report unusually HIGH consumption
        events, cur = [], None
        for t, f, d, s in zip(idx, flags, dev.values, scores):
            if f:
                if cur and (t - cur["_last"]) <= pd.Timedelta(hours=2):
                    cur["_last"] = t
                    cur["excess_kwh"] += float(d)
                    cur["score"] = max(cur["score"], float(s))
                else:
                    cur = {"kind": "site_hours", "appliance_id": None, "appliance": "Whole home",
                           "_first": t, "_last": t, "excess_kwh": float(d), "score": float(s),
                           "detectors": ["Isolation Forest"]}
                    events.append(cur)
        for e in events:
            e["hours_long"] = int((e["_last"] - e["_first"]) / pd.Timedelta(hours=1)) + 1
            e["start"] = fmt(e.pop("_first").to_pydatetime())
            e["end"] = fmt((e.pop("_last") + pd.Timedelta(minutes=59)).to_pydatetime())
            e["excess_kwh"] = round(e["excess_kwh"], 2)
            e["score"] = round(e["score"], 3)
        recent = df.index >= df.index.max() - pd.Timedelta(days=90)
        scatter = {
            "points": [[int(h), round(float(l), 3), int(f), round(float(s), 3), fmt(t.to_pydatetime())]
                       for h, l, f, s, t in zip(hour[recent], df["load"][recent], flags[recent],
                                                scores[recent], idx[recent])],
            "contamination": IF_CONTAMINATION, "n_estimators": 300, "days": 90,
        }
        return events, scatter

    # ------------------------------------------------------------------ detector 3
    def voltage_events(self, until: datetime) -> list[dict]:
        data = rows("""SELECT ts, voltage FROM site_readings
                       WHERE ts < ? AND (voltage < ? OR voltage > ?) ORDER BY ts""",
                    (fmt(day_start(until)), R["voltage_warn_low"], R["voltage_warn_high"]))
        events, cur = [], None
        for ts, v in data:
            t = parse(ts)
            if cur and t - cur["_last"] <= timedelta(minutes=30):
                cur["_last"] = t
                cur["min_v"] = min(cur["min_v"], v)
                cur["max_v"] = max(cur["max_v"], v)
            else:
                cur = {"kind": "voltage", "appliance_id": None, "appliance": "Supply", "_first": t, "_last": t,
                       "min_v": v, "max_v": v, "excess_kwh": 0.0, "detectors": ["Power-quality rule"]}
                events.append(cur)
        for e in events:
            e["start"] = fmt(e.pop("_first"))
            e["end"] = fmt(e.pop("_last") + timedelta(minutes=14, seconds=59))
            e["min_v"], e["max_v"] = round(e["min_v"], 1), round(e["max_v"], 1)
        return events

    # ------------------------------------------------------------------ orchestration
    def run(self, now: datetime | None = None) -> dict:
        now = now or now_ist()
        with self.lock:
            self.status = "running"
        apps = self.appliance_days(now)
        site, scatter = self.isolation_forest(now)
        volts = self.voltage_events(now)

        incidents = list(apps)
        for ev in site:
            day = ev["start"][:10]
            match = next((i for i in incidents if i["start"][:10] == day or
                          (i["start"] <= ev["end"] and ev["start"] <= i["end"])), None)
            if match:
                if "Isolation Forest" not in match["detectors"]:
                    match["detectors"].append("Isolation Forest")
                match.setdefault("hours", []).append([ev["start"], ev["end"]])
            elif ev["excess_kwh"] >= 2.0 or ev["hours_long"] >= 3:
                # on its own, an Isolation Forest event must be substantial to be reported
                incidents.append(ev)
        incidents.extend(volts)

        rate = _rate()
        for i, inc in enumerate(sorted(incidents, key=lambda x: x["start"])):
            inc["id"] = i + 1
            z = inc.get("z", 0.0)
            if inc["kind"] == "voltage":
                low = inc["min_v"] < R["voltage_crit_low"] or inc["max_v"] > R["voltage_crit_high"]
                inc["severity"] = "critical" if low else "warning"
                inc["title"] = "Under-voltage" if inc["min_v"] < 230 else "Over-voltage"
                inc["message"] = (f"Supply voltage reached {inc['min_v']:.0f} V (limit "
                                  f"{R['voltage_crit_low']:.0f} V). Sensitive electronics and motors are at risk.")
                inc["action"] = "Report to the DISCOM helpline (1912); use a stabiliser for the fridge and AC."
            elif inc["kind"] == "site_hours":
                inc["severity"] = _severity(inc["excess_kwh"], 0)
                inc["title"] = "Unusual whole-home consumption"
                inc["message"] = (f"About {inc['excess_kwh']:.1f} kWh more than usual for these hours, not "
                                  f"explained by any single smart plug.")
                inc["action"] = "Check unmetered loads and appliances not on a smart plug."
            else:
                inc["severity"] = _severity(inc["excess_kwh"], z)
                inc["title"] = f"{inc['appliance']} used {inc['actual_kwh'] / max(inc['expected_kwh'], 0.01):.1f}x its usual energy" \
                    if inc["expected_kwh"] >= 0.05 else f"{inc['appliance']} ran when it is normally off"
                span = "on this day" if inc.get("days", 1) == 1 else f"over {inc['days']} days"
                inc["message"] = (f"{inc['actual_kwh']:.2f} kWh {span} against {inc['expected_kwh']:.2f} kWh "
                                  f"expected for the weather (peak z = {z:.1f}).")
                inc["action"] = ACTIONS.get(inc["appliance_id"], "Inspect the appliance and its usage that day.")
            inc["excess_cost"] = round(inc["excess_kwh"] * rate, 1)
        incidents.sort(key=lambda x: x["start"], reverse=True)
        evaluation = self.evaluate(incidents)
        result = {
            "generated": fmt(now), "incidents": incidents, "scatter": scatter, "evaluation": evaluation,
            "summary": {
                "count": len(incidents),
                "critical": sum(1 for i in incidents if i["severity"] == "critical"),
                "serious": sum(1 for i in incidents if i["severity"] == "serious"),
                "warning": sum(1 for i in incidents if i["severity"] == "warning"),
                "excess_kwh": round(sum(i["excess_kwh"] for i in incidents), 1),
                "excess_cost": round(sum(i["excess_cost"] for i in incidents), 0),
            },
            "method": {"z_threshold": Z_THRESHOLD, "if_contamination": IF_CONTAMINATION,
                       "voltage_band": [R["voltage_crit_low"], R["voltage_warn_low"], R["voltage_warn_high"],
                                        R["voltage_crit_high"]]},
        }
        with self.lock:
            self.result = result
            self.ready = True
            self.status = "ready"
        return result

    def evaluate(self, incidents: list[dict]) -> dict:
        with db() as conn:
            truth = load_events(conn)
        if not truth:
            return {"available": False}
        hits, details = 0, []
        matched_ids = set()
        for ev in truth:
            lo = fmt(ev.start - timedelta(days=1))
            hi = fmt(ev.end + timedelta(days=1))
            found = []
            for inc in incidents:
                overlaps = inc["start"] <= fmt(ev.end) and fmt(ev.start) <= inc["end"]
                near = inc["start"] <= hi and lo <= inc["end"]
                if ev.kind == "voltage_sag":
                    ok = inc["kind"] == "voltage" and overlaps
                else:
                    ok = near and (inc["appliance_id"] == ev.appliance_id or
                                   (inc["kind"] == "site_hours" and overlaps))
                if ok:
                    found.append(inc["id"])
            if found:
                hits += 1
                matched_ids.update(found)
            details.append({"kind": ev.kind, "appliance_id": ev.appliance_id,
                            "appliance": BY_ID[ev.appliance_id].name if ev.appliance_id else "Supply",
                            "start": fmt(ev.start), "end": fmt(ev.end), "description": ev.description,
                            "detected": bool(found), "incident_ids": found})
        first = min(fmt(e.start) for e in truth)
        considered = [i for i in incidents if i["end"] >= fmt(parse(first) - timedelta(days=30))]
        tp = sum(1 for i in considered if i["id"] in matched_ids)
        precision = tp / len(considered) if considered else 0.0
        recall = hits / len(truth)
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        return {"available": True, "planted": len(truth), "detected": hits, "recall": round(recall, 3),
                "precision": round(precision, 3), "f1": round(f1, 3), "incidents_considered": len(considered),
                "true_positive_incidents": tp, "events": details}

    def describe(self) -> dict:
        with self.lock:
            return {"ready": self.ready, "status": self.status, **self.result}


ACTIONS = {
    "ac_bedroom": "Use the AC's sleep timer or a smart plug schedule so it cannot run in an empty room.",
    "ac_living": "Switch off at the plug when leaving; set 24 °C (BEE default) when in use.",
    "fridge": "Check the door gasket and that the door closes fully; clean the condenser coils.",
    "geyser": "Get the thermostat checked; fit a geyser timer so it cannot heat for hours.",
    "room_heater": "Use the heater's timer or a smart plug cut-off at bedtime.",
    "water_pump": "Install or repair an automatic water-level controller (float switch).",
    "other": "Walk around with the main meter reading and unplug idle devices until the load drops.",
    "ev_charger": "Check the charger; a healthy charge should stop when the battery is full.",
}
