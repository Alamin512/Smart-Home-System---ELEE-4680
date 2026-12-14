# Smart Home System — ELEE 4680 (Computer Networking)

A remote smart home control and real-time telemetry system that operates across residential NAT boundaries without manual router port forwarding. Built for **ELEE 4680 (Computer Networking)** at the University of Detroit Mercy using **MQTT v5.0**, **TCP/TLS 1.3**, **WebSocket Secure (WSS)**, and **EMQX Cloud Serverless** to control and monitor a physical **GE Cync Full Color Direct Connect A19 (3in1)** smart lightbulb.

---

## Team & Ownership

* **Jacob Yousif:** EMQX/TLS architecture, Mosquitto CLI test suite, web dashboard, documentation
* **Al' Amin Ahmed:** Repository management, JSON message specification, web dashboard, system integration
* **Nate Storrs:** Cloud MQTT broker setup, TLS authentication, latency benchmarking, web dashboard, system integration

---

## Networking Problem & Objectives

* **Problem:** Reliably control a physical smart lightbulb and receive real-time state and latency telemetry from a remote web client across residential NAT boundaries without manual router port forwarding.
* **NAT Traversal & Connectivity:** Maintain a persistent outbound MQTT v5.0 over TCP/TLS 1.3 connection (`port 8883`) from the local Python bridge ([`bridge.py`](bridge.py)) to EMQX Cloud Serverless while external browsers connect over WSS (`port 8084`).
* **Message Integrity & Reliability:** Enforce MQTT v5.0 QoS 1 acknowledgments (`PUBACK`), strict JSON schema validation, 200-entry `msg_id` deduplication, broker Last Will & Testament (LWT) plus explicit clean-exit `"offline"` signaling, and a 5-second heartbeat paired with a 12-second browser watchdog.

---

## System Architecture

```text
Remote Web Client (index.html — MQTT.js v5.10.1)
        │
        │  MQTT v5.0 over WSS / TLS (Port 8084, /mqtt)
        ▼
EMQX Cloud Serverless Broker (l68ecd8c.ala.us-east-1.emqxsl.com)
        ├──► Eclipse Mosquitto CLI & Wireshark (Port 8883, emqxsl-ca.crt)
        │
========╪======== Residential NAT / Firewall (Outbound TLS 1.3 Only) ========
        │
        │  Outbound MQTT v5.0 over TCP/TLS 1.3 (Port 8883)
        ▼
Local Lightbulb Bridge (bridge.py — Client ID: cync_bridge_01)
  • aiomqtt + aiohttp + pycync + python-dotenv
  • Root CA pinning (emqxsl-ca.crt), 5 s auto-reconnect on MqttError
  • Schema validation, 200-ID QoS 1 dedup, 5 s heartbeat, LWT + clean offline
  • 8 s Cync send timeout + 3 s asyncio.Future push confirmation
        │
        │  HTTPS / Async Push Callback (pycync -> Savant/Cync Cloud)
        ▼
Physical GE Cync Full Color Direct Connect A19 Smart Lightbulb
  • Device ID: cync_bulb_01 (9.5 W, 800 lm, 120 V)
```

### Key Architectural Decisions

* **Client-Server via Cloud Broker:** Decouples remote browser sessions from the home LAN; persistent outbound TLS sessions from [`bridge.py`](bridge.py) eliminate inbound residential NAT port-forwarding requirements.
* **MQTT v5.0 + WSS:** MQTT's compact framing minimizes bandwidth overhead compared to HTTP polling while TCP guarantees ordered delivery. WSS on port `8084` lets [`index.html`](index.html) connect directly to EMQX without a separate REST middleware server.
* **Decomposed Latency Telemetry:** [`index.html`](index.html) isolates browser-to-broker `PUBACK` transit (`m-puback`), bridge-to-Cync cloud round trip (`m-bridge`), and end-to-end click-to-confirmation RTT (`m-rtt`) plus a 10-trial rolling average (`m-avg`).

---

## Repository Structure (`main`)

