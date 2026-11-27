"""Forecasting and anomaly detection quality gates."""


def test_models_beat_the_naive_baseline(forecaster):
    board = forecaster.leaderboard
    naive = next(r for r in board if r["model"].startswith("Seasonal"))
    best = next(r for r in board if r["selected"])
    assert best["mae"] < naive["mae"]
    assert forecaster.info["improvement_vs_naive"] > 0.10


def test_interval_is_calibrated(forecaster):
    assert forecaster.info["interval_coverage"] >= 0.70


def test_forecast_output(forecaster):
    fc = forecaster.forecast(hours=48)
    assert fc["ready"] and len(fc["hours"]) == 48
    for lo, mid, hi in zip(fc["p10"], fc["p50"], fc["p90"]):
        assert 0 <= lo <= mid <= hi
    assert 2 < fc["next24_kwh"] < 60


def test_feature_importance_sums_to_one(forecaster):
    assert abs(sum(r["importance"] for r in forecaster.importance) - 1.0) < 0.01


def test_anomaly_detector_finds_planted_faults(anomalies):
    ev = anomalies["evaluation"]
    assert ev["available"]
    assert ev["recall"] >= 0.75, ev
    assert anomalies["summary"]["count"] >= ev["detected"]


def test_incidents_are_complete(anomalies):
    for inc in anomalies["incidents"]:
        assert inc["severity"] in ("critical", "serious", "warning")
        assert inc["title"] and inc["action"] and inc["detectors"]
