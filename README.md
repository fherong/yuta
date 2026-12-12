# YUTA Telemetry

## Raspberry Pi gateways

Use `gateway.py` with the OCR Arduino sketch, or `gatewayy.py` with the manual-entry sketch. Both provide the motor list and employee login, and both persist completed records in the SQLite queue on the Pi's SD card before syncing to Firebase.

### UT501A camera OCR

Connect the Raspberry Pi Camera Module and frame the UNI-T UT501A display. The gateway uses Picamera2 and RapidOCR by default:

```bash
sudo apt install python3-venv python3-picamera2
```

Create a virtual environment that can access the system-installed Picamera2 package, then install the project dependencies:

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
```

If `.venv` already exists without system site packages, recreate it with the option above before installing dependencies.

If you installed the earlier headless OpenCV package, remove it before installing the GUI-enabled package:

```bash
.venv/bin/pip uninstall -y opencv-python-headless
.venv/bin/pip install -r requirements.txt
```

Upload [arduino/YUTA_Arduino_OCR.ino](arduino/YUTA_Arduino_OCR.ino) to the Arduino Mega 2560 and run the OCR gateway:

```bash
SERIAL_PORT=/dev/ttyACM0 CAMERA_BACKEND=picamera2 .venv/bin/python gateway.py
```

On the Arduino ready screen, press `#` to display the active YUTA network's camera IP and port `8080`; press `#` again to return. Open `http://<displayed-IP>:8080/` from a phone connected to that same network. The displayed IP updates with the active YUTA-Setup or YUTA-Site connection.

For a USB camera instead, set `CAMERA_BACKEND=usb`; `CAMERA_DEVICE` accepts an index (such as `0` or `1`) or a device path (such as `/dev/video0`).

The OCR gateway serves a phone-friendly live preview at `http://<Pi-IP>:8080/`. RapidOCR with ONNX Runtime is the only recognition engine. Drag a box around the meter's large numeric reading; OCR automatically expands the analysis area to the right to include the MΩ/GΩ unit, then applies and saves the box while the live video remains unchanged. The active crop is saved on the Pi and restored after a gateway restart. Use **APPLY OCR BOX** to reapply the selected area or **USE FULL FRAME** to remove the crop. The selection is also restored when the preview is reopened. The gateway enables continuous autofocus when the camera supports it. If the preview remains blurry, the camera may need manual lens adjustment. The top-right OCR monitor shows the candidate and capture status; the Arduino LCD asks the operator to accept or correct each candidate before it becomes part of the record. Avoid glare, since cropping cannot recover detail from a blurry image. Open the preview from a phone or tablet on the same local Wi-Fi network as the Pi. The video stream is served directly from the Pi and does not require internet; the cloud-hosted YUTA dashboard still requires internet. Find the Pi's local address with `hostname -I`. Set `CAMERA_WEB_PORT` to change the port. The optional OpenCV desktop preview can still be enabled with `CAMERA_PREVIEW=1` from a desktop session.

The preview server listens on all Pi network interfaces by default for local phone access. Keep it on a trusted private network and do not forward its port to the public internet.

#### Headless Wi-Fi onboarding and recovery (Raspberry Pi OS Trixie)

Install the NetworkManager hotspot fallback once before placing the Pi in its box:

```bash
sudo bash deploy/setup-yuta-network.sh YOUR_PI_USERNAME
```

The script asks for a WPA2 password and creates a `YUTA-Setup` recovery hotspot with a low autoconnect priority. The password is shown once at install time; record it securely. It also installs a restricted root helper so the gateway can save a site Wi-Fi profile without running the gateway itself as root. The helper accepts changes only while the Pi is connected to its `YUTA-Setup` hotspot.

After pulling gateway updates, restart the service with `sudo systemctl restart yuta-ocr-gateway.service`. If `deploy/yuta-configure-wifi` changed, update the installed helper from the repository root with `sudo install -o root -g root -m 0755 deploy/yuta-configure-wifi /usr/local/sbin/yuta-configure-wifi`. A full reinstall is not required.

Run the OCR gateway as described above, connect a phone or tablet to `YUTA-Setup`, and open `http://10.42.0.1:8080/`. Use **Set up site Wi-Fi** to scan nearby networks, select the site's Wi-Fi, and enter its password. Hidden networks can still be entered manually. After saving, the Pi switches from `YUTA-Setup` to the selected network, so reconnect the phone to that network. The camera page shows whether the Pi joined site Wi-Fi and can reach Firebase. On future boots it will automatically prefer the saved site network; if that network is unavailable, NetworkManager can activate `YUTA-Setup` again. The camera preview works through either connection without internet.

If the Wi-Fi interface is not named `wlan0`, pass its name as the second installer argument, for example `sudo bash deploy/setup-yuta-network.sh YOUR_PI_USERNAME wlan1`. This setup targets Raspberry Pi OS Trixie with NetworkManager; do not use it on older Raspberry Pi OS releases.

The sketch requests one camera capture for each of the six winding positions. The gateway samples RapidOCR for the full 60-second insulation-resistance test and sends its latest valid reading to the Arduino for operator review. The operator accepts it or enters a correction on the keypad. Corrections are sent to the gateway and used in the saved record. In manual entry, **A** enters the decimal point, `*` deletes, **#** confirms, and **D** cancels. After all six positions, the operator reviews the readings, completes the final safety check, and confirms saving. If RapidOCR cannot read a value, the operator can retry that position or cancel the test. Common non-numeric meter indicators such as `OL` and `ERR` are reported as statuses and are never saved as numeric measurements.

