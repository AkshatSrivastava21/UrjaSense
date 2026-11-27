"""
Machine-learning load forecasting.

Target: household consumption (kWh) in each hour, forecast up to 48 hours ahead.

Features use only information available when the forecast is made: calendar (hour,
weekday, season), the weather forecast for that hour, and consumption lagged by 24 h,
48 h and 168 h (one week). Lags of at least 24 h let the first day be forecast in one
shot; the second day re-uses the first day's predictions (recursive day-ahead).

Five models are trained on everything except the last 14 days and compared on those
14 held-out days:
    Seasonal naive (same hour last week)  - the baseline any model must beat
    Ridge regression                      - linear model with one-hot hour/weekday
    Random forest                         - bagged decision trees
    Multi-layer perceptron                - small neural network
    Histogram gradient boosting           - boosted trees (LightGBM-style)
The model with the lowest MAE is selected automatically and refitted on all data.
An 80 % prediction interval comes from two quantile gradient-boosting models (10th and
90th percentiles); its coverage on the test window is reported.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.inspection import permutation_importance
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from . import config, weather
from .database import rows
from .timeutil import floor_hour, fmt, now_ist

FEATURES = ["hour", "dow", "is_weekend", "month", "hour_sin", "hour_cos", "doy_sin", "doy_cos",
            "temp", "temp_max", "temp_min", "lag_24", "lag_48", "lag_168", "mean_24", "same_hour_7d"]
FRIENDLY = {
    "hour": "Hour of day", "dow": "Day of week", "is_weekend": "Weekend", "month": "Month",
    "hour_sin": "Hour (cyclic sin)", "hour_cos": "Hour (cyclic cos)",
    "doy_sin": "Season (cyclic sin)", "doy_cos": "Season (cyclic cos)",
    "temp": "Outdoor temperature", "temp_max": "Day's max temperature", "temp_min": "Day's min temperature",
    "lag_24": "Same hour yesterday", "lag_48": "Same hour 2 days ago", "lag_168": "Same hour last week",
    "mean_24": "Average of the previous day", "same_hour_7d": "Same-hour average, last 7 days",
}
TEST_DAYS = 14


def _metrics(y: np.ndarray, p: np.ndarray, index: pd.DatetimeIndex | None = None) -> dict:
    """MAE/RMSE in kWh per hour, WAPE (sum|error| / sum actual, robust where hourly use is
    near zero, unlike MAPE), R2, and the error of the predicted *daily totals*."""
    out = {
        "mae": float(mean_absolute_error(y, p)),
        "rmse": float(np.sqrt(mean_squared_error(y, p))),
        "wape": float(np.sum(np.abs(y - p)) / max(np.sum(np.abs(y)), 1e-9) * 100),
        "r2": float(r2_score(y, p)),
    }
    if index is not None:
        days = pd.Series(y, index=index).groupby(index.date).sum()
        pdays = pd.Series(p, index=index).groupby(index.date).sum()
        full = days.index[pd.Series(index.date).value_counts().reindex(days.index).values == 24]
        if len(full):
            out["daily_wape"] = float(np.sum(np.abs(days[full] - pdays[full])) / np.sum(days[full]) * 100)
            out["daily_mae"] = float(np.mean(np.abs(days[full] - pdays[full])))
    return out


class Forecaster:
    def __init__(self) -> None:
        self.status = "not trained"
        self.ready = False
        self.lock = threading.Lock()
        self.models: dict = {}
        self.selected_name: str | None = None
        self.leaderboard: list[dict] = []
        self.importance: list[dict] = []
        self.info: dict = {}
        self._cache: tuple[str, dict] | None = None
        self.test_frame: dict = {}

    # ------------------------------------------------------------------ data
    @staticmethod
    def hourly_frame(until: datetime | None = None) -> pd.DataFrame:
        until = until or floor_hour(now_ist())
        data = rows("""SELECT substr(ts, 1, 13) h, SUM(load_wh) / 1000.0, AVG(temp_c), SUM(solar_wh) / 1000.0,
                              SUM(import_wh) / 1000.0, SUM(export_wh) / 1000.0, COUNT(*)
                       FROM site_readings WHERE ts < ? GROUP BY h ORDER BY h""", (fmt(until),))
        df = pd.DataFrame(data, columns=["h", "load", "temp", "solar", "import", "export", "n"])
        df = df[df["n"] == 60 // config.SLOT_MINUTES]
        df.index = pd.to_datetime(df["h"] + ":00:00")
        df = df.drop(columns=["h", "n"])
        full = pd.date_range(df.index.min(), df.index.max(), freq="h")
        return df.reindex(full).interpolate(limit=3).ffill().bfill()

    @staticmethod
    def _calendar(idx: pd.DatetimeIndex) -> pd.DataFrame:
        f = pd.DataFrame(index=idx)
        f["hour"] = idx.hour
        f["dow"] = idx.day_of_week
        f["is_weekend"] = (idx.day_of_week >= 5).astype(int)
        f["month"] = idx.month
        f["hour_sin"] = np.sin(2 * np.pi * idx.hour / 24)
        f["hour_cos"] = np.cos(2 * np.pi * idx.hour / 24)
        doy = idx.day_of_year
        f["doy_sin"] = np.sin(2 * np.pi * doy / 365.25)
        f["doy_cos"] = np.cos(2 * np.pi * doy / 365.25)
        return f

    @classmethod
    def features(cls, load: pd.Series, temp: pd.Series) -> pd.DataFrame:
        f = cls._calendar(load.index)
        f["temp"] = temp.values
        daily_max = temp.groupby(temp.index.date).transform("max")
        daily_min = temp.groupby(temp.index.date).transform("min")
        f["temp_max"] = daily_max.values
        f["temp_min"] = daily_min.values
        f["lag_24"] = load.shift(24)
        f["lag_48"] = load.shift(48)
        f["lag_168"] = load.shift(168)
        f["mean_24"] = load.shift(24).rolling(24).mean()
        f["same_hour_7d"] = sum(load.shift(24 * k) for k in range(1, 8)) / 7.0
        return f[FEATURES]

    # ------------------------------------------------------------------ training
    @staticmethod
    def _candidates() -> dict:
        onehot = ColumnTransformer([
            ("cat", OneHotEncoder(handle_unknown="ignore"), ["hour", "dow", "month"]),
            ("num", StandardScaler(), [c for c in FEATURES if c not in ("hour", "dow", "month")]),
        ])
        return {
            "Ridge regression": Pipeline([("prep", onehot), ("model", Ridge(alpha=1.0))]),
            "Random forest": RandomForestRegressor(n_estimators=150, min_samples_leaf=2, max_features=0.6,
                                                   n_jobs=1, random_state=42),
            "Neural network (MLP)": Pipeline([("scale", StandardScaler()), ("model", MLPRegressor(
                hidden_layer_sizes=(64, 32), alpha=1e-3, learning_rate_init=3e-3, max_iter=500,
                early_stopping=True, n_iter_no_change=20, random_state=42))]),
            "Gradient boosting": HistGradientBoostingRegressor(
                max_iter=400, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=20,
                l2_regularization=0.1, random_state=42),
        }

    @staticmethod
    def _cqr_margin(y: np.ndarray, lo: np.ndarray, hi: np.ndarray, alpha: float = 0.20) -> float:
        scores = np.maximum(lo - y, y - hi)
        n = len(scores)
        level = min(1.0, np.ceil((n + 1) * (1 - alpha)) / n)
        return float(max(0.0, np.quantile(scores, level, method="higher")))

    @staticmethod
    def _quantile(q: float) -> HistGradientBoostingRegressor:
        return HistGradientBoostingRegressor(loss="quantile", quantile=q, max_iter=300, learning_rate=0.05,
                                             max_leaf_nodes=31, min_samples_leaf=20, random_state=42)

    def train(self) -> dict:
        with self.lock:
            self.status = "training"
        t0 = time.perf_counter()
        df = self.hourly_frame()
        X = self.features(df["load"], df["temp"])
        y = df["load"]
        ok = X.notna().all(axis=1)
        X, y = X[ok], y[ok]
        split = X.index.max() - pd.Timedelta(days=TEST_DAYS)
        tr, te = X.index <= split, X.index > split
        X_tr, y_tr, X_te, y_te = X[tr], y[tr].values, X[te], y[te].values

        board = []
        naive = X_te["lag_168"].values
        board.append({"model": "Seasonal naive (last week)", **_metrics(y_te, naive, X_te.index),
                      "train_seconds": 0.0})
        fitted = {}
        preds = {"Seasonal naive (last week)": naive}
        for name, model in self._candidates().items():
            t = time.perf_counter()
            model.fit(X_tr, y_tr)
            p = np.clip(model.predict(X_te), 0, None)
            board.append({"model": name, **_metrics(y_te, p, X_te.index),
                          "train_seconds": round(time.perf_counter() - t, 2)})
            fitted[name] = model
            preds[name] = p
        board.sort(key=lambda r: r["mae"])
        best = next(r["model"] for r in board if r["model"] in fitted)
        for r in board:
            r["selected"] = r["model"] == best
            for k in ("mae", "rmse", "r2", "daily_mae"):
                if k in r:
                    r[k] = round(r[k], 4)
            for k in ("wape", "daily_wape"):
                if k in r:
                    r[k] = round(r[k], 2)
        naive_mae = next(r["mae"] for r in board if r["model"].startswith("Seasonal"))
        best_mae = next(r["mae"] for r in board if r["selected"])

        # 80 % interval: quantile gradient boosting, then conformal calibration (CQR,
        # Romano et al. 2019). First half of the held-out window calibrates the widening
        # margin, second half measures the coverage actually achieved.
        q10, q90 = self._quantile(0.10), self._quantile(0.90)
        q10.fit(X_tr, y_tr)
        q90.fit(X_tr, y_tr)
        lo_raw = np.clip(q10.predict(X_te), 0, None)
        hi_raw = np.clip(q90.predict(X_te), 0, None)
        lo_raw, hi_raw = np.minimum(lo_raw, hi_raw), np.maximum(lo_raw, hi_raw)
        half = len(y_te) // 2
        cal, ev = slice(0, half), slice(half, None)
        margin_eval = self._cqr_margin(y_te[cal], lo_raw[cal], hi_raw[cal])
        cov_raw = float(np.mean((y_te[ev] >= lo_raw[ev]) & (y_te[ev] <= hi_raw[ev])))
        lo_ev, hi_ev = np.clip(lo_raw - margin_eval, 0, None), hi_raw + margin_eval
        coverage = float(np.mean((y_te[ev] >= lo_ev[ev]) & (y_te[ev] <= hi_ev[ev])))
        # production margin: the larger of the calibration-half and full-window margins
        margin = max(margin_eval, self._cqr_margin(y_te, lo_raw, hi_raw))
        lo, hi = np.clip(lo_raw - margin, 0, None), hi_raw + margin

        imp = permutation_importance(fitted[best], X_te, y_te, n_repeats=5, random_state=0,
                                     scoring="neg_mean_absolute_error")
        vals = np.clip(imp.importances_mean, 0, None)
        total = vals.sum() or 1.0
        importance = sorted([{"feature": f, "label": FRIENDLY[f], "importance": round(float(v / total), 4)}
                             for f, v in zip(FEATURES, vals)], key=lambda r: -r["importance"])

        test_frame = {"ts": [fmt(t) for t in X_te.index], "actual": [round(float(v), 3) for v in y_te],
                      "predicted": [round(float(v), 3) for v in preds[best]],
                      "p10": [round(float(v), 3) for v in lo], "p90": [round(float(v), 3) for v in hi]}

        # refit the selected model and the interval models on all data for production use
        final = self._candidates()[best]
        final.fit(X, y.values)
        f10, f90 = self._quantile(0.10), self._quantile(0.90)
        f10.fit(X, y.values)
        f90.fit(X, y.values)

        info = {
            "trained_at": fmt(now_ist()), "train_rows": int(tr.sum()), "test_rows": int(te.sum()),
            "all_rows": int(len(X)), "features": len(FEATURES), "test_days": TEST_DAYS,
            "train_period": [fmt(X.index[tr].min()), fmt(X.index[tr].max())],
            "test_period": [fmt(X.index[te].min()), fmt(X.index[te].max())],
            "selected_model": best, "interval_coverage": round(coverage, 3), "interval_nominal": 0.80,
            "interval_coverage_uncalibrated": round(cov_raw, 3), "conformal_margin_kwh": round(margin, 3),
            "daily_mae_kwh": next((r.get("daily_mae") for r in board if r["selected"]), None),
            "improvement_vs_naive": round(1 - best_mae / naive_mae, 3) if naive_mae else None,
            "seconds": round(time.perf_counter() - t0, 1),
        }
        with self.lock:
            self.models = {"point": final, "p10": f10, "p90": f90, "margin": margin}
            self.selected_name = best
            self.leaderboard = board
            self.importance = importance
            self.info = info
            self.test_frame = test_frame
            self._cache = None
            self.ready = True
            self.status = "ready"
        return info

    # ------------------------------------------------------------------ inference
    def forecast(self, now: datetime | None = None, hours: int = 48) -> dict:
        if not self.ready:
            return {"ready": False, "status": self.status}
        now = now or now_ist()
        h0 = floor_hour(now)
        key = f"{fmt(h0)}|{hours}|{self.info.get('trained_at')}"
        if self._cache and self._cache[0] == key:
            return self._cache[1]
        hist = self.hourly_frame(until=h0)
        future = pd.date_range(h0, periods=hours, freq="h")
        # one continuous hourly index (lags are positional shifts, so there must be no gaps)
        full = pd.date_range(hist.index.min(), future[-1], freq="h")
        past = full < h0
        load = hist["load"].reindex(full)
        load[past] = load[past].interpolate().ffill().bfill()
        temp_future = pd.Series([weather.forecast_temp(t.to_pydatetime()) for t in future], index=future)
        temp = hist["temp"].reindex(full)
        temp[past] = temp[past].interpolate().ffill().bfill()
        temp[~past] = temp_future.values
        out = {"p50": {}, "p10": {}, "p90": {}}
        with self.lock:
            models = dict(self.models)
        for day in range(0, hours, 24):
            block = future[day:day + 24]
            X = self.features(load, temp).loc[block]
            p50 = np.clip(models["point"].predict(X), 0, None)
            lo = np.clip(models["p10"].predict(X) - models["margin"], 0, None)
            hi = np.clip(models["p90"].predict(X) + models["margin"], 0, None)
            lo, hi = np.minimum(lo, p50), np.maximum(hi, p50)
            load.loc[block] = p50
            for t, a, b, c in zip(block, p50, lo, hi):
                out["p50"][t], out["p10"][t], out["p90"][t] = a, b, c
        sol = self.solar_forecast(future)
        result = {
            "ready": True, "model": self.selected_name, "issued": fmt(now),
            "hours": [fmt(t) for t in future],
            "p50": [round(float(out["p50"][t]), 3) for t in future],
            "p10": [round(float(out["p10"][t]), 3) for t in future],
            "p90": [round(float(out["p90"][t]), 3) for t in future],
            "temp": [round(float(temp_future[t]), 1) for t in future],
            "solar": [round(float(sol[t]), 3) for t in future],
        }
        p50 = np.array(result["p50"])
        next24 = p50[:24]
        result["next24_kwh"] = round(float(next24.sum()), 2)
        result["next24_p10"] = round(float(np.sum(result["p10"][:24])), 2)
        result["next24_p90"] = round(float(np.sum(result["p90"][:24])), 2)
        k = int(np.argmax(next24))
        result["next24_peak_hour"] = result["hours"][k]
        result["next24_peak_kwh"] = round(float(next24[k]), 3)
        self._cache = (key, result)
        return result

    @staticmethod
    def solar_forecast(hours: pd.DatetimeIndex) -> pd.Series:
        """Hourly PV forecast: clear-sky model x expected clearness (persistence blended with climatology)."""
        out = {}
        today = now_ist().date()
        for d in sorted({t.date() for t in hours}):
            if d <= today:
                clr = weather.day_weather(d).clearness
            else:
                clr = 0.5 * weather.expected_clearness(d) + 0.5 * weather.day_weather(today).clearness
            kw = weather.day_solar_kw(d, clearness=clr)
            per_hour = kw.reshape(24, -1).mean(axis=1)    # kWh in each hour
            for h in range(24):
                out[pd.Timestamp(datetime(d.year, d.month, d.day, h))] = per_hour[h]
        return pd.Series(out).reindex(hours).fillna(0.0)

    def day_profile(self, day: datetime) -> np.ndarray | None:
        """Hourly load forecast (kWh) for a calendar day inside the forecast horizon."""
        fc = self.forecast(hours=48)
        if not fc.get("ready"):
            return None
        want = [fmt(day + timedelta(hours=h)) for h in range(24)]
        lookup = dict(zip(fc["hours"], fc["p50"]))
        if not all(w in lookup for w in want):
            return None
        return np.array([lookup[w] for w in want])

    def describe(self) -> dict:
        with self.lock:
            return {"ready": self.ready, "status": self.status, "info": self.info,
                    "leaderboard": self.leaderboard, "importance": self.importance,
                    "test": self.test_frame}
