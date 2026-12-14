"""bridge.py - EMQX (MQTT v5 / TLS 1.3) <-> Cync cloud bridge"""
# ==============================================================================
# SYSTEM OVERVIEW — HOW bridge.py FITS INTO THE WHOLE SMART HOME SYSTEM
# ==============================================================================
# In plain terms: think of bridge.py as the "home translator" running on a
# computer inside your house behind your Wi-Fi router (residential NAT firewall).
# Because home routers block strangers on the internet from initiating incoming
# connections to devices inside your house, bridge.py reaches OUTWARD over an
# encrypted TCP/TLS 1.3 connection (port 8883) to our cloud MQTT broker (EMQX
# Cloud Serverless). That persistent outbound tunnel lets the remote webpage
# (index.html) control the physical GE Cync A19 smart lightbulb and receive
# live state, heartbeat, and latency telemetry from anywhere without needing
# manual router port forwarding.

# ==============================================================================
# SECTION 1: LIBRARY IMPORTS & LOGGING SETUP
# ==============================================================================
# Loads Python's built-in tools (concurrency, JSON parsing, clocks, env vars)
# plus external packages for MQTT v5.0 (aiomqtt), async HTTP (aiohttp), .env
# secrets (python-dotenv), and GE Cync bulb control (pycync).

# Standard library imports:
# - asyncio: lets MQTT listening, 5 s heartbeats, and Cync calls run concurrently
# - inspect: checks if pycync calls are awaitable and prints --list signatures
# - json:    converts MQTT message strings to/from Python dicts
# - logging: prints timestamped terminal logs for monitoring and debugging
# - os:      reads secret keys and settings from environment variables
# - sys:     reads command-line arguments like "--list"
# - time:    provides Unix timestamps and monotonic stopwatch clocks for RTT
import asyncio, inspect, json, logging, os, sys, time
# aiohttp gives pycync an async HTTPS pool; aiomqtt speaks MQTT v5.0 over TLS 1.3
import aiohttp, aiomqtt
# Loads private settings from the local .env file into os.environ
from dotenv import load_dotenv
# Unofficial GE Cync SDK: Auth handles login/2FA; Cync discovers/controls bulbs
from pycync import Auth, Cync

# Read .env immediately so MQTT_* and CYNC_* credentials exist before Section 2
load_dotenv()
# Format terminal logs with timestamp + severity level; hide noisy DEBUG output
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
# Create a named logger ("bridge") so every log line identifies this script
log = logging.getLogger("bridge")


# ==============================================================================
# SECTION 2: CONFIGURATION, MQTT TOPIC CONTRACT, & SHARED RUNTIME STATE
# ==============================================================================
# Reads credentials from .env, defines the exact MQTT topic names shared across
# bridge.py, index.html, and Mosquitto CLI tests, and sets up shared globals
# that match commands to Cync callbacks and filter out QoS 1 duplicate retries.

# EMQX broker hostname (required) and TLS port (defaults to 8883) from .env
HOST, PORT = os.environ["MQTT_HOST"], int(os.getenv("MQTT_PORT", "8883"))
# EMQX broker ACL username and password used inside the encrypted CONNECT packet
USER, PASS = os.environ["MQTT_USER"], os.environ["MQTT_PASS"]
# Path to the pinned Root CA cert verifying EMQX's TLS 1.3 server identity
CA = os.getenv("MQTT_CA", "emqxsl-ca.crt")
# Internal device ID inside your GE Cync account pointing to the physical bulb
TARGET_ID = os.environ["CYNC_DEVICE_ID"]
# Logical device_id shared in JSON messages with index.html ("cync_bulb_01")
DEVICE_ID = os.getenv("DEVICE_ID", "cync_bulb_01")

# Inbound command topic: index.html and Mosquitto CLI publish commands here
T_SET = "home/room1/bulb/set"
# Outbound telemetry topic: bridge.py publishes bulb state, ack_status, latency_ms
T_STATUS = "home/room1/bulb/status"
T_LWT = "home/room1/bulb/bridge"       # "online"/"offline" (Last Will & clean exit)

T_HB = "home/room1/bulb/heartbeat"     # live heartbeat every 5 s (not retained)
T_INFO = "home/room1/bulb/info"        # bulb metadata (retained on EMQX)
# Bulb's rated wattage (9.5 W default) used by index.html to estimate power draw
RATED_WATTS = float(os.getenv("BULB_RATED_WATTS", "9.5"))

