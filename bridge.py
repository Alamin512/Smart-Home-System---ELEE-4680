"""bridge.py - EMQX (MQTT v5 / TLS 1.3) <-> Cync cloud bridge"""
import asyncio, inspect, json, logging, os, sys, time
import aiohttp, aiomqtt
from dotenv import load_dotenv
from pycync import Auth, Cync

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bridge")


HOST, PORT = os.environ["MQTT_HOST"], int(os.getenv("MQTT_PORT", "8883"))
USER, PASS = os.environ["MQTT_USER"], os.environ["MQTT_PASS"]
CA = os.getenv("MQTT_CA", "emqxsl-ca.crt")
TARGET_ID = os.environ["CYNC_DEVICE_ID"]
DEVICE_ID = os.getenv("DEVICE_ID", "cync_bulb_01")

T_SET = "home/room1/bulb/set"
T_STATUS = "home/room1/bulb/status"
T_LWT = "home/room1/bulb/bridge"       # "online"/"offline" (Last Will)

T_HB = "home/room1/bulb/heartbeat"     # live heartbeat every 5 s (not retained)
T_INFO = "home/room1/bulb/info"        # bulb metadata (retained)
RATED_WATTS = float(os.getenv("BULB_RATED_WATTS", "9.5"))

mqtt = None      # live MQTT client, set by the main loop
pending = {}     # cync device id -> Future resolved when Cync reports new state
seen = []        # recent msg_ids (QoS 1 can redeliver duplicates)


async def maybe_await(x):
    # pycync's README omits awaits; this works whether a call is sync or async
    return await x if inspect.isawaitable(x) else x


def state_of(dev):
    return {"on": getattr(dev, "is_on", None),
            "brightness": getattr(dev, "brightness", None),
            "rgb": getattr(dev, "rgb", None)}


def info_of(dev):
    caps = getattr(dev, "capabilities", None)
    try:
        caps = sorted(str(c) for c in caps)
    except TypeError:
        caps = str(caps)
    return {"name": getattr(dev, "name", None), "cync_id": str(dev.device_id),
            "mac": getattr(dev, "mac", None),
            "model": "Full Color Direct Connect A19 (3in1)",
            "product_id": str(getattr(dev, "product_id", None)),
            "home_id": str(getattr(dev, "parent_home_id", None)),
            "color_mode": str(getattr(dev, "color_mode", None)),
            "capabilities": caps,
            "firmware": os.getenv("BULB_FIRMWARE") or None,
            "rated_watts": RATED_WATTS, "lumens": 800, "voltage": 120}


async def heartbeat(client, bulb):
    """Tells the dashboard the bridge process is alive (and what Cync reports)."""
    try:
        while True:
            await client.publish(T_HB, json.dumps({
                "ts": int(time.time()),
                "bulb_online": getattr(bulb, "is_online", None),
                "bulb_wifi": getattr(bulb, "wifi_connected", None)}), qos=0)
            await asyncio.sleep(5)
    except aiomqtt.MqttError:
        pass   # the main loop notices the dropped connection and reconnects


async def publish_status(msg_id, ack, state, latency_ms=None):
    payload = {"msg_id": msg_id, "device_id": DEVICE_ID, "value": state,
               "rssi": None, "ack_status": ack, "latency_ms": latency_ms,
               "timestamp": int(time.time())}
    await mqtt.publish(T_STATUS, json.dumps(payload, default=str),
                       qos=1, retain=True)


async def on_cync_update(update_data):
    """pycync calls this whenever any device's state changes."""
    for dev_id, dev in update_data.items():
        fut = pending.get(dev_id)
        if fut and not fut.done():
            fut.set_result(dev)                     # answers a command
        elif mqtt and str(dev_id) == TARGET_ID:
            await publish_status("state-change", "unsolicited", state_of(dev))


