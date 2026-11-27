"""
Build the offline demo: ONE self-contained HTML file with the whole dashboard, a snapshot of
every API response and an in-browser live simulator. It opens by double-click on any
computer or phone - useful as a backup during a viva, or to share the project.

    python tools/build_demo.py                    # writes demo/UrjaSense_Demo.html
    python tools/build_demo.py --out my_demo.html

It starts the real application in-process (with a fresh temporary database unless --db is
given), waits for the models, calls every endpoint the dashboard uses, and inlines the
JavaScript, CSS and fonts.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "demo" / "UrjaSense_Demo.html"))
    ap.add_argument("--db", default=None, help="use this database instead of a fresh temporary one")
    args = ap.parse_args()
    if args.db:
        os.environ["URJA_DB_PATH"] = args.db
    else:
        os.environ["URJA_DB_PATH"] = str(Path(tempfile.mkdtemp(prefix="urja-demo-")) / "demo.db")
    sys.path.insert(0, str(ROOT))

    from fastapi.testclient import TestClient

    from backend import config, tariff, weather
    from backend.appliances import APPLIANCES
    from backend.main import app
    from backend.simulator import sessions_for_day
    from backend.timeutil import fmt, now_ist

    data: dict[str, object] = {}
    print("Starting the application and training models (about a minute) ...")
    with TestClient(app) as c:
        deadline = time.time() + 300
        while time.time() < deadline:
            h = c.get("/api/health").json()
            if h["forecaster"] == "ready" and h["detector"] == "ready":
                break
            time.sleep(1)
        else:
            print("Models did not become ready in time")
            return 1
        paths = ["/api/meta", "/api/summary", "/api/heatmap?days=30", "/api/profiles?days=60", "/api/forecast",
                 "/api/model", "/api/optimize", "/api/recommendations", "/api/anomalies", "/api/alerts",
                 "/api/bills", "/api/whatif/basis", "/api/devices"]
        paths += [f"/api/series?range={r}" for r in ("24h", "7d", "30d", "12m")]
        paths += [f"/api/categories?range={r}" for r in ("7d", "30d", "12m")]
        paths += [f"/api/breakdown?range={r}" for r in ("today", "7d", "30d", "12m")]
        paths += [f"/api/stats?days={d}" for d in (7, 30, 365)]
        for p in paths:
            r = c.get(p)
            r.raise_for_status()
            data[p] = r.json()
            print(f"  {p:32s} {len(r.content) / 1024:7.1f} KB")
        for m in data["/api/bills"]["months"]:
            data[f"/api/bill?month={m['month']}"] = c.get(f"/api/bill?month={m['month']}").json()
    data["/api/meta"]["mode"] = "demo"

    now = now_ist()
    today = now.date()
    sessions = {}
    for a in APPLIANCES:
        own = sessions_for_day(a, today)
        prev = [(s - 24, e - 24, k) for s, e, k in sessions_for_day(a, today - timedelta(days=1)) if e > 24]
        sessions[a.id] = [[round(s, 3), round(e, 3), k] for s, e, k in prev + own]
    temps = [round(weather.temp_at(now.replace(hour=h, minute=0, second=0, microsecond=0)), 2) for h in range(24)]
    clr = 0.5 * weather.expected_clearness(today) + 0.5 * weather.day_weather(today).clearness
    solar = [round(float(x), 3) for x in weather.day_solar_kw(today, clearness=clr)]
    month_kwh = data["/api/summary"]["month"]["import_kwh"]
    live = {
        "appliances": [{"id": a.id, "name": a.name, "rated_w": a.rated_w, "standby_w": a.standby_w, "pf": a.pf,
                        "kind": a.kind, "metered": a.metered, "offset": (i * 397) % 1440}
                       for i, a in enumerate(APPLIANCES)],
        "sessions": sessions, "temps": temps, "solar_kw": solar, "rules": config.ALERT_RULES,
        "sanctioned_kw": config.SITE["sanctioned_load_kw"], "rate": tariff.marginal_rate(month_kwh),
        "mult": tariff.surcharge_multiplier(), "export_credit": config.TARIFF["export_credit_per_kwh"],
        "ef": config.GRID_EMISSION_FACTOR,
    }
    demo = {"generated": fmt(now), "data": data, "live": live}

    fe = ROOT / "frontend"
    html = (fe / "index.html").read_text(encoding="utf-8")

    def font_uri(m: re.Match) -> str:
        p = (fe / "assets" / "css" / m.group(1)).resolve()
        return "url(data:font/woff2;base64," + base64.b64encode(p.read_bytes()).decode() + ")"

    css = (fe / "assets" / "css" / "app.css").read_text(encoding="utf-8")
    css = re.sub(r'url\("(\.\./fonts/[^"]+)"\)', font_uri, css)
    html = html.replace('<link rel="stylesheet" href="assets/css/app.css">', "<style>\n" + css + "\n</style>")
    payload = json.dumps(demo, separators=(",", ":")).replace("</", "<\\/")
    first = True

    def inline(m: re.Match) -> str:
        nonlocal first
        src = (fe / m.group(1)).read_text(encoding="utf-8").replace("</script", "<\\/script")
        out = ""
        if first and "vendor" not in m.group(1):
            out += "<script>window.URJA_DEMO = " + payload + ";</script>\n"
            first = False
        return out + "<script>\n" + src + "\n</script>"

    html = re.sub(r'<script src="(assets/js/[^"]+)"></script>', inline, html)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"Wrote {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
