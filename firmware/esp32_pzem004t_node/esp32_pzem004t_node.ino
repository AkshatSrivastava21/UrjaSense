/*
  UrjaSense hardware node: ESP32 + PZEM-004T v3.0 energy meter
  ------------------------------------------------------------
  Reads voltage, current, active power, energy, frequency and power factor from a
  PZEM-004T over UART and posts them to the UrjaSense server every 5 seconds:

      POST http://<laptop-ip>:8000/api/ingest
      Header  X-API-Key: <URJA_API_KEY>
      Body    {"device_id":"esp32-main","voltage":229.4,"current":2.105,"power":455.2,
               "energy_kwh":12.402,"frequency":50.0,"pf":0.94}

  Board   : ESP32 Dev Module (Arduino IDE, "esp32 by Espressif Systems" board package)
  Library : PZEM004Tv30 by Jakub Mandula (Arduino Library Manager)

  Wiring (ESP32 <-> PZEM-004T v3.0 TTL side)
      PZEM 5V  -> ESP32 VIN (5 V)        PZEM GND -> ESP32 GND
      PZEM TX  -> ESP32 GPIO16 (RX2)     PZEM RX  -> ESP32 GPIO17 (TX2)
  The PZEM's mains terminals and current transformer (CT) go on the circuit being measured.

  SAFETY: the PZEM-004T connects to 230 V AC mains. Mains wiring must be done by, or under
  the supervision of, a qualified electrician with the supply switched off at the MCB.
  Never touch the PZEM's screw terminals while it is powered.
*/
#include <WiFi.h>
#include <HTTPClient.h>
#include <PZEM004Tv30.h>

// ---------------------------------------------------------------- settings - edit these
const char* WIFI_SSID     = "YOUR_WIFI_NAME";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
const char* SERVER_URL    = "http://192.168.1.20:8000/api/ingest";  // address printed by "python run.py"
const char* API_KEY       = "urja-demo-key-2026";                   // must match URJA_API_KEY on the server
const char* DEVICE_ID     = "esp32-main";                           // letters, digits, - _ . only
const unsigned long POST_INTERVAL_MS = 5000;

#define PZEM_RX_PIN 16      // ESP32 receives on GPIO16 (connect to PZEM TX)
#define PZEM_TX_PIN 17      // ESP32 transmits on GPIO17 (connect to PZEM RX)
#define PZEM_SERIAL Serial2
#define LED_PIN 2           // on-board LED blinks after each successful post

PZEM004Tv30 pzem(PZEM_SERIAL, PZEM_RX_PIN, PZEM_TX_PIN);

unsigned long lastPost = 0;
unsigned int failures = 0;

void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.printf("Connecting to %s", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) {
    delay(500);
    Serial.print(".");
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print(" connected, IP ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println(" not connected yet, will retry");
  }
}

// Appends "key":value to the JSON body, or "key":null when the meter returned no value.
void addField(String &json, const char* key, float value, unsigned int decimals) {
  json += "\"";
  json += key;
  json += "\":";
  if (isnan(value)) json += "null";
  else json += String(value, decimals);
}

void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  delay(300);
  Serial.println();
  Serial.println("UrjaSense node starting");
  connectWiFi();
}

void loop() {
  if (millis() - lastPost < POST_INTERVAL_MS) {
    delay(10);
    return;
  }
  lastPost = millis();

  float voltage   = pzem.voltage();
  float current   = pzem.current();
  float power     = pzem.power();
  float energy    = pzem.energy();      // kWh, kept inside the PZEM across power cuts
  float frequency = pzem.frequency();
  float pf        = pzem.pf();

  if (isnan(voltage) || isnan(current) || isnan(power)) {
    Serial.println("PZEM read error: check TX/RX are crossed, 5 V and GND are shared, and the meter has mains");
    return;
  }

  connectWiFi();
  if (WiFi.status() != WL_CONNECTED) return;

  String json = "{\"device_id\":\"";
  json += DEVICE_ID;
  json += "\",";
  addField(json, "voltage", voltage, 1);     json += ",";
  addField(json, "current", current, 3);     json += ",";
  addField(json, "power", power, 1);         json += ",";
  addField(json, "energy_kwh", energy, 3);   json += ",";
  addField(json, "frequency", frequency, 1); json += ",";
  addField(json, "pf", pf, 2);
  json += "}";

  HTTPClient http;
  http.begin(SERVER_URL);
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-API-Key", API_KEY);
  http.setTimeout(4000);
  int code = http.POST(json);
  if (code == 201) {
    failures = 0;
    digitalWrite(LED_PIN, HIGH);
    delay(40);
    digitalWrite(LED_PIN, LOW);
  } else {
    failures++;
    if (code > 0) {
      Serial.printf("Server answered %d: %s\n", code, http.getString().c_str());
    } else {
      Serial.printf("POST failed: %s\n", http.errorToString(code).c_str());
    }
  }
  http.end();

  Serial.printf("%.1f V  %.3f A  %.1f W  %.3f kWh  %.1f Hz  PF %.2f  -> %d\n",
                voltage, current, power, energy, frequency, pf, code);

  if (failures >= 12) {             // about a minute of failures: reset Wi-Fi and start again
    Serial.println("Repeated failures, reconnecting Wi-Fi");
    WiFi.disconnect();
    failures = 0;
  }
}
