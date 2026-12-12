import json
import time
import ssl
import paho.mqtt.client as mqtt
from controller import Strip, config

SET = 'home/room1/led/set'
STATUS = 'home/room1/led/status'
HUB = 'home/status'

def hub(state):
    return json.dumps({'device_id':'edge_hub_01','status':state,'timestamp':int(time.time())})

def main():
    cfg = config()
    strip = Strip(cfg)
    print('Initial strip state:', strip.status(), flush=True)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5, client_id='feit_edge_hub_01')
    client.username_pw_set(cfg['mqtt_username'], cfg['mqtt_password'])
    client.tls_set_context(ssl.create_default_context())
    client.will_set(HUB, hub('OFFLINE'), qos=1, retain=True)
    def connected(c, userdata, flags, reason, properties):
        print('MQTT connection:', reason, flush=True)
        if not reason.is_failure:
            c.subscribe(SET, qos=1)
            c.publish(HUB, hub('ONLINE'), qos=1, retain=True)
    def message(c, userdata, msg):
        if msg.retain:
            return
        try:
            data = json.loads(msg.payload)
            if data.get('device_id') != 'led_01' or data.get('action') not in ('ON','OFF') or not isinstance(data.get('msg_id'), str):
                return
        except (ValueError, AttributeError):
            return
        response = {'msg_id':data['msg_id'],'device_id':'led_01','value':None,'rssi':None,'ack_status':'ERROR'}
        try:
            response['value'] = strip.set_power(data['action'])
            response['ack_status'] = 'OK' if response['value'] == data['action'] else 'STATE_MISMATCH'
        except Exception as exc:
            print('Strip error:', type(exc).__name__, str(exc), flush=True)
        c.publish(STATUS, json.dumps(response), qos=1)
        print(response, flush=True)
    client.on_connect = connected
    client.on_message = message
    client.connect(cfg['mqtt_host'], 8883, 60)
    client.loop_start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        if client.is_connected():
            client.publish(HUB, hub('OFFLINE'), qos=1, retain=True).wait_for_publish(timeout=3)
    finally:
        client.disconnect()
        client.loop_stop()

if __name__ == '__main__':
    main()
