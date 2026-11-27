# UrjaSense: Smart Energy Consumption Monitoring and Optimization System

UrjaSense (*urja*, ऊर्जा = energy) monitors every appliance in a home through smart plugs,
forecasts consumption with machine learning, detects faults the moment they happen, and
schedules flexible appliances so the electricity bill is as low as possible under India's
Time-of-Day tariff and rooftop solar.

![Live overview](docs/screenshots/overview_dark.png)

## What it does

| Module | What you get |
|---|---|
| **Live monitoring** | 16 smart plugs + main meter streamed every 2 s over WebSocket: live kW, energy-flow diagram (solar, grid, home), voltage, current, power factor, frequency |
| **Analytics** | Consumption by category over 7 days / 30 days / 12 months, hour-by-day heatmap, weekday vs weekend profile, appliance ranking with cost |
| **AI forecast** | Five models compared on held-out data (seasonal naive, ridge, random forest, neural network, gradient boosting); best one auto-selected; 48-hour forecast with a conformal-calibrated 80 % prediction interval; month-end bill projection |
| **Fault detection** | Real-time rule engine (overload, voltage band, abnormal draw, left on, AC in cool weather, unmetered load, above-forecast) plus ML on the history (Isolation Forest + temperature-adjusted robust z-score), scored against faults planted in the data |
| **Optimizer** | Mixed-integer linear program (SciPy HiGHS) that moves the washing machine, water pump, iron and EV charging into cheaper hours, respecting time windows, the sanctioned load and how much you are willing to deviate from your habits |
| **Bill & carbon** | The UPPCL LMV-1 telescopic slab bill with ToD surcharge/rebate, fixed charge, duty and solar export credit; ToD vs flat comparison; monthly CO₂ using the CEA grid emission factor |
| **What-if lab** | Instantly see the yearly effect of a warmer AC setting, BLDC fans, standby cut-off, load shifting, more rooftop solar (with PM Surya Ghar subsidy payback) |
| **Hardware path** | ESP32 + PZEM-004T firmware that posts real meter readings to the API, and an emulator that does the same without hardware |

Everything has a light and a dark theme, works on a phone, and every chart has a table view.

## Quick start

You need **Python 3.10 or newer** (3.12 recommended). Check with `python --version`.

### Windows (easiest)
Double-click **`start_windows.bat`**. The first run creates a virtual environment and installs
the packages (a few minutes, needs internet). The dashboard opens in your browser.

### Windows / macOS / Linux (manual)
```bash
python -m venv .venv
# Windows:      .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
python run.py
```
Open **http://localhost:8000**. Interactive API documentation: **http://localhost:8000/docs**.

On the first run UrjaSense generates one year of 15-minute history for every appliance
(about 5 seconds), then trains the forecasting models and runs the fault detectors in the
background (about 30 seconds). The Forecast and Faults pages fill in when that finishes.

| Option | Effect |
|---|---|
| `python run.py --port 9000` | use another port (the next free port is chosen automatically if 8000 is busy) |
| `python run.py --no-browser` | do not open a browser window |
| `python run.py --reset` | delete the database and generate fresh history |

### Docker
```bash
docker compose up --build
```

### Offline demo (no Python at all)
`demo/UrjaSense_Demo.html` is the whole dashboard in one file with a data snapshot and an
in-browser live simulator. Double-click it on any computer or phone. Rebuild it with
`python tools/build_demo.py`.

## Suggested 3-minute demonstration

1. **Live overview**: point out the live kW, the energy-flow diagram and the appliance list updating every 2 s.
2. **Faults & alerts > Fault lab**: click *Refrigerator compressor fault*. Within ~6 seconds a *Serious* alert appears (toast + list). Then *Supply voltage sag* for a *Critical* under-voltage alert.
3. **Forecast**: the model leaderboard (best model vs the naive baseline), the 48-hour forecast with its interval, and feature importance.
4. **Optimizer**: tomorrow's schedule - usual times in grey, optimised in blue under the solar curve; savings per day, month and year; solver statistics. Move the *Keep close to usual times* slider and re-run to show the cost/convenience trade-off.
5. **Bill & carbon**: the bill computed slab by slab; the ToD check explains why this home pays more under ToD and how shifting fixes it.
6. **What-if lab**: set the AC 2 °C warmer and add 2 kWp of solar; watch the yearly bill and payback change.
7. **Devices & data**: run `python tools/device_emulator.py` in a second terminal; the hardware panel goes live.