mqtt = None      # live MQTT client, set by the main loop (None when disconnected)
pending = {}     # cync device id -> asyncio.Future resolved when Cync pushes new state
seen = []        # recent msg_ids (up to 200) so QoS 1 redeliveries are never run twice


# ==============================================================================
# SECTION 3: HELPER FUNCTIONS (ASYNC ADAPTER & PAYLOAD FORMATTERS)
# ==============================================================================
# Small utilities that handle sync-or-async pycync return values and convert
# bulb state and hardware specs into clean dictionaries for JSON telemetry.

# Async adapter function wrapping any pycync return value
async def maybe_await(x):
    # pycync's README omits awaits; this works whether a call is sync or async
    return await x if inspect.isawaitable(x) else x  # Await coroutines; return plain values

# Extracts the bulb's live power, brightness, and RGB color for status replies
def state_of(dev):
    # Returns the "value" dictionary embedded inside home/room1/bulb/status
    return {"on": getattr(dev, "is_on", None),             # True=ON, False=OFF, or None
            "brightness": getattr(dev, "brightness", None),  # Integer 1-100 or None
            "rgb": getattr(dev, "rgb", None)}              # [R, G, B] 0-255 or None

# Builds the static bulb metadata payload published once per connect to T_INFO
def info_of(dev):
    caps = getattr(dev, "capabilities", None)  # Read raw bulb capability flags from pycync
    try:                                       # Try converting iterable capabilities to sorted strings
        caps = sorted(str(c) for c in caps)    # Ensures deterministic JSON-safe list of feature names
    except TypeError:                          # Fallback if capabilities is None or not iterable
        caps = str(caps)                       # Convert to plain string so json.dumps cannot crash
    # Build metadata dict populated into index.html's "Bulb details" 11-tile grid
    return {"name": getattr(dev, "name", None), "cync_id": str(dev.device_id),  # App name & Cync ID
            "mac": getattr(dev, "mac", None),                                   # Bulb Wi-Fi MAC address
            "model": "Full Color Direct Connect A19 (3in1)",                    # Physical GE Cync bulb model
            "product_id": str(getattr(dev, "product_id", None)),                # GE/Savant product ID
            "home_id": str(getattr(dev, "parent_home_id", None)),               # Parent Cync home ID
            "capabilities": caps,                                               # Normalized capability list
            "firmware": os.getenv("BULB_FIRMWARE") or None,                     # Optional .env firmware tag
            "rated_watts": RATED_WATTS, "lumens": 800, "voltage": 120}          # 9.5 W, 800 lm, 120 V specs


# ==============================================================================
# SECTION 4: LIVENESS HEARTBEAT & STATUS TELEMETRY PUBLISHERS
# ==============================================================================
# Keeps index.html synchronized even when commands aren't being sent:
# - heartbeat() pings EMQX every 5 s (QoS 0, non-retained) to feed the browser's
#   12-second watchdog so silent bridge crashes disable UI controls quickly.
# - publish_status() sends retained QoS 1 status/ack/latency packets so fresh
#   dashboards immediately learn the bulb's last known state.

# Background coroutine launched after connecting to EMQX
async def heartbeat(client, bulb):
    """Tells the dashboard the bridge process is alive (and what Cync reports)."""
    try:                                       # Catch MQTT disconnect errors cleanly
        while True:                            # Loop until the MQTT connection closes or task is cancelled
            # Publish live non-retained pulse to home/room1/bulb/heartbeat
            await client.publish(T_HB, json.dumps({
                "ts": int(time.time()),                                # Current Unix epoch seconds
                "bulb_online": getattr(bulb, "is_online", None),       # Cync cloud bulb online flag
                "bulb_wifi": getattr(bulb, "wifi_connected", None)}), qos=0)  # Wi-Fi flag; QoS 0 = live only
            await asyncio.sleep(5)             # Pause 5 s without blocking command processing
    except aiomqtt.MqttError:                  # Triggered if the broker connection drops mid-publish
        pass   # the main loop notices the dropped connection and reconnects

