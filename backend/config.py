"""
UrjaSense configuration.

Every tunable assumption lives in this one file so the system can be adapted to
another home, city or tariff without touching any algorithm. Numbers that come
from outside sources say where they come from.

Environment variables (all optional):
    URJA_PORT           web server port (default 8000)
    URJA_HOST           bind address (default 0.0.0.0 so an ESP32 on your Wi-Fi can reach it)
    URJA_API_KEY        key that hardware nodes send in the X-API-Key header
    URJA_DB_PATH        SQLite file (default data/urjasense.db)
    URJA_HISTORY_DAYS   days of history generated on first run (default 365)
    URJA_SEED           random seed for the simulator (default 2027)
    URJA_TICK_SECONDS   live update interval in seconds (default 2)
"""
from __future__ import annotations

import os
from pathlib import Path

# --------------------------------------------------------------------------- paths
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("URJA_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.environ.get("URJA_DB_PATH", str(DATA_DIR / "urjasense.db")))
FRONTEND_DIR = BASE_DIR / "frontend"

# --------------------------------------------------------------------------- server
HOST = os.environ.get("URJA_HOST", "0.0.0.0")
PORT = int(os.environ.get("URJA_PORT", "8000"))
API_KEY = os.environ.get("URJA_API_KEY", "urja-demo-key-2026")
APP_NAME = "UrjaSense"
APP_TAGLINE = "Smart Energy Consumption Monitoring and Optimization System"
APP_VERSION = "1.0.0"

# --------------------------------------------------------------------------- simulation
HISTORY_DAYS = int(os.environ.get("URJA_HISTORY_DAYS", "365"))
RANDOM_SEED = int(os.environ.get("URJA_SEED", "2027"))
TICK_SECONDS = float(os.environ.get("URJA_TICK_SECONDS", "2"))
SLOT_MINUTES = 15                      # smart-meter interval (BIS/CEA smart meters log 15-min blocks)
SLOTS_PER_DAY = 24 * 60 // SLOT_MINUTES
UTC_OFFSET_MINUTES = 330               # India Standard Time (UTC+05:30, no daylight saving)
LIVE_BUFFER_SECONDS = 600              # how much live history a new browser tab receives

# --------------------------------------------------------------------------- the site
SITE = {
    "name": "Smart Home, Greater Noida",
    "city": "Greater Noida, Uttar Pradesh",
    "latitude": 28.47,
    "longitude": 77.50,
    "sanctioned_load_kw": 5.0,          # typical for a 3-BHK with two ACs
    "solar_kwp": 3.0,                   # rooftop PV (PM Surya Ghar sized: 2-3 kW for 150-300 units/month)
    "solar_performance_ratio": 0.78,    # inverter, wiring, soiling and heat losses
    "nominal_voltage": 230.0,
    "occupants": 4,
}

# --------------------------------------------------------------------------- tariff
# UPERC LMV-1 Domestic, "other metered domestic" consumers (urban). Tariff payable as set in
# the FY 2024-25 tariff order (corrigendum of 11 Oct 2024): Rs 5.50 up to 150 units, Rs 6.00
# for 151-300 and Rs 6.50 above 300, fixed charge Rs 110/kW/month. UPERC kept these tariffs
# unchanged for FY 2025-26 and FY 2026-27. Greater Noida itself is supplied by NPCL, whose
# UPERC-approved rates differ - check your latest bill and edit if yours differ.
TARIFF = {
    "name": "UPPCL LMV-1 Domestic (urban, metered)",
    "currency": "INR",
    "fixed_charge_per_kw_month": 110.0,
    # (upper limit of slab in kWh per month, rate in Rs/kWh); None = no upper limit
    "slabs": [(150, 5.50), (300, 6.00), (None, 6.50)],
    "electricity_duty_pct": 5.0,        # assumption - set to the duty shown on your bill
    "fppas_pct": 0.0,                   # fuel & power purchase surcharge; varies monthly (10% in June 2026)
    "export_credit_per_kwh": 2.00,      # assumption - credit for surplus rooftop solar sent to the grid
    # Time-of-Day tariff per the Electricity (Rights of Consumers) Amendment Rules, 2023:
    # solar-hours tariff 20% below normal, peak-hours tariff at least 1.10x normal for
    # non-C&I consumers, peak duration not longer than the 8 solar hours.
    "tod_enabled": True,
    "tod_periods": [
        {"name": "solar", "label": "Solar hours", "start": 9.0, "end": 17.0, "factor": 0.80},
        {"name": "peak", "label": "Peak hours", "start": 18.0, "end": 22.0, "factor": 1.10},
    ],
    "source": "UPERC tariff order FY 2024-25 (unchanged for FY 2025-26 and FY 2026-27); ToD per Electricity (Rights of Consumers) Amendment Rules, 2023",
}

# --------------------------------------------------------------------------- carbon
# CEA CO2 Baseline Database for the Indian Power Sector, Version 20.0 (Dec 2024):
# weighted average emission factor adjusted for renewables, FY 2023-24 = 0.727 tCO2/MWh.
GRID_EMISSION_FACTOR = 0.727           # kg CO2 per kWh imported from the grid
EMISSION_SOURCE = "CEA CO2 Baseline Database v20.0, FY 2023-24 weighted average (RE-adjusted)"
KG_CO2_PER_TREE_YEAR = 22.0            # commonly used estimate for one mature tree

# --------------------------------------------------------------------------- savings assumptions
AC_SAVING_PER_DEGREE = 0.06            # BEE: each 1 degC higher AC setting saves about 6% electricity
BLDC_FAN_WATTS = 32.0                  # BLDC ceiling fans draw ~28-35 W vs ~72 W conventional
STANDBY_CUT_FRACTION = 0.80            # share of standby energy removed by auto-cutoff smart plugs
SOLAR_COST_PER_KWP = 58_000.0          # Rs; a 3 kW rooftop system costs ~Rs 1.5-2 lakh (2026)
SOLAR_SUBSIDY = {"per_kw_first_2": 30_000.0, "per_kw_third": 18_000.0, "cap": 78_000.0}  # PM Surya Ghar

# --------------------------------------------------------------------------- live alert rules
ALERT_RULES = {
    "voltage_warn_low": 216.2,          # 230 V - 6 %
    "voltage_warn_high": 243.8,         # 230 V + 6 %
    "voltage_crit_low": 207.0,          # 230 V - 10 %
    "voltage_crit_high": 253.0,         # 230 V + 10 %
    "abnormal_draw_factor": 1.30,       # appliance drawing > 130 % of its rating
    "unmetered_load_w": 180.0,          # main meter minus all smart plugs
    "ac_cool_weather_c": 22.0,          # AC running when it is cooler than this outside
    "cooldown_seconds": 120,            # same alert is not repeated within this window
}

# --------------------------------------------------------------------------- optimizer
OPTIMIZER = {
    "comfort_weight": 0.5,              # Rs per hour a task is moved away from its usual time
    "peak_weight": 2.0,                 # Rs per kW of the day's highest import (flattens the curve)
    "overload_penalty": 500.0,          # Rs per kWh above the sanctioned load (soft constraint)
}

CATEGORIES = [
    # id, label - order is the fixed colour order used by every chart
    ("cooling", "Cooling"),
    ("heating", "Water & room heating"),
    ("kitchen", "Kitchen & fridge"),
    ("lighting", "Lighting"),
    ("electronics", "Electronics & other"),
    ("laundry", "Laundry & utility"),
    ("ev", "EV charging"),
]