async def handle_command(bulb, raw):
    msg_id = "?"
    try:
        cmd = json.loads(raw)
        msg_id = cmd.get("msg_id", "?")
        if cmd["device_id"] != DEVICE_ID:
            log.warning("ignored %s: device_id %r != %r", msg_id, cmd["device_id"], DEVICE_ID)
            return
        action = str(cmd["action"]).upper()
        if action not in ("ON", "OFF"):
            raise ValueError("action must be ON or OFF")
        brightness, rgb = cmd.get("brightness"), cmd.get("rgb")
        if brightness is not None and not 1 <= int(brightness) <= 100:
            raise ValueError("brightness must be 1-100")
        if rgb is not None and (len(rgb) != 3 or
                                not all(0 <= int(c) <= 255 for c in rgb)):
            raise ValueError("rgb must be [r,g,b], each 0-255")
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        log.warning("rejected %s: %s", msg_id, e)
        await publish_status(msg_id, "rejected", None)
        return

    if msg_id in seen:
        log.info("duplicate %s ignored", msg_id)
        return
    seen.append(msg_id); del seen[:-200]

    t0 = time.monotonic()
    fut = asyncio.get_running_loop().create_future()
    pending[bulb.device_id] = fut
    try:
        async def send_to_cync():
            if action == "OFF":
                await maybe_await(bulb.turn_off())
            else:
                b = int(brightness) if brightness is not None else (bulb.brightness or 100)
                await maybe_await(bulb.set_combo(
                    True, b, None, tuple(int(c) for c in rgb) if rgb else None))

        await asyncio.wait_for(send_to_cync(), timeout=8)
        try:
            dev = await asyncio.wait_for(fut, timeout=3)   # plan's 3 s UI timeout
            ack = "confirmed"
        except asyncio.TimeoutError:
            dev, ack = bulb, "unconfirmed"
        await publish_status(msg_id, ack, state_of(dev),
                             round((time.monotonic() - t0) * 1000))
    except asyncio.TimeoutError:
        log.error("pycync call did not finish in 8 s - Cync command channel not responding")
        await publish_status(msg_id, "error", None)
    except Exception:
        log.exception("command %s failed", msg_id)
        await publish_status(msg_id, "error", None)
    finally:
        pending.pop(bulb.device_id, None)


async def cync_login(session):
    auth = Auth(session, username=os.environ["CYNC_EMAIL"],
                password=os.environ["CYNC_PASSWORD"])
    try:
        await maybe_await(auth.login())
    except Exception as e:
        if type(e).__name__ != "TwoFactorRequiredError":
            raise
        code = input("Cync emailed you a code - enter it: ").strip()
        await maybe_await(auth.login(code))
    return await maybe_await(Cync.create(auth))


async def main():
    global mqtt
    async with aiohttp.ClientSession() as session:
        cync = await cync_login(session)
        devices = cync.get_devices()

        if "--list" in sys.argv:                     # Step 5 helper
            for d in devices:
                print(getattr(d, "name", None), getattr(d, "device_id", None),
                      type(d).__name__)
                print("  methods:", [m for m in dir(d) if not m.startswith("_")])
                if hasattr(d, "set_combo"):
                    print("  set_combo", inspect.signature(d.set_combo))
            return

        cync.set_update_callback(on_cync_update)
        bulb = next(d for d in devices if str(d.device_id) == TARGET_ID)

        tls = aiomqtt.TLSParameters(ca_certs=CA)
        will = aiomqtt.Will(T_LWT, "offline", qos=1, retain=True)
        while True:                                  # auto-reconnect to EMQX
            try:
                async with aiomqtt.Client(
                        HOST, PORT, username=USER, password=PASS,
                        identifier="cync_bridge_01", tls_params=tls, will=will,
                        protocol=aiomqtt.ProtocolVersion.V5) as client:
                    mqtt = client
                    await client.publish(T_LWT, "online", qos=1, retain=True)
                    await client.publish(T_INFO, json.dumps(info_of(bulb), default=str),
                                         qos=1, retain=True)
                    await client.subscribe(T_SET, qos=1)
                    await publish_status("boot", "online", state_of(bulb))
                    log.info("bridge ready, listening on %s", T_SET)
                    hb = asyncio.create_task(heartbeat(client, bulb))
                    try:
                        async for m in client.messages:
                            await handle_command(bulb, m.payload)
                    finally:
                        hb.cancel()
                        try:   # a clean disconnect (Ctrl+C) discards the Last Will, so say it ourselves
                            await asyncio.wait_for(
                                client.publish(T_LWT, "offline", qos=1, retain=True), 2)
                        except Exception:
                            pass
            except aiomqtt.MqttError as e:
                mqtt = None
                log.warning("MQTT dropped (%s); retrying in 5 s", e)
                await asyncio.sleep(5)

if __name__ == "__main__":
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)