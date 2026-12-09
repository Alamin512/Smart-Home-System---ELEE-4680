const BROKER_URL = "wss://l68ecd8c.ala.us-east-1.emqxsl.com:8084/mqtt"
const TOPIC_SET = "home/room1/led/set"
const TOPIC_STATUS = "home/room1/led/status"
const TOPIC_HUB = "home/status"
const UI_TIMEOUT_MS = 3000
// Broker WSS endpoint, locked MQTT topics, and 3-second UI timeout

let client = null
let pendingCommand = null
const trialLogs = []
// Tracks active MQTT client, in-flight command timer, and RTT logs

const hubBadge = document.getElementById("hub-badge")
const ledStateEl = document.getElementById("led-state")
const btnOn = document.getElementById("led-on")
const btnOff = document.getElementById("led-off")
const connStatusEl = document.getElementById("connection-status")
const signalEl = document.getElementById("signal-strength")
const lastResponseEl = document.getElementById("last-response")
const latencyEl = document.getElementById("latency-ms")
const alertEl = document.getElementById("alert-banner")
const userInput = document.getElementById("mqtt-user")
const passInput = document.getElementById("mqtt-pass")
const connectBtn = document.getElementById("mqtt-connect")
const exportBtn = document.getElementById("export-csv")
// DOM element references matching index.html

function setAlert(message, type) {
    alertEl.textContent = message
    alertEl.className = type ? `alert-banner ${type}` : "alert-banner hidden"
}
// Shows or hides feedback messages inside the device card

function setHubBadge(text, stateClass) {
    hubBadge.textContent = text
    hubBadge.className = `status-badge ${stateClass}`
}
// Updates the badge text and status color

function setButtonsEnabled(enabled) {
    btnOn.disabled = !enabled
    btnOff.disabled = !enabled
}
// Keeps buttons usable whenever the broker is connected so disconnect tests work

function clearPendingCommand() {
    if (pendingCommand) {
        clearTimeout(pendingCommand.timer)
        pendingCommand = null
    }
}
// Cancels the active 3-second UI timeout timer

function connectBroker() {
    const username = userInput.value.trim()
    const password = passInput.value

    if (!username || !password) {
        setAlert("Enter your EMQX username and password before connecting.", "alert-error")
        return
    }

    if (client) {
        client.end(true)
    }

    connStatusEl.textContent = "Connecting..."
    setAlert("", "")

    client = mqtt.connect(BROKER_URL, {
        protocolVersion: 5,
        clientId: `web_client_${Math.random().toString(16).slice(2, 8)}`,
        username,
        password,
        clean: true,
        reconnectPeriod: 3000
    })
    // Opens an authenticated MQTT v5.0 session over WSS port 8084

    client.on("connect", () => {
        connStatusEl.textContent = "Connected (WSS 8084)"
        setHubBadge("Broker Connected", "status-warning")
        setButtonsEnabled(true)

        client.subscribe([TOPIC_STATUS, TOPIC_HUB], { qos: 1 }, (err) => {
            if (err) {
                setAlert(`Subscribe error: ${err.message}`, "alert-error")
            }
        })
    })
    // Subscribes to telemetry and LWT hub status topics at QoS 1

    client.on("message", (topic, payloadBuffer) => {
        let data
        try {
            data = JSON.parse(payloadBuffer.toString())
        } catch {
            setAlert("Received malformed JSON from broker.", "alert-error")
            return
        }

        if (topic === TOPIC_HUB) {
            handleHubStatus(data)
        } else if (topic === TOPIC_STATUS) {
            handleTelemetry(data)
        }
    })
    // Parses incoming JSON payloads and routes them by topic

    client.on("reconnect", () => {
        connStatusEl.textContent = "Reconnecting..."
        setHubBadge("Reconnecting", "status-warning")
        setButtonsEnabled(false)
    })
    // Updates status while attempting to recover the broker session

    client.on("close", () => {
        connStatusEl.textContent = "Disconnected"
        setHubBadge("Not connected", "status-offline")
        setButtonsEnabled(false)
    })
    // Disables controls when disconnected from EMQX

    client.on("error", (err) => {
        setAlert(`Broker error: ${err.message}`, "alert-error")
    })
    // Surfaces authentication or TLS errors
}

