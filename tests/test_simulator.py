"""The simulator must be reproducible and physically sensible."""
from datetime import date, timedelta

import numpy as np

from backend import weather
from backend.appliances import APPLIANCES, INDEX
from backend.simulator import generate_day, plan_injected_events, sessions_for_day


def test_same_day_is_reproducible():
    a = generate_day(date(2026, 6, 15))
    b = generate_day(date(2026, 6, 15))
    assert np.array_equal(a.app_wh, b.app_wh)
    assert np.array_equal(a.solar_wh, b.solar_wh)


def test_sessions_reproducible():
    app = APPLIANCES[INDEX["tv"]]
    assert sessions_for_day(app, date(2026, 3, 3)) == sessions_for_day(app, date(2026, 3, 3))


def test_daily_energy_in_realistic_range():
    for d in (date(2026, 1, 10), date(2026, 6, 10), date(2026, 10, 10)):
        kwh = generate_day(d).load_wh.sum() / 1000
        assert 3 < kwh < 40, (d, kwh)


def test_ac_is_a_summer_appliance_and_geyser_a_winter_one():
    ac, gy = INDEX["ac_bedroom"], INDEX["geyser"]
    june = sum(generate_day(date(2026, 6, d)).app_wh[ac].sum() for d in range(1, 11))
    jan = sum(generate_day(date(2026, 1, d)).app_wh[ac].sum() for d in range(1, 11))
    assert june > 10 * jan
    gjan = sum(generate_day(date(2026, 1, d)).app_wh[gy].sum() for d in range(1, 11))
    gjun = sum(generate_day(date(2026, 6, d)).app_wh[gy].sum() for d in range(1, 11))
    assert gjan > 5 * max(gjun, 1)


def test_solar_profile_and_annual_yield():
    d = generate_day(date(2026, 4, 12))
    assert d.solar_wh[:20].sum() == 0          # before 05:00
    assert d.solar_wh[44:52].sum() > 0         # around noon
    total = sum(weather.day_solar_kw(date(2026, 1, 1) + timedelta(days=i)).sum() * 0.25 for i in range(365))
    per_kwp = total / 3.0
    assert 1250 < per_kwp < 1650               # Delhi NCR rooftop PV: roughly 1,400-1,550 kWh/kWp/yr


def test_temperature_climatology():
    assert weather.day_weather(date(2026, 5, 20)).tmax > weather.day_weather(date(2026, 1, 15)).tmax + 10
    t = weather.temp_at
    from datetime import datetime
    assert t(datetime(2026, 5, 20, 15)) > t(datetime(2026, 5, 20, 6))


def test_power_quality_values():
    d = generate_day(date(2026, 7, 7))
    assert (d.voltage > 200).all() and (d.voltage < 245).all()
    assert (d.pf > 0.6).all() and (d.pf <= 1.0).all()


def test_injected_events_planned_for_a_full_year():
    events = plan_injected_events(date(2025, 11, 27), date(2026, 11, 26))
    kinds = {e.kind for e in events}
    assert len(events) >= 8
    assert {"ac_left_on", "fridge_fault", "voltage_sag", "pump_dry_run", "vampire_load"} <= kinds
