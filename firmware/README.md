# Hardware node: ESP32 + PZEM-004T v3.0

UrjaSense runs fully on simulated smart plugs, so no hardware is needed for the demo.
This folder adds a real measurement path: an ESP32 reads a PZEM-004T energy meter and
posts the readings to the server's `/api/ingest` endpoint. They appear live on the
**Devices & data** page.

## Parts (approximate cost)

| Part | Purpose | Online price in India (Nov 2026) |
|---|---|---|
| ESP32 DevKit V1 (ESP-WROOM-32) | Wi-Fi microcontroller | about Rs 385-500 |
| PZEM-004T v3.0 (100 A, with CT coil) | Measures V, A, W, kWh, Hz, PF | about Rs 570-800 |
| Jumper wires, enclosure, 5 V USB supply | | about Rs 150-250 |

Prices from Indian hobby-electronics stores (techiesms, Hubtronics, Robocraze, Robu) in November 2026; they change often.

## Wiring

| PZEM-004T (TTL side) | ESP32 |
|---|---|
| 5V | VIN (5 V) |
| GND | GND |
| TX | GPIO16 (RX2) |
| RX | GPIO17 (TX2) |

On the mains side the PZEM's voltage terminals connect across live and neutral, and the
current transformer clamps around the **live** wire of the circuit to be measured.

> **Safety.** The PZEM-004T is wired to 230 V AC. Mains connections must be made by, or under
> the supervision of, a qualified electrician with the supply switched off at the MCB. Use an
> enclosure and never touch the terminals while powered.

## Flashing

1. Arduino IDE > Boards Manager: install **esp32 by Espressif Systems**; select **ESP32 Dev Module**.
2. Library Manager: install **PZEM004Tv30** (by Jakub Mandula).
3. Open `esp32_pzem004t_node/esp32_pzem004t_node.ino` and edit `WIFI_SSID`, `WIFI_PASSWORD`,
   `SERVER_URL` (use the "ESP32 / phone on the same Wi-Fi" address printed by `python run.py`)
   and `API_KEY` (default `urja-demo-key-2026`, or whatever `URJA_API_KEY` is set to).
4. Upload, open the Serial Monitor at 115200 baud, and watch for `-> 201` after each reading.

If posts fail, allow Python through the Windows Defender firewall prompt (private networks)
when you start the server, and check that the laptop and ESP32 are on the same Wi-Fi.

## Testing without hardware

`python tools/device_emulator.py` sends exactly the same JSON the firmware sends.

## API contract

```
POST /api/ingest
X-API-Key: urja-demo-key-2026
Content-Type: application/json

{"device_id":"esp32-main","voltage":229.4,"current":2.105,"power":455.2,
 "energy_kwh":12.402,"frequency":50.0,"pf":0.94}
```

`201` = stored. `401` = wrong key. `422` = a value out of range (for example voltage above 300 V).

The sketch was written against the ESP32 Arduino core and the PZEM004Tv30 library's documented
API; it has not been flashed to a board as part of this project's automated tests, which cover
the server side of the same contract through the emulator.
