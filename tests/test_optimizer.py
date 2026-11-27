"""The schedule optimizer must respect every constraint and never cost more than doing nothing."""
import pytest

from backend import optimizer
from backend.optimizer import N, allowed_starts


def test_allowed_starts_simple_window():
    s = allowed_starts((7.0, 22.0), 6)
    assert s[0] == 28 and s[-1] == 88 - 6


def test_allowed_starts_wrapping_window():
    s = allowed_starts((18.0, 7.0), 4)          # 18:00 to 07:00 next morning
    assert 72 in s and 0 in s and (28 - 4) in s
    assert 40 not in s


def test_allowed_starts_full_day():
    assert len(allowed_starts((8.0, 8.0), 14)) == N - 14 + 1


@pytest.fixture(scope="module")
def result(forecaster):
    return optimizer.optimize(forecaster=forecaster)


def test_optimized_never_costs_more(result):
    assert result["optimized"]["cost"] <= result["baseline"]["cost"] + 1e-6
    assert result["savings"]["daily"] >= 0


def test_milp_at_least_as_good_as_greedy(result):
    assert result["optimized"]["cost"] <= result["greedy"]["cost"] + 1e-6
    assert result["solver"]["status"] == "optimal"


def test_tasks_inside_windows(result):
    for t in result["tasks"]:
        window = tuple(float(x[:2]) + float(x[3:]) / 60 for x in t["window"])
        assert t["optimized_slot"] in allowed_starts(window, t["slots"])


def test_energy_is_conserved(result):
    total_task_kwh = sum(t["energy_kwh"] for t in result["tasks"])
    shift_b = sum(l - b for l, b in zip(result["baseline"]["load_kw"], result["base_kw"])) * 0.25
    shift_a = sum(l - b for l, b in zip(result["optimized"]["load_kw"], result["base_kw"])) * 0.25
    assert shift_b == pytest.approx(total_task_kwh, abs=0.05)
    assert shift_a == pytest.approx(total_task_kwh, abs=0.05)


def test_import_cap_respected_when_feasible(forecaster):
    r = optimizer.optimize(forecaster=forecaster, limit_kw=2.5)
    assert r["optimized"]["overload_slots"] <= r["baseline"]["overload_slots"]


def test_high_comfort_weight_keeps_usual_times(forecaster):
    r = optimizer.optimize(forecaster=forecaster, comfort_weight=50)
    assert not any(t["moved"] for t in r["tasks"])


def test_subset_of_tasks(forecaster):
    r = optimizer.optimize(forecaster=forecaster, include=["water_pump"])
    assert [t["id"] for t in r["tasks"]] == ["water_pump"]
    with pytest.raises(ValueError):
        optimizer.optimize(forecaster=forecaster, include=[])