## Architecture

![Architecture](docs/diagrams/architecture.png)

```mermaid
flowchart LR
  A[Smart plugs + meter<br/>simulated, 2 s] --> B[Live engine<br/>15-min slots + rule engine]
  H[ESP32 + PZEM-004T] --> I[POST /api/ingest]
  B --> D[(SQLite)]
  I --> D
  D --> F[ML forecasting]
  D --> G[Anomaly detection]
  F --> O[MILP optimizer]
  D --> K[Analytics, billing, carbon]
  F & G & O & K --> P[FastAPI REST + WebSocket]
  B -. ticks & alerts .-> P
  P --> U[Web dashboard]
```

More diagrams in `docs/diagrams/`: context and level-1 data-flow diagrams, ER diagram,
use-case diagram, live pipeline flowchart and the ML pipeline.

### Technology

| Layer | Technology |
|---|---|
| Backend | Python, FastAPI, Uvicorn, WebSockets, Pydantic |
| Data | SQLite (WAL mode), pandas, NumPy |
| Machine learning | scikit-learn: RandomForest, HistGradientBoosting (incl. quantile loss), MLPRegressor, Ridge, IsolationForest, permutation importance |
| Optimisation | SciPy `milp` (HiGHS branch-and-cut) with a greedy fallback |
| Frontend | HTML, CSS, vanilla JavaScript, Apache ECharts 6; Anek typeface (Ek Type) |
| Hardware | ESP32 (Arduino), PZEM-004T v3.0 over Modbus-RTU/UART, HTTP JSON |
| Tooling | pytest, Playwright (screenshots), Docker |

## Project structure

```
UrjaSense/
├── run.py                     start the system
├── start_windows.bat / start_mac_linux.sh
├── requirements.txt           requirements-dev.txt (tests)
├── backend/
│   ├── config.py              every tunable assumption, with sources
│   ├── appliances.py          16 appliances: ratings, habits, power models
│   ├── weather.py             temperature climatology + rooftop PV model
│   ├── simulator.py           history generator + planted faults (ground truth)
│   ├── database.py            SQLite schema, initialisation, back-fill
│   ├── live.py                2-second live engine, demo faults, alert rules
│   ├── tariff.py              slab + ToD billing
│   ├── analytics.py           KPIs, series, breakdowns, heatmap, bills
│   ├── forecasting.py         5-model comparison, conformal intervals, 48-h forecast
│   ├── anomaly.py             Isolation Forest, robust z-score, voltage rule, scoring
│   ├── optimizer.py           MILP load scheduling
│   ├── recommendations.py     personalised savings advice
│   ├── whatif.py              what-if basis + reference calculation
│   └── main.py                FastAPI app: REST, WebSocket, static files
├── frontend/                  index.html + assets (css, js, fonts, ECharts)
├── firmware/                  ESP32 + PZEM-004T sketch and wiring guide
├── tools/                     device_emulator.py, build_demo.py, take_screenshots.py
├── tests/                     92 automated tests
├── docs/                      diagrams and screenshots
└── demo/                      single-file offline demo
```

## How it works

