# Smart Home System — ELEE 4680 (Computer Networking)

A secure, remote smart home control and real-time telemetry system operating across residential NAT boundaries without manual router port forwarding. Built with **MQTT v5.0**, **TCP/TLS 1.3**, **WebSocket Secure (WSS)**, and **EMQX Cloud Serverless** for ELEE 4680 at the University of Detroit Mercy.

---

## Team & Ownership

* **Jacob Yousif:** Network topology, EMQX/TLS architecture, edge bridge & hardware integration
* **Al' Amin Ahmed:** Repository management, JSON message specification, web dashboard, system integration & documentation
* **Nate Storrs:** Cloud MQTT broker setup, TLS authentication, Mosquitto CLI test suite, Wireshark packet capture & latency benchmarking

---

## System Architecture

```text
Remote Web Dashboard (index.html + MQTT.js v5.10.1)
        │
        │  MQTT v5.0 over WSS / TLS (Port 8084)
        ▼
EMQX Cloud Serverless Broker (l68ecd8c.ala.us-east-1.emqxsl.com)
        ├──► Mosquitto CLI Test Suite & Wireshark (Port 8883, emqxsl-ca.crt)
        │
========╪======== Residential NAT / Firewall (Outbound TLS 1.3 Only) ========╪========
        │                                                                    │
        │ Outbound MQTT v5.0 / TLS 1.3 (Port 8883)                           │
        ▼                                                                    ▼
GE Cync Bulb Bridge (bridge.py)                              Feit LED Strip Bridge (feit-bridge/)
• aiomqtt + pycync + aiohttp (cync_bridge_01)                • paho-mqtt + tuya-connector (feit_edge_hub_01)
• CA pinning (emqxsl-ca.crt), 5s heartbeat, LWT              • 60s keep-alive LWT, ignores retained commands
• QoS 1 dedup (200 IDs), 3s Future confirmation              • 5x 0.5s Tuya state-polling confirmation
        │ HTTPS / Savant Cloud Push                                          │ HTTPS REST API
        ▼                                                                    ▼
GE Cync A19 Full Color Smart Bulb                            Feit Electric Smart LED Strip
(9.5 W, 800 lm, 120 V — Power, Brightness, RGB)              (DP Code: switch_led — ON / OFF)
```

---

## Repository Structure

```text
Smart-Home-System---ELEE-4860/
├── README.md                    # Project overview, protocol spec, and setup guide
├── .gitignore                   # Excludes .env, .venv/, __pycache__/, and feit-bridge/config.json
├── emqxsl-ca.crt                # EMQX Cloud Serverless root CA certificate for TLS 1.3 verification
├── index.html                   # Single-file web dashboard for GE Cync bulb control & RTT metrics
├── bridge.py                    # Async Python MQTT v5.0 <-> GE Cync cloud bridge
├── feit-bridge/                 # Feit Smart LED strip integration (Tuya Cloud API)
│   ├── main.py                  # MQTT v5.0 <-> Tuya bridge (client ID: feit_edge_hub_01)
│   ├── controller.py            # TuyaOpenAPI Strip controller & standalone CLI test
│   ├── requirements.txt         # tuya-connector-python, paho-mqtt>=2.1,<3
│   ├── config.example.json      # Sanitized credential template (copy to config.json)
│   └── FEIT_SETUP.md            # Dedicated Feit LED strip setup instructions
└── tests/                       # Eclipse Mosquitto CLI verification suite
    ├── MOSQUITTO_TESTS.md       # Installation, flag reference, and Section 6 test guide
    ├── mosquitto_test_suite.sh  # Bash test runner (macOS / Linux / Git Bash)
    └── mosquitto_test_suite.py  # Cross-platform Python test runner
```

---

## MQTT v5.0 Protocol & Topic Specification

All broker connections use **EMQX Cloud Serverless** (`l68ecd8c.ala.us-east-1.emqxsl.com`) with username/password authentication, **TLS 1.3** on port `8883` (Python bridges and CLI tools), and **WSS** on port `8084` (web browser).

| Topic | Publisher | Subscriber(s) | QoS | Retain | Purpose |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `home/room1/bulb/set` | Web Dashboard / CLI | `bridge.py` | `1` | `false` | Sends power, brightness (`1–100`), and RGB commands to `cync_bulb_01` |
| `home/room1/bulb/status` | `bridge.py` | Web Dashboard / CLI | `1` | `true` | Publishes confirmed bulb state, `ack_status`, and `latency_ms` |
| `home/room1/bulb/bridge` | `bridge.py` (LWT) | Web Dashboard / CLI | `1` | `true` | Publishes `"online"` on connect and `"offline"` on disconnect/LWT |
| `home/room1/bulb/heartbeat` | `bridge.py` | Web Dashboard | `0` | `false` | Live 5 s bridge pulse (`ts`, `bulb_online`, `bulb_wifi`); UI disables controls if silent `> 12 s` |
| `home/room1/bulb/info` | `bridge.py` | Web Dashboard | `1` | `true` | Retained bulb metadata (`name`, `cync_id`, `mac`, `model`, `rated_watts`, `lumens`) |
| `home/room1/led/set` | Web Dashboard / CLI | `feit-bridge/main.py` | `1` | `false` | Sends `ON`/`OFF` commands to `led_01` |
| `home/room1/led/status` | `feit-bridge/main.py` | Web Dashboard / CLI | `1` | `false` | Publishes confirmed Feit strip state and `ack_status` |
| `home/status` | `feit-bridge/main.py` (LWT) | Web Dashboard / CLI | `1` | `true` | Tracks `edge_hub_01` `ONLINE`/`OFFLINE` connectivity state |

