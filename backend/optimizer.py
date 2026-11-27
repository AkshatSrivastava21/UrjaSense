"""
Load-shifting optimizer (demand-side management).

Decides when tomorrow's flexible appliances (washing machine, water pump, iron, EV
charging) should run so the day's electricity cost is lowest, given

* the Time-of-Day price of every 15-minute slot,
* the forecast of non-flexible household load (from the ML forecaster),
* the rooftop solar forecast (self-consumed solar is worth the retail price,
  exported solar only the feed-in credit),
* the sanctioned load (soft cap on grid import),
* each task's allowed window, duration and the household's usual start time
  (learned from the last 60 days of smart-plug data).

Mixed-integer linear program, solved exactly with HiGHS (branch-and-cut) via SciPy:

  minimise   sum_t 0.25 (p_t imp_t - e exp_t + M over_t) + w_peak peak + w_comfort sum_a,s d_a,s x_a,s
  subject to sum_s x_a,s = 1                                    each task starts exactly once
             imp_t - exp_t - sum_a,s P_a [t in run(a,s)] x_a,s = base_t - solar_t      energy balance
             imp_t - over_t <= sanctioned load                  soft import cap
             imp_t - peak <= 0                                  daily peak import
             x binary; imp, exp, over, peak >= 0

Windows may wrap past midnight (the schedule is treated as a repeating daily pattern).
A greedy heuristic is used if the MILP solver is unavailable, and as a comparison.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np

from . import config, tariff, weather
from .appliances import FLEXIBLE, Appliance
from .database import rows
from .timeutil import day_start, fmt, now_ist

N = config.SLOTS_PER_DAY
DT = config.SLOT_MINUTES / 60.0
EF = config.GRID_EMISSION_FACTOR

try:
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import lil_matrix
    HAVE_MILP = True
except Exception:  # pragma: no cover - SciPy < 1.9
    HAVE_MILP = False


@dataclass
class Task:
    id: str
    name: str
    icon: str
    power_kw: float
    slots: int
    window: tuple[float, float]
    preferred: int
    runs_per_month: float
    learned: bool
    allowed: list[int] = field(default_factory=list)

    def run_slots(self, s: int) -> list[int]:
        return [(s + k) % N for k in range(self.slots)]


def allowed_starts(window: tuple[float, float], d: int) -> list[int]:
    ws, we = int(round(window[0] / DT)) % N, int(round(window[1] / DT)) % N
    if window[1] > window[0]:
        return list(range(ws, max(ws, int(round(window[1] / DT)) - d) + 1))
    length = (we - ws) % N or N
    return [(ws + k) % N for k in range(0, length - d + 1)]


def _cyc_dist_h(a: int, b: int) -> float:
    d = abs(a - b) % N
    return min(d, N - d) * DT


def _slot_label(s: int) -> str:
    m = (s % N) * config.SLOT_MINUTES
    return f"{m // 60:02d}:{m % 60:02d}"


# ---------------------------------------------------------------------------- inputs
def learned_habits(app: Appliance, now: datetime, weekend: bool, days: int = 60) -> dict:
    start = day_start(now) - timedelta(days=days)
    data = rows("""SELECT ts, energy_wh FROM energy_readings WHERE appliance_id = ? AND ts >= ? AND ts < ?
                   ORDER BY ts""", (app.id, fmt(start), fmt(day_start(now))))
    thr = max(app.standby_w * DT * 2, app.rated_w * DT * 0.2)
    runs, cur = [], None
    prev_ts = None
    for ts, wh in data:
        t = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        on = wh > thr
        contiguous = prev_ts is not None and (t - prev_ts) == timedelta(minutes=config.SLOT_MINUTES)
        if on and cur and contiguous:
            cur["n"] += 1
            cur["wh"] += wh
        elif on:
            cur = {"start": t, "n": 1, "wh": wh}
            runs.append(cur)
        else:
            cur = None
        prev_ts = t
    same = [r for r in runs if (r["start"].weekday() >= 5) == weekend and r["n"] >= 1]
    window = app.window_weekend if weekend else app.window_weekday
    sess = [s for s in app.sessions if (s.p_weekend if weekend else s.p_weekday) > 0] or list(app.sessions)
    if len(same) >= 3:
        starts = sorted(r["start"].hour * 4 + r["start"].minute // 15 for r in same)
        preferred = int(np.median(starts))
        slots = int(max(1, round(np.median([r["n"] for r in runs]))))
        power = float(np.sum([r["wh"] for r in runs]) / np.sum([r["n"] for r in runs]) / DT / 1000)
        learned = True
    else:
        preferred = int(round(sess[0].start / DT)) % N
        slots = int(max(1, round(sess[0].duration / DT)))
        power = app.rated_w / 1000
        learned = False
    n_weekend_days = sum(1 for k in range(days) if (start + timedelta(days=k)).weekday() >= 5)
    n_type_days = n_weekend_days if weekend else days - n_weekend_days
    # runs per month that fall on this kind of day (weekday or weekend)
    runs_this_type = len(same) / max(n_type_days, 1) * (30 * n_type_days / days)
    return {"preferred": preferred, "slots": slots, "power_kw": round(power, 3),
            "runs_per_month": round(runs_this_type, 1), "window": window, "learned": learned}


def build_tasks(day: date, now: datetime, include: list[str] | None = None) -> list[Task]:
    weekend = day.weekday() >= 5
    tasks = []
    for app in FLEXIBLE:
        if include is not None and app.id not in include:
            continue
        h = learned_habits(app, now, weekend)
        t = Task(app.id, app.name, app.icon, h["power_kw"], h["slots"], h["window"], h["preferred"],
                 h["runs_per_month"], h["learned"])
        t.allowed = allowed_starts(t.window, t.slots)
        if t.preferred not in t.allowed and t.allowed:
            t.preferred = min(t.allowed, key=lambda s: _cyc_dist_h(s, t.preferred))
        tasks.append(t)
    return tasks


def flexible_share_by_hour(now: datetime, days: int = 28) -> np.ndarray:
    start = day_start(now) - timedelta(days=days)
    ids = tuple(a.id for a in FLEXIBLE)
    q = ",".join("?" * len(ids))
    flex = rows(f"""SELECT CAST(substr(ts, 12, 2) AS INTEGER) h, SUM(energy_wh) FROM energy_readings
                    WHERE ts >= ? AND ts < ? AND appliance_id IN ({q}) GROUP BY h""",
                (fmt(start), fmt(day_start(now)), *ids))
    tot = rows("""SELECT CAST(substr(ts, 12, 2) AS INTEGER) h, SUM(load_wh) FROM site_readings
                  WHERE ts >= ? AND ts < ? GROUP BY h""", (fmt(start), fmt(day_start(now))))
    f = np.zeros(24)
    t = np.zeros(24)
    for h, wh in flex:
        f[int(h)] = wh
    for h, wh in tot:
        t[int(h)] = wh
    return np.divide(f, t, out=np.zeros(24), where=t > 0)


def base_load_kw(day: date, now: datetime, forecaster=None) -> tuple[np.ndarray, str]:
    """Non-flexible load forecast for each 15-minute slot of `day` (kW)."""
    prof, source = None, "ML forecast"
    if forecaster is not None and getattr(forecaster, "ready", False):
        prof = forecaster.day_profile(datetime(day.year, day.month, day.day))
    if prof is None:
        source = "14-day same-weekday average"
        weekend = day.weekday() >= 5
        data = rows("""SELECT CAST(substr(ts, 12, 2) AS INTEGER) h, SUM(load_wh) / COUNT(DISTINCT substr(ts, 1, 10))
                       FROM site_readings WHERE ts >= ? AND ts < ?
                       AND (CASE WHEN strftime('%w', ts) IN ('0', '6') THEN 1 ELSE 0 END) = ?
                       GROUP BY h ORDER BY h""",
                    (fmt(day_start(now) - timedelta(days=21)), fmt(day_start(now)), int(weekend)))
        prof = np.zeros(24)
        for h, wh in data:
            prof[int(h)] = wh / 1000
    share = flexible_share_by_hour(now)
    hourly_kw = np.clip(np.asarray(prof) * (1 - share), 0.05, None)
    return np.repeat(hourly_kw, N // 24), source


def solar_kw(day: date, now: datetime) -> np.ndarray:
    today = now.date()
    if day <= today:
        clr = weather.day_weather(day).clearness
    else:
        clr = 0.5 * weather.expected_clearness(day) + 0.5 * weather.day_weather(today).clearness
    return weather.day_solar_kw(day, clearness=clr)


def prices(month_kwh: float) -> tuple[np.ndarray, list[str]]:
    hours = np.arange(N) * DT
    p = np.array([tariff.price_per_kwh(h, month_kwh) for h in hours])
    names = [tariff.tod_period(h)["name"] for h in hours]
    return p, names


# ---------------------------------------------------------------------------- evaluation
def evaluate(starts: dict[str, int], tasks: list[Task], base: np.ndarray, solar: np.ndarray,
             price: np.ndarray, limit_kw: float) -> dict:
    load = base.copy()
    for t in tasks:
        for k in t.run_slots(starts[t.id]):
            load[k] += t.power_kw
    net = load - solar
    imp = np.clip(net, 0, None)
    exp = np.clip(-net, 0, None)
    cost = float(np.sum(price * imp - config.TARIFF["export_credit_per_kwh"] * exp) * DT)
    solar_used = float(np.sum(np.minimum(load, solar)) * DT)
    solar_total = float(np.sum(solar) * DT)
    return {"load_kw": np.round(load, 3).tolist(), "import_kw": np.round(imp, 3).tolist(),
            "export_kw": np.round(exp, 3).tolist(), "cost": round(cost, 2),
            "peak_kw": round(float(imp.max()), 3), "co2_kg": round(float(imp.sum() * DT * EF), 2),
            "import_kwh": round(float(imp.sum() * DT), 2), "export_kwh": round(float(exp.sum() * DT), 2),
            "self_consumption": round(solar_used / solar_total, 3) if solar_total else 0.0,
            "overload_slots": int(np.sum(imp > limit_kw + 1e-6))}


def _objective_extra(starts, tasks, w_comfort):
    return sum(w_comfort * _cyc_dist_h(starts[t.id], t.preferred) for t in tasks)


# ---------------------------------------------------------------------------- solvers
def solve_milp(tasks, base, solar, price, limit_kw, w_comfort, w_peak, penalty):
    e_rate = config.TARIFF["export_credit_per_kwh"]
    x_index = [(ti, s) for ti, t in enumerate(tasks) for s in t.allowed]
    nx = len(x_index)
    n_var = nx + 3 * N + 1
    imp0, exp0, over0, peak_i = nx, nx + N, nx + 2 * N, nx + 3 * N
    c = np.zeros(n_var)
    for j, (ti, s) in enumerate(x_index):
        c[j] = w_comfort * _cyc_dist_h(s, tasks[ti].preferred)
    c[imp0:imp0 + N] = price * DT
    c[exp0:exp0 + N] = -e_rate * DT
    c[over0:over0 + N] = penalty * DT
    c[peak_i] = w_peak

    n_eq = len(tasks) + N
    A_eq = lil_matrix((n_eq, n_var))
    b_eq = np.zeros(n_eq)
    for j, (ti, s) in enumerate(x_index):
        A_eq[ti, j] = 1.0
        for k in tasks[ti].run_slots(s):
            A_eq[len(tasks) + k, j] = -tasks[ti].power_kw
    for i in range(len(tasks)):
        b_eq[i] = 1.0
    for k in range(N):
        A_eq[len(tasks) + k, imp0 + k] = 1.0
        A_eq[len(tasks) + k, exp0 + k] = -1.0
        b_eq[len(tasks) + k] = base[k] - solar[k]
    A_ub = lil_matrix((2 * N, n_var))
    b_ub = np.zeros(2 * N)
    for k in range(N):
        A_ub[k, imp0 + k] = 1.0
        A_ub[k, over0 + k] = -1.0
        b_ub[k] = limit_kw
        A_ub[N + k, imp0 + k] = 1.0
        A_ub[N + k, peak_i] = -1.0
    integrality = np.zeros(n_var)
    integrality[:nx] = 1
    lb = np.zeros(n_var)
    ub = np.full(n_var, np.inf)
    ub[:nx] = 1.0
    t0 = time.perf_counter()
    res = milp(c, constraints=[LinearConstraint(A_eq.tocsr(), b_eq, b_eq),
                               LinearConstraint(A_ub.tocsr(), -np.inf, b_ub)],
               integrality=integrality, bounds=Bounds(lb, ub),
               options={"time_limit": 20, "mip_rel_gap": 1e-7, "disp": False})
    secs = time.perf_counter() - t0
    if res.x is None:
        raise RuntimeError(f"MILP failed: {res.message}")
    starts = {}
    for ti, t in enumerate(tasks):
        best = max((j for j, (tj, _) in enumerate(x_index) if tj == ti), key=lambda j: res.x[j])
        starts[t.id] = x_index[best][1]
    return starts, {"method": "Mixed-integer linear programming (HiGHS branch-and-cut via SciPy)",
                    "status": "optimal" if res.status == 0 else str(res.message),
                    "objective": round(float(res.fun), 3), "seconds": round(secs, 4),
                    "variables": n_var, "binary_variables": nx, "constraints": n_eq + 2 * N,
                    "mip_gap": float(getattr(res, "mip_gap", 0.0) or 0.0)}


def solve_greedy(tasks, base, solar, price, limit_kw, w_comfort, w_peak, penalty):
    t0 = time.perf_counter()
    starts = {t.id: t.preferred for t in tasks}
    placed: list[Task] = []
    order = sorted(tasks, key=lambda t: -t.power_kw * t.slots)

    def score(st, ts):
        ev = evaluate(st, ts, base, solar, price, limit_kw)
        over = np.clip(np.array(ev["import_kw"]) - limit_kw, 0, None).sum() * DT * penalty
        return ev["cost"] + w_peak * ev["peak_kw"] + over + _objective_extra(st, ts, w_comfort)

    for t in order:
        placed.append(t)
        best_s, best_v = t.preferred, float("inf")
        for s in t.allowed:
            trial = {p.id: starts[p.id] for p in placed}
            trial[t.id] = s
            v = score(trial, placed)
            if v < best_v - 1e-9:
                best_s, best_v = s, v
        starts[t.id] = best_s
    return starts, {"method": "Greedy heuristic (largest task first)", "status": "heuristic",
                    "objective": round(score(starts, tasks), 3), "seconds": round(time.perf_counter() - t0, 4),
                    "variables": None, "binary_variables": None, "constraints": None, "mip_gap": None}


# ---------------------------------------------------------------------------- public API
def optimize(day: date | None = None, now: datetime | None = None, forecaster=None,
             include: list[str] | None = None, limit_kw: float | None = None,
             comfort_weight: float | None = None, month_kwh: float | None = None,
             _with_monthly: bool = True) -> dict:
    now = now or now_ist()
    day = day or (now + timedelta(days=1)).date()
    limit_kw = config.SITE["sanctioned_load_kw"] if limit_kw is None else float(limit_kw)
    w_comfort = config.OPTIMIZER["comfort_weight"] if comfort_weight is None else float(comfort_weight)
    w_peak, penalty = config.OPTIMIZER["peak_weight"], config.OPTIMIZER["overload_penalty"]
    if month_kwh is None:
        month_kwh = float(rows("SELECT COALESCE(SUM(import_wh), 0) / 1000.0 FROM site_readings WHERE ts >= ?",
                               (now.strftime("%Y-%m-01 00:00:00"),))[0][0])
    tasks = build_tasks(day, now, include)
    base, base_source = base_load_kw(day, now, forecaster)
    solar = solar_kw(day, now)
    price, period = prices(month_kwh)
    baseline_starts = {t.id: t.preferred for t in tasks}
    if not tasks:
        raise ValueError("Select at least one appliance to schedule.")
    if HAVE_MILP:
        try:
            opt_starts, solver = solve_milp(tasks, base, solar, price, limit_kw, w_comfort, w_peak, penalty)
        except Exception as exc:  # pragma: no cover - fall back rather than fail the request
            opt_starts, solver = solve_greedy(tasks, base, solar, price, limit_kw, w_comfort, w_peak, penalty)
            solver["note"] = f"MILP unavailable ({exc}); greedy used"
    else:  # pragma: no cover
        opt_starts, solver = solve_greedy(tasks, base, solar, price, limit_kw, w_comfort, w_peak, penalty)
    greedy_starts, greedy_info = solve_greedy(tasks, base, solar, price, limit_kw, w_comfort, w_peak, penalty)

    before = evaluate(baseline_starts, tasks, base, solar, price, limit_kw)
    after = evaluate(opt_starts, tasks, base, solar, price, limit_kw)
    greedy = evaluate(greedy_starts, tasks, base, solar, price, limit_kw)

    out_tasks, monthly = [], 0.0
    for t in tasks:
        # per-task attribution: the task's own cost at its usual time and at its new time, with
        # every other task left at its usual time (an unmoved task therefore saves exactly zero)
        others = [o for o in tasks if o.id != t.id]
        without = evaluate({o.id: baseline_starts[o.id] for o in others}, others, base, solar, price,
                           limit_kw)["cost"]
        moved = dict(baseline_starts)
        moved[t.id] = opt_starts[t.id]
        b_cost = before["cost"] - without
        o_cost = evaluate(moved, tasks, base, solar, price, limit_kw)["cost"] - without
        saving = b_cost - o_cost
        monthly += saving * t.runs_per_month
        bs, os_ = baseline_starts[t.id], opt_starts[t.id]
        out_tasks.append({
            "id": t.id, "name": t.name, "icon": t.icon, "power_kw": t.power_kw,
            "duration_h": round(t.slots * DT, 2), "energy_kwh": round(t.power_kw * t.slots * DT, 2),
            "window": [_slot_label(int(round(t.window[0] / DT))), _slot_label(int(round(t.window[1] / DT)))],
            "baseline_start": _slot_label(bs), "baseline_end": _slot_label(bs + t.slots),
            "optimized_start": _slot_label(os_), "optimized_end": _slot_label(os_ + t.slots),
            "baseline_slot": bs, "optimized_slot": os_, "slots": t.slots,
            "baseline_cost": round(b_cost, 2), "optimized_cost": round(o_cost, 2), "saving": round(saving, 2),
            "runs_per_month": t.runs_per_month, "monthly_saving": round(saving * t.runs_per_month, 1),
            "habit_learned": t.learned, "moved": bs != os_,
            "shift_hours": round(_cyc_dist_h(bs, os_), 2),
        })
    daily = before["cost"] - after["cost"]
    flex_cost = sum(x["baseline_cost"] for x in out_tasks)
    co2_day = before["co2_kg"] - after["co2_kg"]
    other_day = None
    if _with_monthly:
        # monthly estimate = this day-type's savings x its runs + the other day-type's savings x its runs
        k = 1
        while ((day + timedelta(days=k)).weekday() >= 5) == (day.weekday() >= 5):
            k += 1
        alt = optimize(day + timedelta(days=k), now, forecaster, include, limit_kw, comfort_weight,
                       month_kwh, _with_monthly=False)
        monthly += sum(x["saving"] * x["runs_per_month"] for x in alt["tasks"])
        other_day = {"day": alt["day"], "weekday": alt["weekday"], "daily_saving": alt["savings"]["daily"],
                     "tasks": [{"id": x["id"], "baseline_start": x["baseline_start"],
                                "optimized_start": x["optimized_start"], "saving": x["saving"],
                                "runs_per_month": x["runs_per_month"]} for x in alt["tasks"]]}
        alt_co2 = alt["savings"]["co2_kg_day"]
        alt_daily = alt["savings"]["daily"]
    else:
        alt_co2 = alt_daily = 0.0
    return {
        "day": day.isoformat(), "weekday": day.strftime("%A"), "weekend": day.weekday() >= 5,
        "generated": fmt(now), "slots": [_slot_label(s) for s in range(N)],
        "price": np.round(price, 3).tolist(), "period": period,
        "base_kw": np.round(base, 3).tolist(), "solar_kw": np.round(solar, 3).tolist(),
        "base_source": base_source, "baseline": before, "optimized": after,
        "greedy": {"cost": greedy["cost"], "peak_kw": greedy["peak_kw"], "seconds": greedy_info["seconds"],
                   "matches_milp": greedy_starts == opt_starts},
        "tasks": out_tasks,
        "savings": {
            "daily": round(daily, 2),
            "daily_percent": round(daily / before["cost"] * 100, 1) if before["cost"] > 0 else 0.0,
            "flexible_percent": round(daily / flex_cost * 100, 1) if flex_cost > 0 else 0.0,
            "monthly": round(monthly, 0), "yearly": round(monthly * 12, 0),
            "peak_reduction_kw": round(before["peak_kw"] - after["peak_kw"], 2),
            "co2_kg_day": round(co2_day, 2),
            # CO2 follows the avoided grid imports: scale the money saved by kg-per-rupee of the two days
            "co2_kg_month": round(monthly * (co2_day + alt_co2) / (daily + alt_daily), 1)
            if (daily + alt_daily) > 0 else 0.0,
            "self_consumption_before": before["self_consumption"],
            "self_consumption_after": after["self_consumption"],
        },
        "solver": solver,
        "other_day_type": other_day,
        "params": {"limit_kw": limit_kw, "comfort_weight": w_comfort, "peak_weight": w_peak,
                   "month_kwh": round(month_kwh, 1), "marginal_rate": tariff.marginal_rate(month_kwh),
                   "export_credit": config.TARIFF["export_credit_per_kwh"],
                   "tasks_available": [{"id": a.id, "name": a.name, "icon": a.icon} for a in FLEXIBLE],
                   "tasks_included": [t.id for t in tasks]},
    }
