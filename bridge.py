#
"""bridge.py - EMQX (MQTT v5 / TLS 1.3) <-> Cync cloud bridge"""
import asyncio, inspect, json, logging, os, sys, time
import aiohttp, aiomqtt
from dotenv import load_dotenv
from pycync import Auth, Cync

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bridge")

#EMQX broker hostname  and TLS port (defaults to 8883) from .env
HOST, PORT = os.environ["MQTT_HOST"], int(os.getenv("MQTT_PORT", "8883"))
#EMQX broker username and password used inside the encrypted CONNECT packet in order to connect
USER, PASS = os.environ["MQTT_USER"], os.environ["MQTT_PASS"]
#Path to the CA cert verifying EMQX's TLS 1.3 server identity
CA = os.getenv("MQTT_CA", "emqxsl-ca.crt")
#Internal device ID inside GE Cync account pointing to the physical bulb
TARGET_ID = os.environ["CYNC_DEVICE_ID"]
#Device_id shared in JSON messages with index.html ("cync_bulb_01")
DEVICE_ID = os.getenv("DEVICE_ID", "cync_bulb_01")

#So that dashboard (index.html) can publish JSON commands here
T_SET = "home/room1/bulb/set"
#Bridge publishes command acknowledgments and bulb state here (retained, so new dashboards see the last state)
T_STATUS = "home/room1/bulb/status"
#Bridge availability, "online" at startup and "offline" via shutdown or MQTT Last Will
T_LWT = "home/room1/bulb/bridge"

#Live heartbeat every 5 s (not retained)
T_HB = "home/room1/bulb/heartbeat"    
T_INFO = "home/room1/bulb/info"        

RATED_WATTS = float(os.getenv("BULB_RATED_WATTS", "9.5"))

#live MQTT client, set by the main loop
mqtt = None      

#cync device id -> Future resolved when Cync reports new state
pending = {}     

#recent msg_ids (QoS 1 can redeliver duplicates)
seen = []        


async def maybe_await(x):
    # pycync's README omits awaits; this works whether a call is sync or async
    return await x if inspect.isawaitable(x) else x


#Turns a pycync bulb object into a small dict describing its current state.
def state_of(dev):
    return {"on": getattr(dev, "is_on", None),
            "brightness": getattr(dev, "brightness", None),
            "rgb": getattr(dev, "rgb", None)}


#Builds the bulb "details" dict that the dashboard's Bulb Details card displays.
def info_of(dev):
    caps = getattr(dev, "capabilities", None)
    try:
        #Convert every flag to text and sort, so the result is JSON-friendly and stable.
        caps = sorted(str(c) for c in caps)
    except TypeError:
        caps = str(caps)
    #The dict below becomes the JSON published on the info topic.
    return {"name": getattr(dev, "name", None), "cync_id": str(dev.device_id),
            "mac": getattr(dev, "mac", None),
            "model": "Full Color Direct Connect A19 (3in1)",
            "product_id": str(getattr(dev, "product_id", None)),
            "home_id": str(getattr(dev, "parent_home_id", None)),
            "capabilities": caps,
            "firmware": os.getenv("BULB_FIRMWARE") or None,
            "rated_watts": RATED_WATTS, "lumens": 800, "voltage": 120}


#Acts as a way to tell the dashboard that this script is alive.
async def heartbeat(client, bulb):
    """Tells the dashboard the bridge process is alive (and what Cync reports)."""
    try:
        while True:
            #Publish a small JSON message on the heartbeat topic.
            await client.publish(T_HB, json.dumps({
                "ts": int(time.time()),
                "bulb_online": getattr(bulb, "is_online", None),
                "bulb_wifi": getattr(bulb, "wifi_connected", None)}), qos=0)
            await asyncio.sleep(5)
    except aiomqtt.MqttError:
        #The main loop notices the dropped connection and reconnects
        pass   


#Publishes a result/state message to the status topic that the dashboard watches.
async def publish_status(msg_id, ack, state, latency_ms=None):
    #Build the message dict. These field names match telemetry schema.
    payload = {"msg_id": msg_id, "device_id": DEVICE_ID, "value": state,
               "rssi": None, "ack_status": ack, "latency_ms": latency_ms,
               "timestamp": int(time.time())}
    #Convert to JSON text and publish. default=str stringifies anything JSON cannot encode.
    #qos=1: delivered at least once and that the broker sends a PUBACK.
    await mqtt.publish(T_STATUS, json.dumps(payload, default=str),
                       qos=1, retain=True)


#Callback that pycync runs whenever the Cync cloud reports a device state change.
async def on_cync_update(update_data):
    """pycync calls this whenever any device's state changes."""
    for dev_id, dev in update_data.items():
        #Determines if a command currently waiting for a confirmation from this device
        fut = pending.get(dev_id)
        if fut and not fut.done():
            #If it is waiting for a command, which sets the handle_command to report "confirmed" to Cync bulb as an acknowledgment
            fut.set_result(dev)       
            #if it is not wating for a command, but our bulb and MQTT are connected (meaning someone used the Cync app or turned the lamp off)             
        elif mqtt and str(dev_id) == TARGET_ID:
            #Then display it on the dashboard
            await publish_status("state-change", "unsolicited", state_of(dev))

