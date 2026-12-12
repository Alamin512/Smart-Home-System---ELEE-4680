# Feit LED Strip Setup

The Feit LED strip is controlled using the Tuya Cloud API and MQTT.

## 1. Install Dependencies

From the project root, run:

```bash
cd feit-bridge
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## 2. Configuration

Place the provided `config.json` file inside the `feit-bridge` folder.
For a new device, use `config.example.json` as a template.
Do not upload `config.json` to GitHub because it contains private credentials.

## 3. Test the LED Strip

```bash
python controller.py STATUS
python controller.py ON
python controller.py OFF
```

## 4. Start the Backend

```bash
python main.py
```

Keep this terminal running.

## 5. Start the Website

In a separate terminal, navigate to the project root and run:

```bash
python3 -m http.server 8000
```

Open http://localhost:8000/index.html and connect using the MQTT credentials.