```text
Smart-Home-System---ELEE-4860/
├── .gitignore       # Excludes .env and .venv/ from version control
├── README.md        # Project overview, architecture, code reference, and test guide
├── bridge.py        # Asynchronous Python MQTT v5.0 <-> GE Cync cloud bridge
├── emqxsl-ca.crt    # DigiCert Global Root G2 CA certificate for EMQX Cloud TLS 1.3
└── index.html       # Single-file responsive web dashboard (HTML/CSS/JS + MQTT.js v5.10.1)
```

---

## MQTT v5.0 Protocol & Topic Specification

All traffic routes through **EMQX Cloud Serverless** (`l68ecd8c.ala.us-east-1.emqxsl.com`) with username/password ACL authentication, **TCP/TLS 1.3** on port `8883` ([`bridge.py`](bridge.py) and Mosquitto CLI), and **WSS** on port `8084` ([`index.html`](index.html)).

| Topic | Publisher | Subscriber(s) | QoS | Retain | Purpose |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `home/room1/bulb/set` | Web Dashboard / CLI | `bridge.py` | `1` | `false` | Sends `ON`/`OFF` power, `brightness` (`1–100`), and `rgb` commands |
| `home/room1/bulb/status` | `bridge.py` | Web Dashboard / CLI | `1` | `true` | Publishes bulb state, `ack_status`, `latency_ms`, and `timestamp` |
| `home/room1/bulb/bridge` | `bridge.py` / Broker LWT | Web Dashboard / CLI | `1` | `true` | Publishes `"online"` on connect and `"offline"` on LWT or clean `Ctrl+C` exit |
| `home/room1/bulb/heartbeat` | `bridge.py` | Web Dashboard | `0` | `false` | Live 5 s pulse (`ts`, `bulb_online`, `bulb_wifi`); UI disables controls if silent `> 12 s` |
| `home/room1/bulb/info` | `bridge.py` | Web Dashboard | `1` | `true` | Retained bulb metadata (`name`, `cync_id`, `mac`, `model`, `rated_watts`, etc.) |

---

## JSON Message Schemas & Validation

### 1. Command Payload (`home/room1/bulb/set`)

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

* **Required fields:** `msg_id` (unique string), `device_id` (must match configured `DEVICE_ID`, default `"cync_bulb_01"`), `action` (`"ON"` or `"OFF"`, case-insensitive).
* **Optional fields (used when `action` is `"ON"`):**
  * `brightness`: integer `1`–`100` (if omitted on `ON`, [`bridge.py`](bridge.py) defaults to `bulb.brightness or 100`).
  * `rgb`: 3-element array `[r, g, b]` with each integer `0`–`255`.
  * `timestamp`: integer Unix epoch seconds (sent by [`index.html`](index.html) and CLI test payloads).
* **Validation & Deduplication (`handle_command` in [`bridge.py`](bridge.py)):**
  * Malformed JSON, missing `device_id` or `action`, invalid `action`, out-of-range `brightness`, or invalid `rgb` immediately publishes `ack_status: "rejected"` (`value: null`) to `home/room1/bulb/status` without actuating the bulb.
  * Commands targeting a different `device_id` are logged and silently ignored without publishing a status response.
  * The last `200` processed `msg_id` values are cached in `seen` so QoS 1 redeliveries are ignored safely.

### 2. Telemetry & Acknowledgment Payload (`home/room1/bulb/status`)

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

* **`ack_status` values emitted by [`bridge.py`](bridge.py):**
  * `"confirmed"` — `pycync` triggered `on_cync_update` and resolved the command `asyncio.Future` within `3 s` (`latency_ms` reported).
  * `"unconfirmed"` — `send_to_cync()` succeeded within `8 s`, but Cync did not push a state callback within `3 s`; returns the cached `bulb` state (`latency_ms` reported).
  * `"rejected"` — Payload failed JSON or field validation (`value: null`, `latency_ms: null`).
  * `"error"` — `send_to_cync()` timed out at `8 s` or raised an exception (`value: null`, `latency_ms: null`).
  * `"online"` — Published automatically on bridge startup (`msg_id: "boot"`).
  * `"unsolicited"` — External state change pushed via `on_cync_update` with no matching in-flight command (`msg_id: "state-change"`).
