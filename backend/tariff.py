"""
Electricity billing: telescopic slab tariff, Time-of-Day adjustment, fixed charges,
duty, fuel surcharge and rooftop-solar export credit.

Bill model (per month)
    energy charge  = slab tariff applied to grid import (kWh)       - telescopic: each slab
                                                                       only prices its own units
    ToD adjustment = r_avg x [ sum_peak kWh x (f_peak - 1) + sum_solar kWh x (f_solar - 1) ]
                     where r_avg = energy charge / import kWh
    fixed charge   = sanctioned load (kW) x Rs/kW/month (pro-rated for part months)
    duty, FPPAS    = % of (energy charge + ToD adjustment + fixed charge)
    export credit  = surplus solar kWh x credit rate
"""
from __future__ import annotations

from . import config

T = config.TARIFF


def slab_breakdown(kwh: float) -> tuple[float, list[dict]]:
    """Energy charge for `kwh` units in a month, with the units and amount per slab."""
    remaining = max(0.0, float(kwh))
    lower = 0.0
    total = 0.0
    lines = []
    for upper, rate in T["slabs"]:
        cap = float("inf") if upper is None else upper - lower
        units = min(remaining, cap)
        label = f"{int(lower) + 1}-{upper}" if upper is not None else f"above {int(lower)}"
        amount = units * rate
        # every slab is listed (zero units if not reached) so the bill table is complete
        lines.append({"slab": label, "units": round(float(units), 2), "rate": rate, "amount": round(float(amount), 2)})
        total += amount
        remaining -= units
        lower = upper if upper is not None else lower
    return total, lines


def energy_charge(kwh: float) -> float:
    return slab_breakdown(kwh)[0]


def marginal_rate(kwh_month: float) -> float:
    """Rate of the slab the next unit falls in."""
    lower = 0.0
    for upper, rate in T["slabs"]:
        if upper is None or kwh_month < upper:
            return rate
        lower = upper
    return T["slabs"][-1][1]


def tod_period(hour: float) -> dict:
    """ToD period for a clock hour (float). Returns the period dict (name, label, factor)."""
    if T.get("tod_enabled"):
        for p in T["tod_periods"]:
            if p["start"] <= hour < p["end"]:
                return p
    return {"name": "normal", "label": "Normal hours", "start": None, "end": None, "factor": 1.0}


def tod_factor(hour: float) -> float:
    return tod_period(hour)["factor"]


def surcharge_multiplier() -> float:
    return 1.0 + (T["electricity_duty_pct"] + T["fppas_pct"]) / 100.0


def price_per_kwh(hour: float, month_kwh: float) -> float:
    """Marginal cost of one more grid kWh at this hour, including duty and surcharge."""
    return marginal_rate(month_kwh) * tod_factor(hour) * surcharge_multiplier()


def bill(import_by_period: dict[str, float], export_kwh: float, days_billed: float,
         days_in_month: int, sanctioned_kw: float | None = None, tod: bool | None = None) -> dict:
    """Full bill for a (part) month.

    import_by_period: grid kWh imported in each ToD period, e.g. {'solar': 40, 'normal': 120, 'peak': 60}
    """
    sanctioned_kw = config.SITE["sanctioned_load_kw"] if sanctioned_kw is None else sanctioned_kw
    tod = T.get("tod_enabled", True) if tod is None else tod
    kwh = sum(import_by_period.values())
    energy, slabs = slab_breakdown(kwh)
    r_avg = energy / kwh if kwh > 0 else 0.0
    peak_f = solar_f = 1.0
    for p in T["tod_periods"]:
        if p["name"] == "peak":
            peak_f = p["factor"]
        if p["name"] == "solar":
            solar_f = p["factor"]
    peak_adj = r_avg * import_by_period.get("peak", 0.0) * (peak_f - 1.0) if tod else 0.0
    solar_adj = r_avg * import_by_period.get("solar", 0.0) * (solar_f - 1.0) if tod else 0.0
    fixed = sanctioned_kw * T["fixed_charge_per_kw_month"] * min(1.0, days_billed / days_in_month)
    base = energy + peak_adj + solar_adj + fixed
    duty = base * T["electricity_duty_pct"] / 100.0
    fppas = base * T["fppas_pct"] / 100.0
    credit = export_kwh * T["export_credit_per_kwh"]
    total = max(0.0, base + duty + fppas - credit)
    kwh, export_kwh = float(kwh), float(export_kwh)
    energy, peak_adj, solar_adj, fixed = float(energy), float(peak_adj), float(solar_adj), float(fixed)
    duty, fppas, credit, total = float(duty), float(fppas), float(credit), float(total)
    return {
        "units_imported": round(kwh, 2),
        "units_exported": round(export_kwh, 2),
        "import_by_period": {k: round(float(v), 2) for k, v in import_by_period.items()},
        "slabs": slabs,
        "energy_charge": round(energy, 2),
        "tod_peak_surcharge": round(peak_adj, 2),
        "tod_solar_rebate": round(solar_adj, 2),
        "fixed_charge": round(fixed, 2),
        "electricity_duty": round(duty, 2),
        "fppas": round(fppas, 2),
        "export_credit": round(credit, 2),
        "total": round(total, 2),
        "average_rate": round(total / kwh, 2) if kwh > 0 else 0.0,
        "days_billed": round(days_billed, 2),
        "days_in_month": days_in_month,
        "tod_applied": bool(tod),
    }


def tariff_info() -> dict:
    return {
        "name": T["name"],
        "slabs": [{"upto": u, "rate": r} for u, r in T["slabs"]],
        "fixed_charge_per_kw_month": T["fixed_charge_per_kw_month"],
        "electricity_duty_pct": T["electricity_duty_pct"],
        "fppas_pct": T["fppas_pct"],
        "export_credit_per_kwh": T["export_credit_per_kwh"],
        "tod_enabled": T["tod_enabled"],
        "tod_periods": T["tod_periods"],
        "source": T["source"],
    }
