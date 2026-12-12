# Mosquitto CLI Test Suite — ELEE 4860 Smart Home System

This directory contains the command-line test suite used to verify our **EMQX Cloud Serverless** MQTT v5.0 broker, **TLS 1.3** encryption, **QoS 1** delivery, **JSON schema validation**, and **Last Will and Testament (LWT)** behavior for Section 6 integration testing.

> **Note:** We do **not** run a local Mosquitto broker server. Our cloud broker is EMQX Cloud (`l68ecd8c.ala.us-east-1.emqxsl.com`). We only use the `mosquitto_pub` and `mosquitto_sub` client utilities to send, inspect, and validate live MQTT traffic over port `8883`.

---

## 1. Prerequisites & Setup

### A. Install Mosquitto CLI Tools
Choose the command for your operating system:

* **macOS (Homebrew):**
  ```bash
  brew install mosquitto
  ```
* **Ubuntu / Debian / WSL:**
  ```bash
  sudo apt update && sudo apt install -y mosquitto-clients
  ```
* **Windows:**
  Download and run the official installer from [mosquitto.org/download](https://mosquitto.org/download/), then add `C:\Program Files\mosquitto` to your system `PATH` (or run the commands inside WSL / Git Bash).

Verify the installation:
```bash
mosquitto_pub --help | head -n 2
```

### B. Download the EMQX Root CA Certificate
1. Log in to the **EMQX Cloud Console** and open our Serverless deployment.
2. Go to **Overview** in the left sidebar and click **Download CA Certificate**.
3. Save `emqxsl-ca.crt` into this `tests/` directory (or pass its path to the script).

> **Security Reminder:** Never commit your EMQX passwords to GitHub. Pass credentials at runtime using environment variables or interactive prompts.

---

## 2. What Every Command Flag Does

Every flag in our test commands maps directly to a project networking requirement:

| Flag | Value | Purpose |
| :--- | :--- | :--- |
| `-h` | `l68ecd8c.ala.us-east-1.emqxsl.com` | Target EMQX Cloud Serverless broker hostname. |
| `-p` | `8883` | Standard MQTT-over-TLS port (encrypted). |
| `--cafile` | `emqxsl-ca.crt` | Root CA certificate used to verify EMQX's identity and establish a TLS 1.3 tunnel. |
| `-V` | `5` | Forces MQTT protocol version **5.0**. |
| `-q` | `1` | Enforces **QoS 1** (At Least Once), requiring `PUBACK` confirmation. |
| `-u` / `-P` | `edge_hub_01` / `<password>` | Authenticates the client inside the encrypted `CONNECT` packet. |
| `-i` | `test_cli_01` | Assigns a unique MQTT Client ID. |
| `-t` | `home/room1/led/set` | Target MQTT topic to publish to or subscribe to. |
| `-m` | `'{"action":"ON",...}'` | JSON payload string (used with `mosquitto_pub`). |
| `-r` | *(flag)* | Sets the **retain** bit so EMQX stores the latest message for new subscribers (`home/status` and `home/room1/led/status`). |
| `-v` | *(flag)* | Verbose mode: prints the topic name alongside each received payload. |

### Avoiding Client ID Collisions
EMQX only allows **one active connection per Client ID**. If the ESP32 is online as `edge_hub_01`, running a Mosquitto command with `-i edge_hub_01` will immediately kick the ESP32 offline. Always use a distinct Client ID (such as `test_cli_sub` or `test_cli_pub`) when the ESP32 is powered on.

---

## 3. Running the Automated Test Script

Make the helper script executable (macOS / Linux / Git Bash):
```bash
chmod +x tests/mosquitto_test_suite.sh
```

Set your EMQX password in your terminal session (it will not be saved to any file):
```bash
export MQTT_PASS="YOUR_EMQX_PASSWORD"
```

Run any test command:
```bash
# Watch all smart home topics in real time (keep open in Terminal 1)
./tests/mosquitto_test_suite.sh monitor

# Send valid ON and OFF commands to the ESP32 (Terminal 2)
./tests/mosquitto_test_suite.sh on
./tests/mosquitto_test_suite.sh off

# Send malformed JSON to verify ESP32 returns ERR_INVALID_SCHEMA
./tests/mosquitto_test_suite.sh invalid-json

# Simulate LWT OFFLINE and ONLINE hub status transitions on the web dashboard
./tests/mosquitto_test_suite.sh lwt-offline
./tests/mosquitto_test_suite.sh lwt-online
```

---

## 4. Manual Test Reference (Section 6 Integration Tests)

If you prefer running commands manually (or on Windows PowerShell), use the exact commands below. Replace `YOUR_PASSWORD` with your EMQX password.

### Test 1: Live Traffic Monitor (All Topics)
Subscribes to `home/#` to verify command delivery, ESP32 telemetry acknowledgments, and LWT status updates in one window:
```bash
mosquitto_sub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 \
  -u edge_hub_01 -P YOUR_PASSWORD --cafile emqxsl-ca.crt \
  -i test_cli_monitor -t "home/#" -v
```

### Test 2: Valid Command Delivery (`ON`)
Publishes a schema-compliant command to `home/room1/led/set` (`retain = false`):
```bash
mosquitto_pub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 \
  -u edge_hub_01 -P YOUR_PASSWORD --cafile emqxsl-ca.crt \
  -i test_cli_pub -t "home/room1/led/set" \
  -m '{"msg_id":"cli-test-01","device_id":"led_01","action":"ON","timestamp":1796050800}'
```
**Expected Result:** The ESP32 turns on `GPIO 2` and publishes `{"msg_id":"cli-test-01","device_id":"led_01","value":"ON","rssi":...,"ack_status":"OK"}` to `home/room1/led/status`.

### Test 3: Malformed JSON / Invalid Schema Handling
Publishes a payload missing the required `action` key to verify the ESP32 rejects invalid inputs without toggling hardware:
```bash
mosquitto_pub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 \
  -u edge_hub_01 -P YOUR_PASSWORD --cafile emqxsl-ca.crt \
  -i test_cli_pub -t "home/room1/led/set" \
  -m '{"msg_id":"bad-test-01","device_id":"led_01","timestamp":1796050805}'
```
**Expected Result:** The ESP32 ignores actuation and responds on `home/room1/led/status` with `"ack_status":"ERR_INVALID_SCHEMA"`.

### Test 4: LWT `OFFLINE` & `ONLINE` Dashboard Verification
Simulates an unexpected hub disconnect so you can verify the web dashboard's red **Hub Offline (LWT)** badge and alert banner:
```bash
# Trigger OFFLINE badge
mosquitto_pub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 -r \
  -u edge_hub_01 -P YOUR_PASSWORD --cafile emqxsl-ca.crt \
  -i test_cli_lwt -t "home/status" \
  -m '{"device_id":"edge_hub_01","status":"OFFLINE","timestamp":1796050815}'

# Restore ONLINE badge
mosquitto_pub -h l68ecd8c.ala.us-east-1.emqxsl.com -p 8883 -V 5 -q 1 -r \
  -u edge_hub_01 -P YOUR_PASSWORD --cafile emqxsl-ca.crt \
  -i test_cli_lwt -t "home/status" \
  -m '{"device_id":"edge_hub_01","status":"ONLINE","timestamp":1796050820}'
```

---

## 5. Wireshark Verification Tip
When running these tests for Section 6 benchmarking, capture traffic on your active Wi-Fi interface in Wireshark using the display filter:
```text
tcp.port == 8883 || tcp.port == 8084
```
Confirm that all MQTT payloads are encrypted inside **TLSv1.3 Application Data** records and no plaintext JSON or credentials appear in the packet bytes.