### Data: a simulated smart home that behaves like a real one
`appliances.py` describes a 3-BHK in Greater Noida: two inverter ACs, four fans, a fridge,
geyser, room heater, lighting, TV, computers, induction cooking, washing machine, water pump,
iron, a 750 W scooter charger, the Wi-Fi router, and an unmetered remainder. Each appliance has
habits (for example *TV around 19:30 for about 3 hours on most evenings*), weekday/weekend
probabilities, seasonality (AC only when hot, geyser and heater only when cold) and a power
model (an inverter AC modulates with outdoor temperature, a compressor cycles, a thermostat
cycles). `weather.py` supplies Delhi NCR temperature normals with day-to-day variation, and a
clear-sky + clearness model for a 3 kWp rooftop system (about 1,440 kWh per kWp per year).
The live stream at 2-second resolution and the year of 15-minute history come from the same
model, so they agree. Nine realistic faults are planted in the history and stored as ground
truth to score the detectors.

### Billing model (UPPCL LMV-1 domestic, urban)
Energy charge on grid import with telescopic slabs (Rs 5.50 up to 150 units, 6.00 for
151-300, 6.50 above 300); Time-of-Day adjustment (solar hours 09:00-17:00 at 0.8x, peak
18:00-22:00 at 1.1x); fixed charge Rs 110 per kW per month; 5 % duty; solar export credit
Rs 2.00 per unit. All values are in `backend/config.py`.

### Forecasting
Target: kWh per hour, up to 48 hours ahead. Features: hour, weekday, month, cyclic encodings,
forecast temperature and the day's max/min, consumption 24, 48 and 168 hours earlier, the
previous day's mean, and the same-hour mean of the last seven days. The last 14 days are held
out; five models are scored and the lowest-MAE model is refitted on all data. Two quantile
gradient-boosting models give the 10th/90th percentiles; a conformal margin (CQR) computed on
part of the held-out window calibrates them so the 80 % interval really covers about 80 %.

### Fault detection
*Live*: rules evaluated every tick with debouncing and a cool-down. *History*: (1) per-appliance
daily energy is compared with a weather-aware gradient-boosting expectation; the residual is
scaled by the median absolute deviation of in-use days (two-pass robust fit so a multi-day
fault does not become "normal"); (2) Isolation Forest over hourly load, time, weekend,
temperature and deviation from the usual load; (3) a voltage rule (±6 % warning, ±10 % critical).

### Optimisation (MILP)
Decision: the start slot of each flexible appliance (15-minute slots, windows may wrap past
midnight). Objective: Σ 0.25·(price·import − credit·export) + w·peak import + c·hours moved.
Constraints: each task starts once inside its window, an energy balance per slot
(import − export = base load + scheduled appliances − solar), import ≤ sanctioned load (soft).
Base load comes from the ML forecast, solar from the PV forecast, prices from the ToD tariff,
and usual start times are learned from the last 60 days of smart-plug data.

## Results (example run, 27 Nov 2026)

Numbers change slightly with the run date because the one-year history window moves.

