"""Billing must match a hand calculation of the UPPCL LMV-1 telescopic slab tariff."""
import pytest

from backend import tariff


@pytest.mark.parametrize("kwh, expected", [
    (0, 0.0),
    (100, 100 * 5.50),
    (150, 150 * 5.50),
    (200, 150 * 5.50 + 50 * 6.00),
    (350, 150 * 5.50 + 150 * 6.00 + 50 * 6.50),
    (600, 150 * 5.50 + 150 * 6.00 + 300 * 6.50),
])
def test_slab_energy_charge(kwh, expected):
    assert tariff.energy_charge(kwh) == pytest.approx(expected)


def test_slab_lines_cover_all_units():
    total, lines = tariff.slab_breakdown(420)
    assert sum(l["units"] for l in lines) == pytest.approx(420)
    assert sum(l["amount"] for l in lines) == pytest.approx(total)
    assert len(lines) == 3


@pytest.mark.parametrize("kwh, rate", [(0, 5.5), (149.9, 5.5), (150, 6.0), (299, 6.0), (300, 6.5), (501, 6.5), (5000, 6.5)])
def test_marginal_rate(kwh, rate):
    assert tariff.marginal_rate(kwh) == rate


@pytest.mark.parametrize("hour, factor", [(3, 1.0), (9.0, 0.8), (12.5, 0.8), (16.99, 0.8), (17.0, 1.0),
                                          (18.0, 1.1), (21.9, 1.1), (22.0, 1.0)])
def test_tod_factor(hour, factor):
    assert tariff.tod_factor(hour) == factor


def test_bill_flat_month():
    b = tariff.bill({"normal": 200.0}, 0.0, 30, 30, sanctioned_kw=5)
    energy, fixed = 1125.0, 5 * 110.0
    duty = (energy + fixed) * 0.05
    assert b["energy_charge"] == pytest.approx(energy)
    assert b["fixed_charge"] == pytest.approx(fixed)
    assert b["electricity_duty"] == pytest.approx(duty, abs=0.01)
    assert b["total"] == pytest.approx(energy + fixed + duty, abs=0.01)


def test_bill_tod_surcharge_and_rebate():
    b = tariff.bill({"peak": 100.0, "normal": 100.0, "solar": 0.0}, 0.0, 30, 30, sanctioned_kw=5)
    r_avg = 1125.0 / 200
    assert b["tod_peak_surcharge"] == pytest.approx(r_avg * 100 * 0.10, abs=0.01)
    s = tariff.bill({"solar": 100.0, "normal": 100.0}, 0.0, 30, 30, sanctioned_kw=5)
    assert s["tod_solar_rebate"] == pytest.approx(-r_avg * 100 * 0.20, abs=0.01)
    flat = tariff.bill({"peak": 100.0, "normal": 100.0}, 0.0, 30, 30, sanctioned_kw=5, tod=False)
    assert flat["tod_peak_surcharge"] == 0 and flat["total"] < b["total"]


def test_export_credit_and_floor():
    b = tariff.bill({"normal": 100.0}, 50.0, 30, 30, sanctioned_kw=5)
    assert b["export_credit"] == pytest.approx(100.0)
    big = tariff.bill({"normal": 10.0}, 5000.0, 30, 30, sanctioned_kw=5)
    assert big["total"] == 0.0


def test_fixed_charge_is_prorated():
    half = tariff.bill({"normal": 50.0}, 0.0, 15, 30, sanctioned_kw=5)
    assert half["fixed_charge"] == pytest.approx(275.0)