# Helper that formats and publishes every home/room1/bulb/status JSON packet
async def publish_status(msg_id, ack, state, latency_ms=None):
    # Assemble standard status schema shared with index.html and Mosquitto CLI
    payload = {"msg_id": msg_id, "device_id": DEVICE_ID, "value": state,  # ID, device, state dict/None
               "rssi": None, "ack_status": ack, "latency_ms": latency_ms,  # rssi=None (Cync hides it), ack, ms
               "timestamp": int(time.time())}                             # Current Unix epoch seconds
    # Publish to T_STATUS; default=str safely stringifies any non-JSON types
    await mqtt.publish(T_STATUS, json.dumps(payload, default=str),
                       qos=1, retain=True)     # QoS 1 = PUBACK required; retain = saved for new UIs


# ==============================================================================
# SECTION 5: SAVANT / CYNC CLOUD PUSH CALLBACK
# ==============================================================================
# pycync holds an open channel to Savant/Cync servers and calls on_cync_update()
# whenever the bulb changes state. If handle_command() is waiting on a Future,
# this resolves it ("confirmed"); otherwise it forwards an "unsolicited" update
# (for example, if someone controlled the bulb using the Cync mobile app).

# Callback registered on the Cync client inside main()
async def on_cync_update(update_data):
    """pycync calls this whenever any device's state changes."""
    for dev_id, dev in update_data.items():    # Iterate over each updated device in the Cync push
        fut = pending.get(dev_id)              # Check if handle_command() has an active Future waiting
        if fut and not fut.done():             # If a command is currently waiting for confirmation...
            fut.set_result(dev)                     # answers a command (resolves Future with updated dev)
        elif mqtt and str(dev_id) == TARGET_ID:     # Otherwise, if MQTT is up and update is for our bulb...
            # Push external change (e.g., phone app/wall switch) to index.html immediately
            await publish_status("state-change", "unsolicited", state_of(dev))


# ==============================================================================
# SECTION 6: INBOUND COMMAND HANDLER (VALIDATION, DEDUP, & ACTUATION)
# ==============================================================================
# Runs whenever a command arrives on home/room1/bulb/set:
# 1. Validates JSON syntax, device_id, action (ON/OFF), brightness (1-100), and
#    rgb ([r,g,b] 0-255) before touching the bulb (bad payloads get "rejected").
# 2. Deduplicates msg_id against the last 200 commands so QoS 1 retries don't
#    double-toggle the light.
# 3. Calls pycync (8 s send timeout), waits up to 3 s for Cync push confirmation
#    via asyncio.Future, and reports "confirmed" or "unconfirmed" + latency_ms.

