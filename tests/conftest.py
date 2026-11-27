"""Test set-up: a throw-away database with 120 days of history, built once per test run.

Environment variables are set here, before any backend module is imported, because
backend/config.py reads them at import time.
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="urjasense-test-")
os.environ["URJA_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["URJA_HISTORY_DAYS"] = "120"
os.environ["URJA_TICK_SECONDS"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def db_ready():
    from backend import database
    info = database.initialise(progress=lambda *_: None)
    return info


@pytest.fixture(scope="session")
def forecaster(db_ready):
    from backend.forecasting import Forecaster
    f = Forecaster()
    f.train()
    return f


@pytest.fixture(scope="session")
def anomalies(db_ready):
    from backend.anomaly import AnomalyDetector
    return AnomalyDetector().run()
