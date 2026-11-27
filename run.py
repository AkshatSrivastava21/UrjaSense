"""
Start UrjaSense.

    python run.py                 # start on port 8000 (or the next free port) and open the browser
    python run.py --port 9000     # choose a port
    python run.py --no-browser    # do not open a browser window
    python run.py --reset         # delete the database and generate fresh history
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

if sys.version_info < (3, 9):
    sys.exit("UrjaSense needs Python 3.9 or newer (3.11+ recommended). You have " + sys.version.split()[0])

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def free_port(start: int) -> int:
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    raise SystemExit(f"No free port between {start} and {start + 49}")


def lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def open_when_ready(url: str) -> None:
    for _ in range(240):
        try:
            with urllib.request.urlopen(url + "/api/health", timeout=1):
                webbrowser.open(url)
                return
        except Exception:
            time.sleep(0.5)


def main() -> None:
    ap = argparse.ArgumentParser(description="UrjaSense - Smart Energy Monitoring & Optimization")
    ap.add_argument("--port", type=int, default=int(os.environ.get("URJA_PORT", "8000")))
    ap.add_argument("--host", default=os.environ.get("URJA_HOST", "0.0.0.0"))
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--reset", action="store_true", help="delete the database and regenerate history")
    args = ap.parse_args()

    try:
        import uvicorn  # noqa: F401
        import fastapi  # noqa: F401
        import sklearn  # noqa: F401
        import scipy  # noqa: F401
    except ImportError as exc:
        sys.exit(f"Missing package: {exc.name}. Install everything with:\n    pip install -r requirements.txt")

    from backend import config
    if args.reset:
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(config.DB_PATH) + suffix)
            if p.exists():
                p.unlink()
        print("Database deleted; fresh history will be generated.")

    port = free_port(args.port)
    url = f"http://localhost:{port}"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    for noisy in ("uvicorn.access",):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    ip = lan_ip()
    print("\n  UrjaSense - Smart Energy Consumption Monitoring & Optimization System")
    print(f"  Dashboard : {url}")
    print(f"  API docs  : {url}/docs")
    if ip:
        print(f"  ESP32 / phone on the same Wi-Fi: http://{ip}:{port}")
    print("  Stop with Ctrl+C\n")
    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()

    import uvicorn
    uvicorn.run("backend.main:app", host=args.host, port=port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