#This should run every time a command message is received oon the "set" topic 
async def handle_command(bulb, raw):
    msg_id = "?"
    try:
        #Parse and validate the message
        #Turn the raw JSON bytes into a Python dict.
        cmd = json.loads(raw)
        #Read the command's id (the dashboard generates a unique one per click)
        msg_id = cmd.get("msg_id", "?")
        if cmd["device_id"] != DEVICE_ID:
            log.warning("ignored %s: device_id %r != %r", msg_id, cmd["device_id"], DEVICE_ID)
            return
        #uppercase the action to upper case ("on" -> "ON") as only ON and OFF are supported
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

    #QoS 1 can redeliver a message; if we already handled this id, skip it
    #This is to ignore duplicates messages
    if msg_id in seen:
        log.info("duplicate %s ignored", msg_id)
        return
    seen.append(msg_id); del seen[:-200]

    #Start a stopwatch, so we can report how long the whole Cync round trip took
    t0 = time.monotonic()
    #an empty placeholder that stays unfilled until Cync reports the bulb changed
    fut = asyncio.get_running_loop().create_future()
    #Clasify the reply slot under this bulb's id, so on_cync_update can find it when Cync replies
    pending[bulb.device_id] = fut
    try:
        async def send_to_cync():
            #OFF needs no extra settings, so just turn the bulb off
            if action == "OFF":
                await maybe_await(bulb.turn_off())
            else:
                #Else if it is ON, use the brightness from the dashboard, or keep the bulb's current one
                b = int(brightness) if brightness is not None else (bulb.brightness or 100)
                #switch on at that brightness, with the color if the dashboard sent one.
                await maybe_await(bulb.set_combo(
                    True, b, None, tuple(int(c) for c in rgb) if rgb else None))
        #Run it now. This only means the request was handed to Cync, NOT that the bulb changed
        #The 8 s limit stops a stuck Cync connection from freezing the whole bridge
        await asyncio.wait_for(send_to_cync(), timeout=8)
        try:
            #Wait up to 3 s for the reply slot from before to be filled.
            dev = await asyncio.wait_for(fut, timeout=3)
            #The slot was filled: Cync reported the change, so the bulb really responded   
            ack = "confirmed"
        except asyncio.TimeoutError:
            dev, ack = bulb, "unconfirmed"
        #Tell the dashboard the outcome (confirmed or unconfirmed), the bulb's state,
        #and the elapsed milliseconds since the stopwatch started in A1.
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

#Logs in to Cync account and returns a connected Cync client.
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

        #Test to see if devices were readable 
        if "--list" in sys.argv:                   
            for d in devices:
                print(getattr(d, "name", None), getattr(d, "device_id", None),
                      type(d).__name__)
                print("  methods:", [m for m in dir(d) if not m.startswith("_")])
                if hasattr(d, "set_combo"):
                    print("  set_combo", inspect.signature(d.set_combo))
            return

        #pycync calls "on_cync_update" whenever any device changes state
        cync.set_update_callback(on_cync_update)
        #Choosing bulb that macthes with cync_device_id in .env file
        bulb = next(d for d in devices if str(d.device_id) == TARGET_ID)

        tls = aiomqtt.TLSParameters(ca_certs=CA)
        will = aiomqtt.Will(T_LWT, "offline", qos=1, retain=True)
        while True:                                  # auto-reconnect to EMQX
            try:
                #Open MQTT connection to connect and disconnect when the block exits
                async with aiomqtt.Client(
                        HOST, PORT, username=USER, password=PASS,
                        identifier="cync_bridge_01", tls_params=tls, will=will,
                        #Using MQTT version 5
                        protocol=aiomqtt.ProtocolVersion.V5) as client:
                    # Make the live connection available to publish_status
                    mqtt = client
                    await client.publish(T_LWT, "online", qos=1, retain=True)
                    await client.publish(T_INFO, json.dumps(info_of(bulb), default=str),
                                         qos=1, retain=True)
                    #Subscribe to the command topic; QoS 1 = at-least-once delivery
                    await client.subscribe(T_SET, qos=1)
                    await publish_status("boot", "online", state_of(bulb))
                    log.info("bridge ready, listening on %s", T_SET)
                    hb = asyncio.create_task(heartbeat(client, bulb))
                    try:
                        #Wait for incoming messages. Each one is handled fully before the
                        #next is read, so commands run one at a time, in order
                        async for m in client.messages:
                            #m.payload is the raw message body (the command JSON)
                            await handle_command(bulb, m.payload)
                    finally:
                        hb.cancel()
                        try:   
                            #a clean disconnect (Ctrl+C) discards the Last Will, so say it ourselves
                            await asyncio.wait_for(
                                client.publish(T_LWT, "offline", qos=1, retain=True), 2)
                        except Exception:
                            pass
            except aiomqtt.MqttError as e:
                mqtt = None
                log.warning("MQTT dropped (%s); retrying in 5 s", e)
                await asyncio.sleep(5)

if __name__ == "__main__":
    # Start the asyncio event loop and run main()
    # loop_factory=SelectorEventLoop: on Windows the default loop cannot do the socket
    # operations (add_reader/add_writer) that aiomqtt needs
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)