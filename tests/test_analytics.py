"""Database initialisation and analytics queries."""
import pytest

from backend import analytics, database
from backend.appliances import APPLIANCES


def test_history_created(db_ready):
    stats = database.db_stats()
    assert stats["site_rows"] > 110 * 96
    assert stats["appliance_rows"] == stats["site_rows"] * len(APPLIANCES)


def test_site_load_equals_sum_of_appliances(db_ready):
    rows = database.rows("""SELECT s.ts, s.load_wh, SUM(e.energy_wh) FROM site_readings s
                            JOIN energy_readings e ON e.ts = s.ts GROUP BY s.ts ORDER BY RANDOM() LIMIT 50""")
    for _, load, total in rows:
        assert load == pytest.approx(total, abs=0.2)


def test_import_export_balance(db_ready):
    rows = database.rows("SELECT load_wh, solar_wh, import_wh, export_wh FROM site_readings LIMIT 2000")
    for load, solar, imp, exp in rows:
        assert imp - exp == pytest.approx(load - solar, abs=0.05)
        assert imp >= 0 and exp >= 0 and min(imp, exp) < 0.01


def test_summary_shape(db_ready):
    s = analytics.summary()
    assert set(s) >= {"today", "month", "last_month", "typical_kw_by_hour", "tod_now"}
    assert len(s["typical_kw_by_hour"]) == 24
    assert s["month"]["projected_bill"] >= 0


@pytest.mark.parametrize("key, n", [("24h", 96), ("7d", 168), ("30d", 30)])
def test_series_lengths(db_ready, key, n):
    r = analytics.series(key)
    assert len(r["labels"]) in (n, n - 1, n + 1)
    assert len(r["load"]) == len(r["labels"])


def test_breakdown_shares_add_up(db_ready):
    b = analytics.breakdown("30d")
    assert sum(a["share"] for a in b["appliances"]) == pytest.approx(1.0, abs=0.01)
    assert sum(c["kwh"] for c in b["categories"]) == pytest.approx(b["total_kwh"], rel=0.01)


def test_heatmap_and_profiles(db_ready):
    h = analytics.heatmap(30)
    assert len(h["days"]) >= 29 and h["max"] > 0
    p = analytics.profiles(30)
    assert len(p["weekday"]) == 24 and max(p["solar"]) > 0


def test_bill_history(db_ready):
    bills = analytics.bill_history(6)
    assert 3 <= len(bills) <= 6
    assert all(b["total"] >= 0 for b in bills)