# Processes one raw MQTT message payload from home/room1/bulb/set
async def handle_command(bulb, raw):
    msg_id = "?"                               # Default msg_id if JSON fails before msg_id is parsed
    try:                                       # Begin strict JSON + schema validation
        cmd = json.loads(raw)                  # Parse raw UTF-8 JSON bytes into a Python dict
        msg_id = cmd.get("msg_id", "?")        # Read msg_id (AttributeError if JSON wasn't an object)
        if cmd["device_id"] != DEVICE_ID:      # Verify command targets this bulb (KeyError if missing)
            # Log mismatched device_id so multi-device brokers stay easy to debug
            log.warning("ignored %s: device_id %r != %r", msg_id, cmd["device_id"], DEVICE_ID)
            return                             # Ignore commands for other devices without publishing status
        action = str(cmd["action"]).upper()    # Read required "action" and normalize case ("on" -> "ON")
        if action not in ("ON", "OFF"):        # Only ON and OFF actions are permitted
            raise ValueError("action must be ON or OFF")  # Reject unsupported action strings
        # Read optional brightness and rgb fields (both are None if omitted)
        brightness, rgb = cmd.get("brightness"), cmd.get("rgb")
        # If brightness is provided, enforce integer range 1..100
        if brightness is not None and not 1 <= int(brightness) <= 100:
            raise ValueError("brightness must be 1-100")  # Reject out-of-range brightness
        # If rgb is provided, verify exactly 3 channels and each integer 0..255
        if rgb is not None and (len(rgb) != 3 or
                                not all(0 <= int(c) <= 255 for c in rgb)):
            raise ValueError("rgb must be [r,g,b], each 0-255")  # Reject invalid rgb arrays
    except (ValueError, KeyError, TypeError, AttributeError) as e:  # Catch bad JSON, missing keys, or bad values
        log.warning("rejected %s: %s", msg_id, e)  # Record why validation rejected the message
        await publish_status(msg_id, "rejected", None)  # Reply ack_status="rejected" with value=None
        return                                 # Exit without actuating the bulb

    if msg_id in seen:                         # Check rolling cache for duplicate QoS 1 deliveries
        log.info("duplicate %s ignored", msg_id)  # Log ignored redelivery
        return                                 # Do not re-run an already-executed command
    # Append msg_id and trim list so only the last 200 msg_ids remain in memory
    seen.append(msg_id); del seen[:-200]

    t0 = time.monotonic()                      # Start monotonic stopwatch for bridge->Cync latency_ms
    # Create an asyncio.Future that on_cync_update() fills when Cync confirms
    fut = asyncio.get_running_loop().create_future()
    pending[bulb.device_id] = fut              # Register Future under Cync device_id before sending
    try:                                       # Dispatch command to Cync with timeouts and error recovery
        # Inner coroutine calling turn_off() or set_combo() on pycync
        async def send_to_cync():
            if action == "OFF":                # OFF branch: switch bulb off
                await maybe_await(bulb.turn_off())  # Send power-off command via pycync
            else:                              # ON branch: apply brightness and optional RGB color
                # Use requested brightness, or keep bulb's current brightness (fallback 100)
                b = int(brightness) if brightness is not None else (bulb.brightness or 100)
                # Send combined power/brightness/color command (color temp stays None)
                await maybe_await(bulb.set_combo(
                    True, b, None, tuple(int(c) for c in rgb) if rgb else None))

        await asyncio.wait_for(send_to_cync(), timeout=8)  # Abort if pycync HTTP/socket send takes > 8 s
        try:                                   # Wait up to 3 s for on_cync_update() to resolve Future
            dev = await asyncio.wait_for(fut, timeout=3)   # plan's 3 s UI timeout
            ack = "confirmed"                  # Cync cloud pushed back updated bulb state in time
        except asyncio.TimeoutError:           # Send worked, but push confirmation didn't arrive in 3 s
            dev, ack = bulb, "unconfirmed"     # Return cached bulb state with ack_status="unconfirmed"
        # Publish final status + measured bridge->Cync round-trip time in ms
        await publish_status(msg_id, ack, state_of(dev),
                             round((time.monotonic() - t0) * 1000))
    except asyncio.TimeoutError:               # Fires if send_to_cync() hung past the 8-second timeout
        # Log Cync command channel timeout and send ack_status="error"
        log.error("pycync call did not finish in 8 s - Cync command channel not responding")
        await publish_status(msg_id, "error", None)  # Notify UI that command failed
    except Exception:                          # Catch any unexpected Cync/network error safely
        log.exception("command %s failed", msg_id)  # Print full stack trace to console
        await publish_status(msg_id, "error", None)  # Notify UI of failure without crashing bridge
    finally:                                   # Always runs after success, timeout, or exception
        pending.pop(bulb.device_id, None)      # Clear pending Future so next command starts cleanly


# ==============================================================================
# SECTION 7: CYNC CLOUD AUTHENTICATION & TWO-FACTOR (2FA) HANDLER
# ==============================================================================
# Signs into the Savant/Cync cloud using CYNC_EMAIL and CYNC_PASSWORD from .env.
# If Cync challenges with an emailed 2FA verification code, prompts the user in
# the terminal and completes authentication before starting MQTT.

# Authenticates via pycync.Auth and returns an active Cync controller object
async def cync_login(session):
    # Create Auth helper using shared aiohttp session and Cync credentials
    auth = Auth(session, username=os.environ["CYNC_EMAIL"],
                password=os.environ["CYNC_PASSWORD"])
    try:                                       # Attempt standard email/password login
        await maybe_await(auth.login())        # Send login request to Cync cloud
    except Exception as e:                     # Inspect login error to see if 2FA code is required
        if type(e).__name__ != "TwoFactorRequiredError":  # Re-raise real auth/network failures
            raise                              # Stop startup if login failed for non-2FA reasons
        # Prompt terminal operator to enter the 6-digit code emailed by Cync
        code = input("Cync emailed you a code - enter it: ").strip()
        await maybe_await(auth.login(code))    # Finish Cync login with the 2FA code
    return await maybe_await(Cync.create(auth))  # Initialize and return authenticated Cync API client


# ==============================================================================
# SECTION 8: MAIN EVENT LOOP, TLS/LWT MQTT SESSION, & RECONNECT LIFECYCLE
# ==============================================================================
# Connects all components end-to-end:
# 1. Authenticates with Cync and supports "--list" to inspect bulb IDs.
# 2. Configures TLS 1.3 Root CA pinning (emqxsl-ca.crt) and MQTT v5.0 Last Will
#    & Testament ("offline" on home/room1/bulb/bridge).
# 3. Loops forever with a 5 s reconnect backoff: connects outbound through NAT,
#    announces "online", publishes retained bulb metadata + boot status, starts
#    heartbeat(), streams commands, and sends explicit "offline" on Ctrl+C exit.