| Metric | Value |
|---|---|
| Selected forecasting model | Random forest |
| Hourly MAE (14-day held-out test) | 0.206 kWh (naive baseline 0.311) - **34 % lower error** |
| Daily-total error | ±1.37 kWh per day (13 % WAPE) |
| 80 % interval coverage | 85.7 % after conformal calibration (67.9 % before) |
| Planted faults detected | **9 of 9** (recall 100 %), precision 64 %, F1 0.78 |
| Optimiser (Saturday) | Rs 13.13 saved (34 % of the day's cost); solar self-use 27 % to 54 %; peak import 1.58 to 1.03 kW |
| MILP size and speed | 540 variables (251 binary), 292 constraints, solved to optimality in about 60 ms |
| Estimated saving from scheduling | about Rs 120 a month, Rs 1,440 a year |

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/summary` | today / month KPIs, projected bill |
| GET | `/api/series?range=24h\|7d\|30d\|12m` | load, solar, import, export, temperature |
| GET | `/api/categories`, `/api/breakdown`, `/api/heatmap`, `/api/profiles`, `/api/stats` | analytics |
| GET | `/api/forecast`, `/api/model`; POST `/api/model/retrain` | forecasting |
| GET | `/api/anomalies`, `/api/alerts`; POST `/api/alerts/{id}/ack` | faults and alerts |
| GET | `/api/optimize?tasks=&limit_kw=&comfort=` | schedule optimisation |
| GET | `/api/recommendations`, `/api/bill?month=YYYY-MM`, `/api/bills`, `/api/whatif/basis` | savings and billing |
| POST | `/api/simulate/fault` `{"kind": "fridge_fault"}` | demo fault injection |
| POST | `/api/ingest` (header `X-API-Key`) | readings from a hardware node |
| GET | `/api/export/readings.csv`, `/api/export/daily.csv` | downloads |
| WS | `/ws/live` | live ticks and alerts |

## Hardware (optional)
See `firmware/README.md` for the ESP32 + PZEM-004T wiring, flashing steps and safety notes.
Without hardware, `python tools/device_emulator.py` posts identical readings.

## Testing
```bash
pip install -r requirements-dev.txt
python -m pytest -q
```
92 tests cover the tariff arithmetic, simulator physics and reproducibility, database
integrity (load = sum of appliances; import − export = load − solar), ML quality gates (beats
the baseline, calibrated interval, finds the planted faults), optimizer constraints (windows,
energy conservation, never worse than doing nothing, MILP ≤ greedy), JavaScript/Python agreement
of the what-if engine, and the full API including WebSocket alerts and API-key protection.

## Configuration
Edit `backend/config.py` for the site (sanctioned load, solar size, location), the tariff,
the emission factor, alert thresholds and optimizer weights. Environment variables:
`URJA_PORT`, `URJA_HOST`, `URJA_API_KEY`, `URJA_DB_PATH`, `URJA_HISTORY_DAYS`, `URJA_SEED`,
`URJA_TICK_SECONDS`.

## Troubleshooting

| Problem | Fix |
|---|---|
| `python` not found (Windows) | Install Python from python.org and tick *Add python.exe to PATH*; or use `py` instead of `python` |
| `pip install` fails | Upgrade pip: `python -m pip install --upgrade pip`, check internet, make sure Python is 3.10+ |
| Port 8000 in use | UrjaSense picks the next free port automatically and prints it |
| Forecast page says *Training* | Wait about 30 seconds after start-up; it refreshes itself |
| ESP32 cannot reach the server | Allow Python through the Windows firewall (private network); use the LAN address printed at start-up |
| Want fresh data | `python run.py --reset` |

## Data sources and assumptions
* Tariff: UPERC LMV-1 domestic (urban, other metered) tariff payable from the FY 2024-25 order, kept unchanged for FY 2025-26 and FY 2026-27. Greater Noida is supplied by NPCL, whose UPERC-approved rates differ. Duty, fuel surcharge (FPPAS) and solar export credit are configurable assumptions; check your own bill.
* UP has not yet applied Time-of-Day pricing to domestic consumers; the ToD factors follow the national rules and `tod_enabled` switches them off. The Billing page shows the flat-tariff bill beside the ToD bill.
* Time-of-Day: Electricity (Rights of Consumers) Amendment Rules, 2023 (Ministry of Power): solar-hours tariff 20 % below normal; peak at least 1.10x normal for non-C&I consumers.
* Grid emission factor 0.727 kg CO₂/kWh: CEA CO₂ Baseline Database v20.0 (FY 2023-24).
* AC saving of about 6 % per °C and the 24 °C default: Bureau of Energy Efficiency.
* PM Surya Ghar: Rs 30,000/kW up to 2 kW, Rs 18,000 for the third kW, capped at Rs 78,000.
* The appliance data is simulated (no real household was metered); the hardware path is provided for real measurements.

## Limitations and future scope
Single household and simulated appliance data; household-level hourly load is inherently noisy
(R² about 0.56 hourly, much better at the daily level). Future work: real smart-plug and
inverter integrations (MQTT, Tuya, Modbus), a weather-API forecast, battery storage and
AC pre-cooling in the optimizer, non-intrusive load monitoring from the main meter alone,
multi-home and multi-user accounts, and a mobile app with push notifications.

## Credits
Apache ECharts (Apache-2.0), Anek typeface by Ek Type (SIL OFL 1.1), Lucide icons (ISC).
Project code: MIT License.
