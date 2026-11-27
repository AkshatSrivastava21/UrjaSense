"""What-if lab: the browser (JavaScript) and Python implementations must agree."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend import whatif

JS = Path(__file__).resolve().parent.parent / "frontend" / "assets" / "js" / "whatif.js"
SCENARIOS = [
    {},
    {"ac_delta": 2},
    {"bldc": True, "standby_cut": 0.8},
    {"shift": 0.6, "solar_kwp": 5},
    {"solar_kwp": 0, "tod": False},
    {"ac_delta": 4, "shift": 1.0, "standby_cut": 1.0, "bldc": True, "solar_kwp": 8},
]


@pytest.fixture(scope="module")
def basis(db_ready):
    return whatif.basis()


def test_basis_has_months(basis):
    assert 3 <= len(basis["months"]) <= 12
    assert all(len(v) == 24 for m in basis["months"] for v in m["apps"].values())


def test_savings_move_in_the_right_direction(basis):
    base = whatif.compute(basis, {})["annual"]
    warmer = whatif.compute(basis, {"ac_delta": 2})["annual"]
    more_solar = whatif.compute(basis, {"solar_kwp": 6})["annual"]
    assert warmer["bill"] <= base["bill"]
    assert more_solar["import_kwh"] < base["import_kwh"]


def test_subsidy_rules():
    assert whatif.subsidy(1) == 30000
    assert whatif.subsidy(2) == 60000
    assert whatif.subsidy(3) == 78000
    assert whatif.subsidy(10) == 78000


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_javascript_matches_python(basis, tmp_path):
    (tmp_path / "basis.json").write_text(json.dumps(basis))
    script = f"""
      const W = require({json.dumps(str(JS))});
      const b = require({json.dumps(str(tmp_path / 'basis.json'))});
      const out = {json.dumps(SCENARIOS)}.map(p => W.compute(b, p).annual);
      console.log(JSON.stringify(out));
    """
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    js = json.loads(res.stdout)
    for p, j in zip(SCENARIOS, js):
        py = whatif.compute(basis, p)["annual"]
        assert j["bill"] == pytest.approx(py["bill"], abs=0.5), p
        assert j["import_kwh"] == pytest.approx(py["import_kwh"], abs=0.2), p
        assert j["co2_kg"] == pytest.approx(py["co2_kg"], abs=1), p