The gateway samples RapidOCR throughout the full 60-second measurement and uses the latest valid RapidOCR value for operator review. When RapidOCR reads a number without a decimal point, it retries the enlarged image with RapidOCR to recover faint decimal points. When the unit is missing from OCR text, the reading is assumed to be in MΩ; explicitly recognized MΩ and GΩ readings are normalized to GΩ internally. The Arduino shows readings and accepts manual corrections in MΩ. When other digits are visible, OCR prioritizes the largest detected number and its nearby unit, ignoring smaller secondary readouts.

OCR values are normalized internally into `raw_ab_GOhm` through `raw_cg_GOhm`. Corresponding `raw_ab` through `raw_cg` values are stored in MΩ so the website can apply its existing `<5 MΩ` maintenance rule. The dashboard and Logs default to MΩ, while the Logs unit selector can convert readings to GΩ. OCR does not invent temperature, status, or safety values.

### Manual Arduino telemetry

Use the separate manual sketch and gateway when readings are typed on the Arduino keypad:

```bash
SERIAL_PORT=/dev/ttyACM0 .venv/bin/python gatewayy.py
```

Upload [arduino/YUTA_Arduino.ino](arduino/YUTA_Arduino.ino) for this mode. Its six keypad readings pass to `gatewayy.py` unchanged.

### Employee login and database configuration

Both sketches request eligible employees at startup. The LCD shows each employee name with the last three numeric digits of their employee ID. The operator selects their name, enters the 8–12 digit PIN on the keypad, and the Pi verifies it against Firebase when online. Employee and motor data are cached locally after a successful Firebase fetch. When offline, the Pi can use the cached lists and verify previously cached employee PINs; PIN verifiers are stored as salted PBKDF2-HMAC-SHA256 hashes, not plaintext. Offline credentials cannot reflect account deletion, role changes, or PIN changes until the Pi reconnects and refreshes the cache. Each submitted record includes the authenticated employee ID and name.

Set `SERIAL_PORT` to the Arduino device (for example `/dev/ttyUSB0`) and `BAUD_RATE` to match the sketch; the default is `9600`. If the Realtime Database requires an auth token, set `FIREBASE_AUTH_TOKEN`. `FIREBASE_DATABASE_URL` can also be set to the database's base URL.

### Automatic startup in a monitorless box

Install and enable the OCR service so the camera preview and gateway start automatically whenever the Pi boots. From the repository directory on the Pi, run:

```bash
sudo bash deploy/install-yuta-ocr-service.sh YOUR_PI_USERNAME
```

Replace `YOUR_PI_USERNAME` with the Pi login name. The installer uses the repository's actual location and enables the service to start now and on every boot. It expects the Python environment at `.venv` as set up above. The default serial port is `/dev/ttyACM0` and the default camera backend is `picamera2`; pass optional values if needed, for example `sudo bash deploy/install-yuta-ocr-service.sh YOUR_PI_USERNAME /dev/ttyUSB0 picamera2`. Re-run the installer after pulling updates so systemd uses the latest service configuration and the restricted keypad power-off helper and permissions are installed.

Check the service and logs with `systemctl status yuta-ocr-gateway.service` and `journalctl -u yuta-ocr-gateway.service -f`. Gateway output is unbuffered so serial and OCR capture messages appear promptly. The optional `/etc/yuta-gateway.env` file can hold `FIREBASE_AUTH_TOKEN=...`; keep it off the repository and restrict access to it. The separate `yuta-gateway.service` remains configured for manual keypad mode; run only one gateway at a time because both use the same Arduino serial port.

Each Arduino test record is committed to a local SQLite queue before cloud sync. The default database is `~/.local/share/yuta-gateway/telemetry.sqlite3` on the Pi's local storage (normally its SD card); set `YUTA_QUEUE_DB_PATH` to use another path. The gateway retries pending records every five seconds and after restart, and removes a queued record only after both `/live` and `/history` accept it. Motor and employee caches are stored in the same database. The gateway starts at boot without waiting for internet; pending results sync automatically after connectivity returns. A first-time setup still needs internet to download motor and employee data. During an outage, Firebase dashboards cannot show newly queued results until they sync.

When the Arduino is idle, press **B** to open the Pi shutdown confirmation, then press **#** to confirm or **\*** / **D** to cancel. The gateway uses a root-owned fixed helper that permits only a graceful `systemctl poweroff`; it does not grant the service shell or general sudo access. The LCD asks the operator to wait 30 seconds before disconnecting power. Do not initiate shutdown during a test.

## Web application

The website is a React application built with Vite and ESLint.

The fleet screen's **Open Live Camera** button offers the YUTA-Setup hotspot address (`http://10.42.0.1:8080/`) or a Pi address on the current local Wi-Fi. The custom address is saved in that browser. The phone or laptop must be on the same local network as the Pi; the cloud website cannot relay the camera stream.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Expanding the ESLint configuration

If you are developing a production application, we recommend using TypeScript with type-aware lint rules enabled. Check out the [TS template](https://github.com/vitejs/vite/tree/main/packages/create-vite/template-react-ts) for information on how to integrate TypeScript and [`typescript-eslint`](https://typescript-eslint.io) in your project.
