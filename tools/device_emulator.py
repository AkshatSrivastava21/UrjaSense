"""
Hardware node emulator.

Behaves exactly like the ESP32 + PZEM-004T firmware in firmware/esp32_pzem004t_node: every few
seconds it POSTs a JSON reading to /api/ingest with the X-API-Key header. Use it to demonstrate
the hardware path without any hardware, or to test the API.

    python tools/device_emulator.py                         # posts to http://localhost:8000
    python tools/device_emulator.py --url http://192.168.1.20:8000 --device esp32-kitchen
    python tools/device_emulator.py --count 10              # send 10 readings and stop

Only the Python standard library is used.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
import urllib.error
import urllib.request


def reading(t: float, energy_kwh: float, device: str) -> dict:
    """A kitchen circuit: fridge compressor cycling plus occasional induction bursts."""
    fridge_on = (t % 1440) < 480                    # 8 of every 24 minutes
    induction = 1200 * (0.4 + 0.6 * abs(math.sin(t / 40))) if (t % 900) < 240 else 0
    power = (118 if fridge_on else 4) + induction + random.gauss(0, 3)
    power = max(power, 0.0)
    voltage = 229.0 + 2.0 * math.sin(t / 300) - power / 2000 + random.gauss(0, 0.4)
    pf = 0.80 if induction == 0 else 0.97
    current = power / (voltage * pf) if voltage > 0 else 0.0
    return {
        "device_id": device, "voltage": round(voltage, 1), "current": round(current, 3),
        "power": round(power, 1), "energy_kwh": round(energy_kwh, 4),
        "frequency": round(50.0 + random.gauss(0, 0.02), 2), "pf": pf,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Emulate an ESP32 + PZEM-004T energy node")
    ap.add_argument("--url", default="http://localhost:8000", help="UrjaSense server address")
    ap.add_argument("--key", default="urja-demo-key-2026", help="API key (URJA_API_KEY on the server)")
    ap.add_argument("--device", default="esp32-kitchen", help="device id shown on the dashboard")
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between readings")
    ap.add_argument("--count", type=int, default=0, help="number of readings to send (0 = forever)")
    args = ap.parse_args()

    endpoint = args.url.rstrip("/") + "/api/ingest"
    energy, sent, start = 12.0, 0, time.time()
    print(f"Posting to {endpoint} as '{args.device}' every {args.interval:g} s - Ctrl+C to stop")
    try:
        while args.count == 0 or sent < args.count:
            body = reading(time.time() - start, energy, args.device)
            req = urllib.request.Request(endpoint, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "X-API-Key": args.key})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    status = r.status
            except urllib.error.HTTPError as e:
                print(f"  server refused the reading: HTTP {e.code} {e.read().decode()[:200]}")
                return 1
            except urllib.error.URLError as e:
                print(f"  cannot reach {endpoint}: {e.reason}. Is 'python run.py' running?")
                time.sleep(args.interval)
                continue
            sent += 1
            energy += body["power"] * args.interval / 3.6e6
            print(f"  #{sent:<4} {body['power']:7.1f} W  {body['voltage']:6.1f} V  {body['current']:5.2f} A  -> {status}")
            if args.count == 0 or sent < args.count:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