* **`rssi`:** Always `null` because the Savant/Cync cloud API does not expose Wi-Fi RSSI telemetry.

### 3. Bridge Connectivity / LWT (`home/room1/bulb/bridge`)

Plain string payload (`"online"` or `"offline"`, `QoS 1`, `retain: true`). Configured as the broker Last Will and Testament (`aiomqtt.Will`), set to `"online"` on connect, and explicitly published as `"offline"` with a `2 s` timeout during clean shutdown (`Ctrl+C`) because a clean MQTT `DISCONNECT` discards the broker's LWT.

### 4. Bridge Heartbeat (`home/room1/bulb/heartbeat`)

Non-retained pulse published every `5 s` at `QoS 0`:

```json
{
  "ts": 1796050805,
  "bulb_online": true,
  "bulb_wifi": true
}
```

[`index.html`](index.html) ignores retained heartbeat packets (`if (packet && packet.retain) return;`) so stale broker messages cannot falsely mark an inactive bridge as live.

### 5. Bulb Metadata (`home/room1/bulb/info`)

Retained payload published on bridge connection at `QoS 1`:

```json
{
  "name": "Basement Light",
  "cync_id": "1234567890",
  "mac": "AA:BB:CC:DD:EE:FF",
  "model": "Full Color Direct Connect A19 (3in1)",
  "product_id": "...",
  "home_id": "...",
  "capabilities": ["..."],
  "firmware": null,
  "rated_watts": 9.5,
  "lumens": 800,
  "voltage": 120
}
```

---

## Code Components in `main`

### 1. Local MQTT-to-Cync Bridge ([`bridge.py`](bridge.py))

* **Async Architecture:** Runs `aiohttp.ClientSession`, `aiomqtt.Client` (MQTT v5.0, client ID `cync_bridge_01`), and `pycync` inside `asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)`.
* **TLS Pinning:** Validates EMQX Cloud Serverless against [`emqxsl-ca.crt`](emqxsl-ca.crt) (`DigiCert Global Root G2`) via `aiomqtt.TLSParameters(ca_certs=CA)`.
* **Cync Authentication & 2FA:** `cync_login()` authenticates with `CYNC_EMAIL` and `CYNC_PASSWORD`, catches `TwoFactorRequiredError`, prompts in the terminal for the emailed verification code, and initializes `Cync.create(auth)` (with `maybe_await()` handling sync or async `pycync` calls).
* **Device Discovery (`--list`):** Passing `--list` logs into Cync, prints each device's `name`, `device_id`, class name, public methods, and `set_combo` signature, and exits.
* **Command Execution & Confirmation Pipeline:**
  1. Validates the JSON command payload and suppresses mismatched `device_id` or duplicate `msg_id` entries (200-entry `seen` list).
  2. Registers an `asyncio.Future` in `pending[bulb.device_id]` and calls `bulb.turn_off()` or `bulb.set_combo(True, b, None, rgb)` inside an `8 s` `asyncio.wait_for`.
  3. Waits up to `3 s` for `on_cync_update` to resolve the future; publishes `"confirmed"` or `"unconfirmed"` with elapsed `latency_ms` to `home/room1/bulb/status`.
* **Reconnect Loop:** Catches `aiomqtt.MqttError`, resets `mqtt = None`, waits `5 s`, and reconnects automatically.

### 2. Web Dashboard ([`index.html`](index.html))

* **Zero-Build Single File:** Self-contained HTML, responsive CSS (automatic light/dark theme via `prefers-color-scheme`), and vanilla JavaScript loading `mqtt@5.10.1` from jsDelivr over HTTPS.
* **Runtime Credentials (`sessionStorage`):** Stores `host`, `port`, `user`, `pass`, and `dev` in tab-scoped `sessionStorage` (`sh_host`, `sh_port`, `sh_user`, `sh_pass`, `sh_dev`)—never hardcoded in source.
* **WSS Connection & ACL Check:** Connects to `wss://<host>:<port>/mqtt` (`protocolVersion: 5`, `clean: true`, `keepalive: 30`, `reconnectPeriod: 3000`, `connectTimeout: 8000`, random `web_dash_*` client ID), subscribes to `status`, `bridge`, `heartbeat`, and `info` at `QoS 1`, and flags EMQX ACL subscribe denials if any granted QoS is `> 2`.
* **Bridge Watchdog (`checkBridge`):** Evaluates bridge state every `1 s`:
  * **Online (green):** Live non-retained heartbeat received within the last `12 s`.
  * **Checking (amber):** Within the first `8 s` after broker connection before the first heartbeat arrives.
  * **Not running (red):** Silent `> 12 s` or `"offline"` received on `home/room1/bulb/bridge`; immediately disables the power switch and Apply button.