function handleHubStatus(data) {
    if (data.status === "ONLINE") {
        setHubBadge("Hub Online", "status-online")
        setAlert("", "")
    } else {
        setHubBadge("Hub Offline (LWT)", "status-offline")
        setAlert("Edge hub disconnected (LWT received).", "alert-error")
    }
}
// Reflects retained online state and LWT offline notifications from home/status

function handleTelemetry(data) {
    ledStateEl.textContent = data.value || "--"
    signalEl.textContent = typeof data.rssi === "number" ? `${data.rssi} dBm` : "--"
    lastResponseEl.textContent = `${data.ack_status || "UNKNOWN"} (${new Date().toLocaleTimeString()})`

    if (pendingCommand && data.msg_id === pendingCommand.msgId) {
        const rttMs = Math.round(performance.now() - pendingCommand.sentAt)
        latencyEl.textContent = `${rttMs} ms`

        trialLogs.push({
            msg_id: data.msg_id,
            action: pendingCommand.action,
            value: data.value,
            rssi: data.rssi,
            ack_status: data.ack_status,
            rtt_ms: rttMs,
            logged_at: new Date().toISOString()
        })

        exportBtn.disabled = false
        clearPendingCommand()
        setAlert(
            data.ack_status === "OK" ? `Confirmed in ${rttMs} ms.` : `Hub error: ${data.ack_status}`,
            data.ack_status === "OK" ? "alert-ok" : "alert-error"
        )
    }
}
// Matches telemetry msg_id to the pending command and records RTT latency

function sendCommand(action) {
    if (!client || !client.connected) {
        setAlert("Connect to the broker first.", "alert-error")
        return
    }

    clearPendingCommand()
    const msgId = `cmd-${Date.now()}`
    const payload = {
        msg_id: msgId,
        device_id: "led_01",
        action,
        timestamp: Math.floor(Date.now() / 1000)
    }
    // Builds command payload matching the locked README JSON schema

    const sentAt = performance.now()
    const timer = setTimeout(() => {
        pendingCommand = null
        latencyEl.textContent = "Timeout (>3000 ms)"
        setAlert(`No acknowledgment for ${msgId} within 3 seconds.`, "alert-error")
    }, UI_TIMEOUT_MS)
    // Flags commands that receive no telemetry acknowledgment within 3 seconds

    pendingCommand = { msgId, action, sentAt, timer }
    setAlert(`Sending ${action} (${msgId})...`, "alert-info")

    client.publish(TOPIC_SET, JSON.stringify(payload), { qos: 1, retain: false }, (err) => {
        if (err) {
            clearPendingCommand()
            setAlert(`Publish failed: ${err.message}`, "alert-error")
        }
    })
    // Publishes command at QoS 1 without retain so rebooting hubs ignore stale commands
}

function exportCsv() {
    const header = "msg_id,action,value,rssi,ack_status,rtt_ms,logged_at"
    const rows = trialLogs.map((row) =>
        `${row.msg_id},${row.action},${row.value},${row.rssi},${row.ack_status},${row.rtt_ms},${row.logged_at}`
    )
    const blob = new Blob([[header, ...rows].join("\n")], { type: "text/csv" })
    const url = URL.createObjectURL(blob)
    const link = document.createElement("a")
    link.href = url
    link.download = `mqtt_latency_trials_${Date.now()}.csv`
    link.click()
    URL.revokeObjectURL(url)
}
// Downloads recorded RTT and RSSI measurements for Section 6 analysis

connectBtn.addEventListener("click", connectBroker)
btnOn.addEventListener("click", () => sendCommand("ON"))
btnOff.addEventListener("click", () => sendCommand("OFF"))
exportBtn.addEventListener("click", exportCsv)
// Binds click handlers for broker login, LED commands, and CSV export