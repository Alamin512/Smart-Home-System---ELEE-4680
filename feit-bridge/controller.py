
import json
import time
from pathlib import Path
from tuya_connector import TuyaOpenAPI


def config():
    return json.loads(
        Path(__file__).with_name("config.json").read_text()
    )


class Strip:
    def __init__(self, cfg):
        self.device_id = cfg["device_id"]
        self.power_code = cfg["power_code"]

        self.api = TuyaOpenAPI(
            cfg["tuya_endpoint"],
            cfg["tuya_access_id"],
            cfg["tuya_access_secret"]
        )

        result = self.api.connect()

        if not result.get("success"):
            raise RuntimeError(
                f"Tuya authentication failed: {result.get('msg')}"
            )

        print("Connected to Tuya Cloud successfully.")

    def status(self):
        result = self.api.get(
            f"/v1.0/iot-03/devices/{self.device_id}/status"
        )

        if not result.get("success"):
            raise RuntimeError(
                f"Status request failed: {result.get('msg')}"
            )

        for item in result["result"]:
            if item["code"] == self.power_code:
                value = item["value"]

                if isinstance(value, bool):
                    return "ON" if value else "OFF"

        raise RuntimeError("Power status not found.")

    def set_power(self, action):
        if action not in ("ON", "OFF"):
            raise ValueError("Action must be ON or OFF.")

        commands = {
            "commands": [
                {
                    "code": self.power_code,
                    "value": action == "ON"
                }
            ]
        }

        result = self.api.post(
            f"/v1.0/iot-03/devices/{self.device_id}/commands",
            commands
        )

        if not result.get("success"):
            raise RuntimeError(
                f"Command failed: {result.get('msg')}"
            )

        for _ in range(5):
            state = self.status()

            if state == action:
                return state

            time.sleep(0.5)

        return state


if __name__ == "__main__":
    import sys

    strip = Strip(config())

    action = (
        sys.argv[1].upper()
        if len(sys.argv) > 1
        else "STATUS"
    )

    if action == "STATUS":
        print("Current LED state:", strip.status())

    elif action in ("ON", "OFF"):
        print("Requested state:", action)
        print("Reported LED state:", strip.set_power(action))

    else:
        raise SystemExit("Use STATUS, ON or OFF")
