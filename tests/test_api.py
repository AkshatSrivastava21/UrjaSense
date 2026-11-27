"""End-to-end API tests through FastAPI's TestClient (starts the real app, live loop included)."""
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(db_ready):
    from backend.main import app
    with TestClient(app) as c:
        deadline = time.time() + 180
        while time.time() < deadline:
            h = c.get("/api/health").json()
            if h["forecaster"] == "ready" and h["detector"] == "ready":
                break
            time.sleep(1)
        yield c


@pytest.mark.parametrize("path", [
    "/api/health", "/api/meta", "/api/summary", "/api/series?range=24h", "/api/series?range=12m",
    "/api/categories?range=30d", "/api/breakdown?range=today", "/api/breakdown?range=30d", "/api/heatmap",
    "/api/profiles", "/api/stats", "/api/forecast", "/api/model", "/api/anomalies", "/api/optimize",
    "/api/recommendations", "/api/bill", "/api/bills", "/api/whatif/basis", "/api/alerts", "/api/devices",
])
def test_get_endpoints(client, path):
    r = client.get(path)
    assert r.status_code == 200, (path, r.text[:300])
    assert r.json() is not None


def test_dashboard_and_assets_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "UrjaSense" in r.text
    for asset in ("/assets/css/app.css", "/assets/js/app.js", "/assets/js/vendor/echarts.min.js",
                  "/assets/fonts/anek-latin.woff2"):
        assert client.get(asset).status_code == 200, asset


def test_bad_parameters_rejected(client):
    assert client.get("/api/series?range=5y").status_code == 422
    assert client.get("/api/bill?month=2026-13x").status_code == 422
    assert client.get("/api/optimize?tasks=,").status_code == 400


def test_ingest_requires_key(client):
    body = {"device_id": "esp32-test", "voltage": 230.1, "current": 1.2, "power": 260.0}
    assert client.post("/api/ingest", json=body).status_code == 401
    assert client.post("/api/ingest", json=body, headers={"X-API-Key": "wrong"}).status_code == 401
    r = client.post("/api/ingest", json=body, headers={"X-API-Key": "urja-demo-key-2026"})
    assert r.status_code == 201
    devs = client.get("/api/devices").json()["devices"]
    assert any(d["device_id"] == "esp32-test" and d["online"] for d in devs)


def test_ingest_validates_values(client):
    bad = {"device_id": "bad id!", "voltage": 999, "current": 1, "power": 10}
    assert client.post("/api/ingest", json=bad, headers={"X-API-Key": "urja-demo-key-2026"}).status_code == 422


def test_fault_injection_raises_live_alert(client):
    assert client.post("/api/simulate/fault", json={"kind": "nonsense"}).status_code == 400
    assert client.post("/api/simulate/fault", json={"kind": "voltage_sag"}).status_code == 200
    with client.websocket_connect("/ws/live") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        seen_alert, ticks = False, 0
        deadline = time.time() + 20
        while time.time() < deadline and not seen_alert:
            msg = ws.receive_json()
            if msg["type"] == "tick":
                ticks += 1
                assert msg["load_w"] >= 0 and "apps" in msg and "today" in msg
            elif msg["type"] == "alert" and msg["rule"] == "voltage":
                seen_alert = True
        assert ticks >= 1 and seen_alert
    client.post("/api/simulate/clear")
    alerts = client.get("/api/alerts").json()["alerts"]
    assert alerts and alerts[0]["severity"] in ("critical", "warning")
    assert client.post(f"/api/alerts/{alerts[0]['id']}/ack").status_code == 200
    assert client.post("/api/alerts/99999999/ack").status_code == 404


def test_csv_exports(client):
    r = client.get("/api/export/readings.csv?days=1")
    assert r.status_code == 200 and r.text.startswith("timestamp_ist,load_wh")
    r = client.get("/api/export/daily.csv?days=30")
    assert r.status_code == 200 and r.text.count("\n") >= 29


def test_optimizer_parameters(client):
    r = client.get("/api/optimize?tasks=water_pump,ev_charger&limit_kw=4&comfort=1").json()
    assert {t["id"] for t in r["tasks"]} == {"water_pump", "ev_charger"}
    assert r["params"]["limit_kw"] == 4
