#!/usr/bin/env bash
# ELEE 4860 Smart Home System - Mosquitto CLI Test Suite
# Usage: MQTT_PASS="your_password" ./mosquitto_test_suite.sh <command>

set -euo pipefail

BROKER_HOST="${MQTT_HOST:-l68ecd8c.ala.us-east-1.emqxsl.com}"
BROKER_PORT="${MQTT_PORT:-8883}"
MQTT_USER="${MQTT_USER:-edge_hub_01}"
CA_FILE="${CA_FILE:-$(dirname "$0")/emqxsl-ca.crt}"

TOPIC_SET="home/room1/led/set"
TOPIC_STATUS="home/room1/led/status"
TOPIC_HUB="home/status"

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 {monitor|on|off|invalid-json|lwt-offline|lwt-online}"
  exit 1
fi

if [[ ! -f "$CA_FILE" ]]; then
  echo "Error: CA certificate not found at '$CA_FILE'."
  echo "Download emqxsl-ca.crt from EMQX Cloud and place it in $(dirname "$0")/ or set CA_FILE."
  exit 1
fi

if [[ -z "${MQTT_PASS:-}" ]]; then
  read -rsp "Enter EMQX password for ${MQTT_USER}: " MQTT_PASS
  echo ""
fi

NOW_TS="$(date +%s)"
CMD="$1"

case "$CMD" in
  monitor)
    echo "Monitoring all topics under 'home/#' on ${BROKER_HOST}:${BROKER_PORT} (Ctrl+C to stop)..."
    mosquitto_sub -h "$BROKER_HOST" -p "$BROKER_PORT" -V 5 -q 1 \
      -u "$MQTT_USER" -P "$MQTT_PASS" --cafile "$CA_FILE" \
      -i "test_cli_monitor_$$" -t "home/#" -v
    ;;

  on)
    MSG_ID="cli-on-${NOW_TS}"
    PAYLOAD="{\"msg_id\":\"${MSG_ID}\",\"device_id\":\"led_01\",\"action\":\"ON\",\"timestamp\":${NOW_TS}}"
    echo "Publishing ON command (${MSG_ID}) to ${TOPIC_SET}..."
    mosquitto_pub -h "$BROKER_HOST" -p "$BROKER_PORT" -V 5 -q 1 \
      -u "$MQTT_USER" -P "$MQTT_PASS" --cafile "$CA_FILE" \
      -i "test_cli_pub_$$" -t "$TOPIC_SET" -m "$PAYLOAD"
    echo "Sent: $PAYLOAD"
    ;;

  off)
    MSG_ID="cli-off-${NOW_TS}"
    PAYLOAD="{\"msg_id\":\"${MSG_ID}\",\"device_id\":\"led_01\",\"action\":\"OFF\",\"timestamp\":${NOW_TS}}"
    echo "Publishing OFF command (${MSG_ID}) to ${TOPIC_SET}..."
    mosquitto_pub -h "$BROKER_HOST" -p "$BROKER_PORT" -V 5 -q 1 \
      -u "$MQTT_USER" -P "$MQTT_PASS" --cafile "$CA_FILE" \
      -i "test_cli_pub_$$" -t "$TOPIC_SET" -m "$PAYLOAD"
    echo "Sent: $PAYLOAD"
    ;;

  invalid-json)
    MSG_ID="cli-bad-${NOW_TS}"
    PAYLOAD="{\"msg_id\":\"${MSG_ID}\",\"device_id\":\"led_01\",\"timestamp\":${NOW_TS}}"
    echo "Publishing malformed schema (missing 'action') to ${TOPIC_SET}..."
    mosquitto_pub -h "$BROKER_HOST" -p "$BROKER_PORT" -V 5 -q 1 \
      -u "$MQTT_USER" -P "$MQTT_PASS" --cafile "$CA_FILE" \
      -i "test_cli_pub_$$" -t "$TOPIC_SET" -m "$PAYLOAD"
    echo "Sent: $PAYLOAD"
    echo "Check monitor output for ack_status: ERR_INVALID_SCHEMA"
    ;;

  lwt-offline)
    PAYLOAD="{\"device_id\":\"edge_hub_01\",\"status\":\"OFFLINE\",\"timestamp\":${NOW_TS}}"
    echo "Publishing retained OFFLINE status to ${TOPIC_HUB}..."
    mosquitto_pub -h "$BROKER_HOST" -p "$BROKER_PORT" -V 5 -q 1 -r \
      -u "$MQTT_USER" -P "$MQTT_PASS" --cafile "$CA_FILE" \
      -i "test_cli_lwt_$$" -t "$TOPIC_HUB" -m "$PAYLOAD"
    echo "Sent: $PAYLOAD"
    ;;

  lwt-online)
    PAYLOAD="{\"device_id\":\"edge_hub_01\",\"status\":\"ONLINE\",\"timestamp\":${NOW_TS}}"
    echo "Publishing retained ONLINE status to ${TOPIC_HUB}..."
    mosquitto_pub -h "$BROKER_HOST" -p "$BROKER_PORT" -V 5 -q 1 -r \
      -u "$MQTT_USER" -P "$MQTT_PASS" --cafile "$CA_FILE" \
      -i "test_cli_lwt_$$" -t "$TOPIC_HUB" -m "$PAYLOAD"
    echo "Sent: $PAYLOAD"
    ;;

  *)
    echo "Unknown command: $CMD"
    echo "Usage: $0 {monitor|on|off|invalid-json|lwt-offline|lwt-online}"
    exit 1
    ;;
esac