# Main async entrypoint launched by asyncio.run() at the bottom
async def main():
    global mqtt                                # Allow assigning the live client to global mqtt
    async with aiohttp.ClientSession() as session:  # Open shared HTTPS session pool for Cync calls
        cync = await cync_login(session)       # Sign into Cync cloud (with interactive 2FA if needed)
        devices = cync.get_devices()           # Fetch all devices in the Cync account

        if "--list" in sys.argv:                     # Step 5 helper
            for d in devices:                  # Loop over every device found in Cync account
                # Print friendly name, device_id (for CYNC_DEVICE_ID), and Python class name
                print(getattr(d, "name", None), getattr(d, "device_id", None),
                      type(d).__name__)
                # List public control methods available on the device object
                print("  methods:", [m for m in dir(d) if not m.startswith("_")])
                if hasattr(d, "set_combo"):    # Print exact set_combo parameters for smart bulbs
                    print("  set_combo", inspect.signature(d.set_combo))
            return                             # Exit after printing device list without starting MQTT

        cync.set_update_callback(on_cync_update)  # Attach callback for Cync cloud state pushes
        # Select the specific Cync bulb object matching CYNC_DEVICE_ID from .env
        bulb = next(d for d in devices if str(d.device_id) == TARGET_ID)

        tls = aiomqtt.TLSParameters(ca_certs=CA)  # Pin emqxsl-ca.crt to verify EMQX's TLS 1.3 cert
        # Configure broker LWT: if bridge drops unexpectedly, EMQX publishes "offline"
        will = aiomqtt.Will(T_LWT, "offline", qos=1, retain=True)
        while True:                                  # auto-reconnect to EMQX
            try:                               # Keep persistent outbound TLS 1.3 MQTT v5.0 session open
                # Connect outbound across residential NAT using unique ID "cync_bridge_01"
                async with aiomqtt.Client(
                        HOST, PORT, username=USER, password=PASS,
                        identifier="cync_bridge_01", tls_params=tls, will=will,
                        protocol=aiomqtt.ProtocolVersion.V5) as client:
                    mqtt = client              # Save active client globally for helpers
                    # Announce bridge is online (retained so dashboards opening later see it)
                    await client.publish(T_LWT, "online", qos=1, retain=True)
                    # Publish static bulb hardware metadata to home/room1/bulb/info (retained)
                    await client.publish(T_INFO, json.dumps(info_of(bulb), default=str),
                                         qos=1, retain=True)
                    await client.subscribe(T_SET, qos=1)  # Subscribe to inbound commands with QoS 1
                    await publish_status("boot", "online", state_of(bulb))  # Send initial bulb state
                    log.info("bridge ready, listening on %s", T_SET)  # Log ready status to console
                    hb = asyncio.create_task(heartbeat(client, bulb))  # Start 5 s heartbeat task
                    try:                       # Process incoming MQTT commands until disconnect
                        async for m in client.messages:  # Yield each message arriving on T_SET
                            await handle_command(bulb, m.payload)  # Validate, dedup, actuate, reply
                    finally:                   # Runs when leaving message loop (including clean Ctrl+C)
                        hb.cancel()            # Stop background heartbeat loop
                        try:   # a clean disconnect (Ctrl+C) discards the Last Will, so say it ourselves
                            await asyncio.wait_for(  # Allow up to 2 s to publish final "offline" notice
                                client.publish(T_LWT, "offline", qos=1, retain=True), 2)
                        except Exception:      # Ignore publish error if TCP/TLS connection already died
                            pass               # Proceed cleanly into reconnect/exit
            except aiomqtt.MqttError as e:     # Triggered on Wi-Fi loss, broker drop, or connect error
                mqtt = None                    # Clear global client while offline
                log.warning("MQTT dropped (%s); retrying in 5 s", e)  # Log outage details
                await asyncio.sleep(5)         # Wait 5 s before reconnecting across NAT

if __name__ == "__main__":                       # Run main() only when executed directly as a script
    # Start asyncio loop with SelectorEventLoop (required for aiomqtt compatibility)
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