* **Basement Light Controls & Bulb Details (`.info-grid`):**
  * Live color swatch with brightness-scaled glow, `role="switch"` power button, `1–100%` brightness slider, and `#rrggbb` color picker (`send color` checkbox auto-enables on color change).
  * Displays an 11-tile responsive grid (`4` columns desktop, `2` columns at `<= 640 px`): `Name`, `Model`, `Cync ID`, `MAC`, `Online (Cync)`, `Wi-Fi connected`, `Firmware`, `Rated power`, `Rated output`, `Est. draw now` (`rated_watts × brightness / 100` W while online and on), and `Est. energy this session` (`Wh`, integrated every second).
* **3-Step Delivery Pipeline & Latency Breakdown:**
  * Tracks `1 · Published` → `2 · Broker PUBACK` → `3 · Bridge confirmed` with `UI_TIMEOUT = 4000` ms (leaving `1 s` margin past `bridge.py`'s `3 s` wait so `"unconfirmed"` replies arrive cleanly before the UI times out).
  * Displays `m-rtt` (click → confirmation), `m-puback` (publish → broker PUBACK), `m-bridge` (bridge `latency_ms`), and `m-avg` (rolling average of the last 10 confirmed RTTs), plus a 60-entry live Message Log (excluding heartbeats).

---

## Setup & Quick Start

### 1. Run the GE Cync Lightbulb Bridge (`bridge.py`)

Requires **Python 3.12+** (for `asyncio.run(..., loop_factory=asyncio.SelectorEventLoop)`).

1. Create and activate a virtual environment, then install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate      # Windows: .venv\Scripts\activate
   pip install aiohttp aiomqtt python-dotenv pycync
   ```

2. Create a `.env` file in the repository root (already excluded by [`.gitignore`](.gitignore)):
   ```env
   # Required EMQX Cloud & Cync settings
   MQTT_HOST=l68ecd8c.ala.us-east-1.emqxsl.com
   MQTT_USER=your_emqx_username
   MQTT_PASS=your_emqx_password
   CYNC_EMAIL=your_cync_email
   CYNC_PASSWORD=your_cync_password
   CYNC_DEVICE_ID=your_cync_device_id

   # Optional overrides (defaults shown)
   MQTT_PORT=8883
   MQTT_CA=emqxsl-ca.crt
   DEVICE_ID=cync_bulb_01
   BULB_RATED_WATTS=9.5
   # BULB_FIRMWARE=
   ```

3. Discover your Cync device ID (enter the emailed 2FA code if prompted):
   ```bash
   python bridge.py --list
   ```
   Copy the matching `device_id` into `CYNC_DEVICE_ID` in `.env`.

4. Start the live bridge:
   ```bash
   python bridge.py
   ```

### 2. Launch the Web Dashboard (`index.html`)

Open [`index.html`](index.html) directly in a browser, serve it locally from the repository root, or host via GitHub Pages:

```bash
python3 -m http.server 8000
```

Navigate to `http://localhost:8000/index.html`, enter your EMQX username, password, and `Device ID` (`cync_bulb_01`) in the **Connection** panel, and click **Connect**.

---

## Testing & Verification

### Eclipse Mosquitto CLI Tests (Port `8883`, TLS 1.3)

Install the Mosquitto client tools (`brew install mosquitto` on macOS or `sudo apt install mosquitto-clients` on Debian/Ubuntu). Always use a distinct `-i` Client ID (such as `test_cli_monitor` or `test_cli_pub`) so you do not collide with `cync_bridge_01`.

1. **Monitor all live topics (`home/#`):**
   ```bash
   mosquitto_sub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 \
     -u <MQTT_USER> -P <MQTT_PASS> --cafile emqxsl-ca.crt \
     -i test_cli_monitor -t "home/#" -v
   ```

2. **Publish a valid `ON` command with brightness & RGB (verbose QoS 1 handshake):**
   ```bash
   mosquitto_pub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 -d \
     -u <MQTT_USER> -P <MQTT_PASS> --cafile emqxsl-ca.crt \
     -i test_cli_pub -t "home/room1/bulb/set" \
     -m '{"msg_id":"cli-001","device_id":"cync_bulb_01","action":"ON","brightness":75,"rgb":[0,180,255],"timestamp":1796050800}'
   ```
   *Expected:* `PUBACK (Mid: 1, RC:0)` on the publisher, physical bulb turns blue at 75%, and `home/room1/bulb/status` reports `ack_status: "confirmed"` (or `"unconfirmed"` if Cync takes `> 3 s`). Re-publishing the exact same `msg_id` (`"cli-001"`) is deduplicated by `bridge.py` without re-actuating.

3. **Verify invalid schema rejection & mismatched `device_id` handling:**
   ```bash
   # Out-of-range brightness -> expect ack_status: "rejected"
   mosquitto_pub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 \
     -u <MQTT_USER> -P <MQTT_PASS> --cafile emqxsl-ca.crt \
     -i test_cli_pub -t "home/room1/bulb/set" \
     -m '{"msg_id":"cli-bad-1","device_id":"cync_bulb_01","action":"ON","brightness":250}'

   # Mismatched device_id -> silently ignored by bridge.py
   mosquitto_pub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 \
     -u <MQTT_USER> -P <MQTT_PASS> --cafile emqxsl-ca.crt \
     -i test_cli_pub -t "home/room1/bulb/set" \
     -m '{"msg_id":"cli-other-1","device_id":"wrong_bulb","action":"OFF"}'
   ```

4. **Verify LWT, clean shutdown, & 12 s watchdog:**
   * Press `Ctrl+C` in `bridge.py` (`"offline"` published immediately to `home/room1/bulb/bridge`) or drop network connectivity (broker triggers LWT `"offline"` and `index.html`'s heartbeat watchdog marks the bridge `not running` after `12 s` and disables controls).

5. **Benchmark same-network vs. external-network latency:**
   * Execute 10+ ON/OFF/color trials from the same Wi-Fi network as `bridge.py`, then 10+ from an external network (e.g., cellular hotspot), comparing `m-puback`, `m-bridge`, `m-rtt`, and rolling 10-trial `m-avg` in `index.html`.

### Wireshark TLS 1.3 Inspection

Filter traffic on the active network interface with:

```text
tcp.port == 8883 || tcp.port == 8084
```

Verify `TLSv1.3 Client Hello` with SNI `l68ecd8c.ala.us-east-1.emqxsl.com`, `x25519` key exchange, and encrypted `TLSv1.3 Application Data` with zero plaintext credentials or JSON payloads exposed on the wire.

---

## Security & Credential Hygiene

* [`.gitignore`](.gitignore) excludes `.env` and `.venv/` so EMQX and Cync credentials never enter Git.
* [`index.html`](index.html) prompts for EMQX credentials at runtime and stores them only in tab-scoped `sessionStorage`.
* [`bridge.py`](bridge.py) pins [`emqxsl-ca.crt`](emqxsl-ca.crt) for TLS 1.3 certificate validation and handles Cync emailed 2FA interactively at login.

---

## References

1. OASIS Standard, *MQTT Version 5.0* — [docs.oasis-open.org/mqtt/mqtt/v5.0/mqtt-v5.0.html](https://docs.oasis-open.org/mqtt/mqtt/v5.0/mqtt-v5.0.html)
2. IEEE Xplore Document `7814989` — [ieeexplore.ieee.org/document/7814989](https://ieeexplore.ieee.org/document/7814989)
3. MDPI *Sensors* 2023, 23(9), 4459 — [mdpi.com/1424-8220/23/9/4459](https://www.mdpi.com/1424-8220/23/9/4459)
