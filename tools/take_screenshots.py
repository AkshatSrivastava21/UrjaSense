"""
Capture every dashboard page in both themes (for the project report and for testing).

    python tools/take_screenshots.py                     # needs the server running on :8000
    python tools/take_screenshots.py --url http://localhost:8000 --out docs/screenshots

Requires:  pip install playwright   and   python -m playwright install chromium
(or pass --chrome /path/to/chrome to use an installed Chrome).
Exits with status 1 if the page logs any JavaScript error.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

PAGES = ["overview", "analytics", "forecast", "optimizer", "faults", "billing", "whatif", "devices"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--out", default="docs/screenshots")
    ap.add_argument("--chrome", default=None, help="path to a Chrome/Chromium executable")
    ap.add_argument("--themes", default="dark,light")
    ap.add_argument("--width", type=int, default=1440)
    ap.add_argument("--height", type=int, default=900)
    ap.add_argument("--pages", default=",".join(PAGES))
    ap.add_argument("--mobile", action="store_true", help="also capture a phone-width overview")
    ap.add_argument("--wait", type=float, default=2.5, help="seconds to wait on each page")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    with sync_playwright() as p:
        launch = {"args": ["--no-sandbox"]}
        if args.chrome:
            launch["executable_path"] = args.chrome
        browser = p.chromium.launch(**launch)
        for theme in args.themes.split(","):
            ctx = browser.new_context(viewport={"width": args.width, "height": args.height}, device_scale_factor=1)
            ctx.add_init_script(f"try{{localStorage.setItem('urja-theme','{theme}')}}catch(e){{}}")
            page = ctx.new_page()
            page.on("console", lambda m: errors.append(f"[{theme}] console.{m.type}: {m.text}") if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(f"[{theme}] pageerror: {e}"))
            page.goto(args.url + "/#overview", wait_until="networkidle")
            page.wait_for_timeout(4000)
            for name in args.pages.split(","):
                page.evaluate(f"location.hash = '{name}'")
                page.wait_for_timeout(int(args.wait * 1000))
                page.screenshot(path=str(out / f"{name}_{theme}.png"), full_page=True)
                print("saved", out / f"{name}_{theme}.png")
            ctx.close()
        if args.mobile:
            ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True)
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(f"[mobile] pageerror: {e}"))
            page.goto(args.url + "/#overview", wait_until="networkidle")
            page.wait_for_timeout(4000)
            page.screenshot(path=str(out / "overview_mobile.png"), full_page=True)
            print("saved", out / "overview_mobile.png")
            ctx.close()
        browser.close()
    for e in errors:
        print(e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