---

## JSON Message Schemas

### 1. GE Cync Bulb Command (`home/room1/bulb/set`)
```json
{
  "msg_id": "web-m4k9x21",
  "device_id": "cync_bulb_01",
  "action": "ON",
  "brightness": 80,
  "rgb": [255, 45, 149],
  "timestamp": 1796050800
}
```
* **Validation:** `action` must be `"ON"` or `"OFF"`, `brightness` must be `1–100`, and `rgb` must be 3 integers `0–255`. Invalid payloads are rejected with `ack_status: "rejected"`. Duplicate `msg_id` values (last 200) are ignored.

### 2. GE Cync Bulb Telemetry (`home/room1/bulb/status`)
```json
{
  "msg_id": "web-m4k9x21",
  "device_id": "cync_bulb_01",
  "value": { "on": true, "brightness": 80, "rgb": [255, 45, 149] },
  "rssi": null,
  "ack_status": "confirmed",
  "latency_ms": 642,
  "timestamp": 1796050801
}
```
* **`ack_status` values:** `"confirmed"`, `"unconfirmed"` (exceeded 3 s Cync callback wait), `"rejected"`, `"error"`, `"online"`, or `"unsolicited"`.

### 3. Feit LED Strip Command & Telemetry (`home/room1/led/set` & `home/room1/led/status`)
```json
// Command (home/room1/led/set)
{"msg_id": "cmd-001", "device_id": "led_01", "action": "ON", "timestamp": 1796050800}

// Telemetry (home/room1/led/status)
{"msg_id": "cmd-001", "device_id": "led_01", "value": "ON", "rssi": null, "ack_status": "OK"}
```

### 4. Hub Connectivity / LWT (`home/status`)
```json
{"device_id": "edge_hub_01", "status": "OFFLINE", "timestamp": 1796050815}
```

---

## Quick Start & Setup

### 1. Run the GE Cync Lightbulb Bridge (`bridge.py`)
1. Create a Python virtual environment and install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install aiohttp aiomqtt python-dotenv pycync
   ```
2. Create a local `.env` file in the repository root (never commit `.env` to GitHub):
   ```env
   MQTT_HOST=l68ecd8c.ala.us-east-1.emqxsl.com
   MQTT_PORT=8883
   MQTT_USER=edge_hub_01
   MQTT_PASS=YOUR_EMQX_PASSWORD
   MQTT_CA=emqxsl-ca.crt
   CYNC_EMAIL=YOUR_CYNC_EMAIL
   CYNC_PASSWORD=YOUR_CYNC_PASSWORD
   CYNC_DEVICE_ID=YOUR_CYNC_DEVICE_ID
   DEVICE_ID=cync_bulb_01
   ```
   *(Tip: Run `python bridge.py --list` first if you need to discover your `CYNC_DEVICE_ID`.)*
3. Start the bridge and enter the 6-digit Cync email 2FA code if prompted:
   ```bash
   python bridge.py
   ```

### 2. Run the Feit LED Strip Bridge (`feit-bridge/`)
See [`feit-bridge/FEIT_SETUP.md`](feit-bridge/FEIT_SETUP.md) for full details. In brief:
```bash
cd feit-bridge
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json   # Fill in Tuya & EMQX credentials
python main.py
```

### 3. Launch the Web Dashboard (`index.html`)
Serve the repository root locally (or deploy via GitHub Pages):
```bash
python3 -m http.server 8000
```
Open `http://localhost:8000/index.html`, enter your EMQX username and password in the **Connection** panel (stored only in browser `sessionStorage`), and click **Connect**.

---

## Testing & Verification

### Mosquitto CLI Test Suite
See [`tests/MOSQUITTO_TESTS.md`](tests/MOSQUITTO_TESTS.md) for installation and full usage. Example commands:
```bash
# Monitor all live smart home topics
python tests/mosquitto_test_suite.py monitor

# Run 5 malformed JSON / invalid schema test cases
python tests/mosquitto_test_suite.py invalid-schema

# Simulate LWT OFFLINE / ONLINE transitions
python tests/mosquitto_test_suite.py status-offline
python tests/mosquitto_test_suite.py status-online
```

### Wireshark TLS 1.3 Capture
Filter on your active Wi-Fi interface using:
```text
tcp.port == 8883 || tcp.port == 8084
```
Verified captures (`mqtt_tls_8883.pcapng`) confirm `TLSv1.3 Client Hello` with SNI `l68ecd8c.ala.us-east-1.emqxsl.com`, `x25519` key exchange, and encrypted `TLSv1.3 Application Data` with zero plaintext credentials or JSON payloads exposed on the wire.

---

## Security & Credential Hygiene
* `.env` and `feit-bridge/config.json` are excluded via `.gitignore`.
* Browser credentials are entered at runtime and never hardcoded in `index.html`.
* All MQTT traffic is encrypted end-to-end with TLS 1.3 (`port 8883`) or WSS (`port 8084`).

---

## References
1. OASIS Standard, *MQTT Version 5.0*, 2019 — [docs.oasis-open.org/mqtt/mqtt/v5.0/mqtt-v5.0.html](https://docs.oasis-open.org/mqtt/mqtt/v5.0/mqtt-v5.0.html)
2. IEEE Xplore Document `7814989` — MQTT vs. HTTP latency and packet overhead benchmarking
3. MDPI *Sensors* 2023, 23(9), 4459 — Smart home cloud-to-device TLS architecture and Mosquitto/Paho-MQTT testbed