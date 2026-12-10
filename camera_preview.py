import ipaddress
import json
import os
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


SETUP_NETWORK = ipaddress.ip_network("10.42.0.0/24")
WIFI_CONFIGURATOR = "/usr/local/sbin/yuta-configure-wifi"
FIREBASE_DATABASE_URL = os.getenv(
    "FIREBASE_DATABASE_URL",
    "https://yuta-db-default-rtdb.asia-southeast1.firebasedatabase.app",
).rstrip("/")


def configure_site_wifi(client_address, ssid, password):
    try:
        client_ip = ipaddress.ip_address(client_address)
    except ValueError as error:
        raise ValueError("Invalid client address") from error
    if client_ip not in SETUP_NETWORK:
        raise PermissionError("Wi-Fi setup is only available from the YUTA-Setup hotspot")
    if not isinstance(ssid, str) or not ssid.strip() or len(ssid.encode("utf-8")) > 32:
        raise ValueError("Network name must contain 1 to 32 bytes")
    if any(ord(character) < 32 or ord(character) == 127 for character in ssid):
        raise ValueError("Network name contains unsupported control characters")
    if not isinstance(password, str) or not 8 <= len(password.encode("utf-8")) <= 63:
        raise ValueError("Wi-Fi password must contain 8 to 63 bytes")

    try:
        result = subprocess.run(
            ["sudo", "-n", WIFI_CONFIGURATOR],
            input=json.dumps({
                "action": "save",
                "ssid": ssid.strip(),
                "password": password,
            }),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Wi-Fi setup timed out; the setup hotspot will remain available") from error
    except FileNotFoundError as error:
        raise RuntimeError("Wi-Fi setup helper is not installed on this Pi") from error

    if result.returncode != 0:
        raise RuntimeError(
            "Could not connect to that network. Check its name and password; "
            "the YUTA-Setup hotspot should remain available."
        )
    return (
        "Network settings saved. The Pi is switching to this Wi-Fi; this page may disconnect. "
        "Reconnect your phone to the selected network and check the connection status at the top."
    )


def scan_site_wifi(client_address):
    try:
        client_ip = ipaddress.ip_address(client_address)
    except ValueError as error:
        raise ValueError("Invalid client address") from error
    if client_ip not in SETUP_NETWORK:
        raise PermissionError("Wi-Fi scanning is only available from the YUTA-Setup hotspot")

    try:
        result = subprocess.run(
            ["sudo", "-n", WIFI_CONFIGURATOR],
            input=json.dumps({"action": "scan"}),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Wi-Fi scan timed out; enter the network name manually") from error
    except FileNotFoundError as error:
        raise RuntimeError("Wi-Fi setup helper is not installed on this Pi") from error

    if result.returncode != 0:
        raise RuntimeError("Unable to scan nearby Wi-Fi networks; enter the network name manually")
    try:
        networks = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("Wi-Fi scan returned invalid data; enter the network name manually") from error
    if not isinstance(networks, list):
        raise RuntimeError("Wi-Fi scan returned invalid data; enter the network name manually")
    return networks


def activate_site_wifi():
    try:
        result = subprocess.run(
            ["sudo", "-n", WIFI_CONFIGURATOR],
            input=json.dumps({"action": "activate"}),
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        print("Could not activate saved site Wi-Fi; the YUTA-Setup hotspot remains available.")
        return

    if result.returncode != 0:
        print("Could not activate saved site Wi-Fi; the YUTA-Setup hotspot remains available.")


def get_network_status():
    try:
        result = subprocess.run(
            ["nmcli", "-g", "NAME", "connection", "show", "--active"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Could not read the Pi's active network connection") from error

    active_connections = set(result.stdout.splitlines())
    if "YUTA-Setup" in active_connections:
        network_mode = "setup_hotspot"
    elif "YUTA-Site" in active_connections:
        network_mode = "site_wifi"
    elif active_connections:
        network_mode = "other"
    else:
        network_mode = "disconnected"

    firebase_host = urlsplit(FIREBASE_DATABASE_URL).hostname
    if not firebase_host:
        raise RuntimeError("Firebase database URL does not contain a valid host")

    firebase_reachable = False
    try:
        with socket.create_connection((firebase_host, 443), timeout=3) as connection:
            with ssl.create_default_context().wrap_socket(
                connection,
                server_hostname=firebase_host,
            ):
                firebase_reachable = True
    except OSError:
        pass

    return {
        "networkMode": network_mode,
        "firebaseReachable": firebase_reachable,
    }


CAMERA_PREVIEW_PAGE = b"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#fbf9f5">
  <title>YUTA Camera Preview</title>
  <style>
    :root { color-scheme: light; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "Helvetica Neue", Arial, sans-serif; background: #fbf9f5; color: #1c1917; }
    * { box-sizing: border-box; }
    body { margin: 0; min-height: 100vh; background: #fbf9f5; }
    main { width: min(100%, 1080px); margin: 0 auto; padding: clamp(1rem, 4vw, 3rem); }
    .page-header { display: flex; align-items: center; gap: 1rem; border-bottom: 2px solid #e2d8cd; padding-bottom: 1.25rem; margin-bottom: 1.5rem; }
    .brand-mark { display: grid; place-items: center; flex: 0 0 3rem; height: 3rem; background: #ede5d8; border: 1px solid #cbd5e1; color: #581c87; font-size: 1rem; font-weight: 900; letter-spacing: -.08em; }
    .eyebrow { margin: 0 0 .2rem; color: #57534e; font-size: .65rem; font-weight: 800; letter-spacing: .2em; text-transform: uppercase; }
    h1 { margin: 0; color: #1c1917; font-size: clamp(1.25rem, 3vw, 1.8rem); font-weight: 900; letter-spacing: -.04em; }
    .subtitle { color: #57534e; font-size: .85rem; margin: .35rem 0 0; }
    .preview-card, details { border: 2px solid #e2d8cd; background: #f8f5ee; box-shadow: 0 2px 6px #1c19170d; }
    .preview-card { padding: clamp(.85rem, 2.5vw, 1.5rem); }
    .connection-card { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .75rem; margin-bottom: 1.25rem; padding: 1rem; border: 2px solid #e2d8cd; background: #f8f5ee; }
    .connection-item { display: grid; gap: .35rem; min-width: 0; }
    .connection-label { color: #57534e; font-size: .62rem; font-weight: 900; letter-spacing: .14em; text-transform: uppercase; }
    .connection-value { color: #1c1917; font-size: .78rem; font-weight: 900; }
    .connection-value.online { color: #065f46; }
    .connection-value.offline { color: #991b1b; }
    .connection-help { grid-column: 1 / -1; margin: 0; color: #57534e; font-size: .72rem; line-height: 1.5; }
    .connection-refresh { grid-column: 1 / -1; justify-self: start; min-height: 2.25rem; }
    .preview-heading { display: flex; align-items: center; justify-content: space-between; gap: 1rem; margin-bottom: .85rem; }
    .section-label { color: #57534e; font-size: .65rem; font-weight: 800; letter-spacing: .18em; text-transform: uppercase; }
    .status { display: inline-flex; align-items: center; gap: .45rem; min-height: 1.8rem; padding: .25rem .65rem; border: 1px solid #a7f3d0; background: #d1fae5; color: #065f46; font-size: .68rem; font-weight: 900; letter-spacing: .1em; }
    .status::before { content: ""; width: .45rem; height: .45rem; border-radius: 50%; background: #059669; }
    .status.error { border-color: #fecaca; background: #fee2e2; color: #991b1b; }
    .status.error::before { background: #dc2626; }
    .frame { position: relative; overflow: hidden; background: #1c1917; border: 2px solid #cbd5e1; }
    img { display: block; width: 100%; height: auto; max-height: 68vh; min-height: 200px; object-fit: contain; }
    .ocr-box { position: absolute; left: 8%; top: 20%; width: 84%; height: 60%; border: 2px solid #4ade80; box-shadow: 0 0 0 999px #0005; pointer-events: none; }
    .unit-box { position: absolute; left: 75.2%; top: 32%; width: 10.1%; height: 36%; border: 2px dashed #facc15; pointer-events: none; }
    .legend { display: flex; flex-wrap: wrap; gap: .75rem 1rem; padding-top: .85rem; color: #57534e; font-size: .72rem; font-weight: 700; }
    .legend span::before { content: ""; display: inline-block; width: .75rem; height: .75rem; margin-right: .4rem; vertical-align: -.05rem; border: 2px solid #4ade80; }
    .legend .unit::before { border: 2px dashed #facc15; }
    details { margin-top: 1.25rem; padding: 1rem clamp(.85rem, 2.5vw, 1.5rem); }
    summary { cursor: pointer; color: #1c1917; font-size: .8rem; font-weight: 900; letter-spacing: .08em; text-transform: uppercase; }
    details > p { max-width: 48rem; margin: .75rem 0; color: #57534e; font-size: .78rem; line-height: 1.5; }
    form { display: grid; gap: .85rem; max-width: 40rem; margin-top: 1rem; }
    label { display: grid; gap: .35rem; color: #44403c; font-size: .7rem; font-weight: 800; }
    input, button, select { min-height: 2.75rem; border: 2px solid #cbd5e1; border-radius: 0; padding: .6rem .7rem; font: inherit; }
    input, select { width: 100%; background: #fbf9f5; color: #1c1917; }
    input:focus-visible, select:focus-visible, button:focus-visible, summary:focus-visible { outline: 2px solid #7e22ce; outline-offset: 2px; }
    input[type="checkbox"] { width: 1rem; height: 1rem; min-height: 1rem; accent-color: #7e22ce; }
    button { background: #1c1917; color: #fbf9f5; font-size: .7rem; font-weight: 900; letter-spacing: .12em; cursor: pointer; transition: background .2s, border-color .2s; }
    button:hover:not(:disabled) { background: #581c87; border-color: #581c87; }
    button:disabled { opacity: .55; cursor: wait; }
    .network-row { display: flex; gap: .65rem; align-items: end; }
    .network-row label { flex: 1; }
    .secondary-button { min-width: 5rem; background: #ede5d8; color: #1c1917; }
    .secondary-button:hover:not(:disabled) { background: #e2d8cd; border-color: #cbd5e1; }
    .manual-toggle { display: flex; align-items: center; gap: .55rem; }
    .manual-toggle input { flex: 0 0 auto; }
    [hidden] { display: none !important; }
    #wifi-action-status { min-height: 1.25rem; margin-top: .65rem; color: #57534e; font-size: .72rem; font-weight: 700; }
    @media (max-width: 520px) {
      main { padding: 1rem; }
      .page-header { gap: .75rem; }
      .brand-mark { flex-basis: 2.5rem; height: 2.5rem; }
      .network-row { align-items: stretch; }
      .network-row label { min-width: 0; }
      .secondary-button { min-width: 4.5rem; }
      img { min-height: 180px; }
    }
  </style>
</head>
<body>
  <main>
    <header class="page-header">
      <div class="brand-mark" aria-hidden="true">Y.</div>
      <div>
        <p class="eyebrow">Y.U.T.A. Telemetry System</p>
        <h1>Camera Preview</h1>
        <p class="subtitle">Live view and wireless setup for your tester.</p>
      </div>
    </header>
    <section class="connection-card" aria-label="Pi network connection status">
      <div class="connection-item">
        <span class="connection-label">Pi Wi-Fi connection</span>
        <strong id="network-mode" class="connection-value" role="status">Checking...</strong>
      </div>
      <div class="connection-item">
        <span class="connection-label">Firebase server reachability</span>
        <strong id="firebase-status" class="connection-value" role="status">Checking...</strong>
      </div>
      <p id="connection-help" class="connection-help">Checking the Pi's active Wi-Fi and cloud connection.</p>
      <button type="button" class="connection-refresh" id="refresh-network">CHECK CONNECTION</button>
    </section>
    <section class="preview-card" aria-label="Live camera preview">
      <div class="preview-heading">
        <span class="section-label">Camera feed</span>
        <div id="status" class="status" role="status">Connecting...</div>
      </div>
      <div class="frame">
        <img id="camera" src="/stream.mjpg" alt="Live camera feed">
        <div class="ocr-box" aria-hidden="true"></div>
        <div class="unit-box" aria-hidden="true"></div>
      </div>
      <div class="legend"><span>OCR reading area</span><span class="unit">M/G unit area</span></div>
    </section>
    <details>
      <summary>Set up site Wi-Fi</summary>
      <p>Scan for nearby WPA/WPA2-Personal Wi-Fi, choose a network, then enter its password. Hidden networks can be entered manually. Available only while connected to YUTA-Setup.</p>
      <form id="wifi-form">
        <div class="network-row">
          <label>Available networks<select id="network-select" required><option value="">Scan for networks</option></select></label>
          <button type="button" class="secondary-button" id="scan-networks">SCAN</button>
        </div>
        <label class="manual-toggle"><input id="manual-network" type="checkbox"> My network is hidden or not listed</label>
        <label id="manual-ssid-label" hidden>Wi-Fi network name (SSID)<input id="manual-ssid" autocomplete="off" maxlength="32"></label>
        <label>Wi-Fi password<input name="password" type="password" autocomplete="new-password" minlength="8" maxlength="63" required></label>
        <button type="submit">CONNECT TO NETWORK</button>
      </form>
      <div id="wifi-action-status" role="status"></div>
    </details>
  </main>
  <script>
    const camera = document.getElementById('camera');
    const status = document.getElementById('status');
    const networkSelect = document.getElementById('network-select');
    const manualNetwork = document.getElementById('manual-network');
    const manualSsid = document.getElementById('manual-ssid');
    const manualSsidLabel = document.getElementById('manual-ssid-label');
    const networkStatus = document.getElementById('wifi-action-status');
    const scanButton = document.getElementById('scan-networks');
    const networkMode = document.getElementById('network-mode');
    const firebaseStatus = document.getElementById('firebase-status');
    const connectionHelp = document.getElementById('connection-help');
    const refreshNetworkButton = document.getElementById('refresh-network');
    camera.onload = () => {
      status.classList.remove('error');
      status.textContent = 'LIVE';
    };
    camera.onerror = () => {
      status.classList.add('error');
      status.textContent = 'Camera unavailable';
    };
    const refreshNetworkStatus = async () => {
      refreshNetworkButton.disabled = true;
      try {
        const response = await fetch('/api/network-status', { cache: 'no-store' });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'Unable to check network status.');

        const networkLabels = {
          setup_hotspot: 'YUTA-Setup hotspot',
          site_wifi: 'Site Wi-Fi joined',
          other: 'Other network',
          disconnected: 'No network connection'
        };
        networkMode.textContent = networkLabels[result.networkMode] || 'Unknown';
        networkMode.className = 'connection-value ' +
          (result.networkMode === 'site_wifi' || result.networkMode === 'other'
            ? 'online'
            : 'offline');
        firebaseStatus.textContent = result.firebaseReachable
          ? 'Reachable'
          : 'Not reachable';
        firebaseStatus.className = 'connection-value ' +
          (result.firebaseReachable ? 'online' : 'offline');

        if (result.networkMode === 'setup_hotspot') {
          connectionHelp.textContent =
            'YUTA-Setup connects your phone to the Pi. It is not the site Wi-Fi; use the setup form below to join a network.';
        } else if (result.networkMode === 'site_wifi' && result.firebaseReachable) {
          connectionHelp.textContent =
            'The Pi joined site Wi-Fi and can reach the Firebase server. Authentication and database rules are checked separately during sync.';
        } else if (result.networkMode === 'site_wifi') {
          connectionHelp.textContent =
            'The Pi joined the saved site Wi-Fi, but Firebase is not reachable yet. Check internet access, then this status will refresh.';
        } else if (result.firebaseReachable) {
          connectionHelp.textContent =
            'The Pi can reach the Firebase server through its current network. Authentication and database rules are checked separately during sync.';
        } else {
          connectionHelp.textContent =
            'The Pi cannot reach Firebase. Test results remain queued locally and will sync when connectivity returns.';
        }
      } catch (error) {
        networkMode.textContent = 'Status unavailable';
        networkMode.className = 'connection-value offline';
        firebaseStatus.textContent = 'Not confirmed';
        firebaseStatus.className = 'connection-value offline';
        connectionHelp.textContent = error.message || 'Unable to check the Pi network.';
      } finally {
        refreshNetworkButton.disabled = false;
      }
    };
    refreshNetworkButton.addEventListener('click', refreshNetworkStatus);
    refreshNetworkStatus();
    window.setInterval(refreshNetworkStatus, 15000);
    const scanNetworks = async () => {
      scanButton.disabled = true;
      networkStatus.textContent = 'Scanning nearby Wi-Fi networks...';
      try {
        const response = await fetch('/api/wifi');
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'Unable to scan Wi-Fi networks.');
        networkSelect.replaceChildren(new Option('Choose a network', ''));
        for (const network of result.networks) {
          const security = network.security ? ' - ' + network.security : '';
          networkSelect.add(new Option(
            network.ssid + ' - ' + network.signal + '%' + security,
            network.ssid
          ));
        }
        networkStatus.textContent = result.networks.length
          ? 'Choose your network from the list.'
          : 'No networks found. Try scanning again or enter a hidden network manually.';
      } catch (error) {
        networkStatus.textContent = error.message || 'Unable to scan Wi-Fi networks.';
      } finally {
        scanButton.disabled = false;
      }
    };
    scanButton.addEventListener('click', scanNetworks);
    document.querySelector('details').addEventListener('toggle', (event) => {
      if (event.currentTarget.open && networkSelect.options.length === 1) scanNetworks();
    });
    manualNetwork.addEventListener('change', () => {
      manualSsidLabel.hidden = !manualNetwork.checked;
      manualSsid.required = manualNetwork.checked;
      networkSelect.required = !manualNetwork.checked;
      networkSelect.disabled = manualNetwork.checked;
    });
    document.getElementById('wifi-form').addEventListener('submit', async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      networkStatus.textContent = 'Connecting to the selected network...';
      try {
        const response = await fetch('/api/wifi', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            ssid: manualNetwork.checked ? manualSsid.value : networkSelect.value,
            password: form.elements.password.value
          })
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'Unable to configure Wi-Fi.');
        form.reset();
        networkStatus.textContent = result.message;
      } catch (error) {
        networkStatus.textContent = error.message || 'Unable to configure Wi-Fi.';
      } finally {
        button.disabled = false;
      }
    });
  </script>
</body>
</html>
"""


class CameraFrameBuffer:
    def __init__(self):
        self._condition = threading.Condition()
        self._jpeg = None
        self._version = 0

    def publish(self, jpeg):
        with self._condition:
            self._jpeg = jpeg
            self._version += 1
            self._condition.notify_all()

    def wait_for_frame(self, previous_version, timeout=1):
        with self._condition:
            self._condition.wait_for(
                lambda: self._version != previous_version,
                timeout=timeout,
            )
            return self._version, self._jpeg


class CameraPreviewServer:
    def __init__(self, host="0.0.0.0", port=8080, frame_buffer=None):
        self.frame_buffer = frame_buffer or CameraFrameBuffer()
        frame_source = self.frame_buffer

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(CAMERA_PREVIEW_PAGE)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(CAMERA_PREVIEW_PAGE)
                    return

                if self.path == "/api/wifi":
                    try:
                        networks = scan_site_wifi(self.client_address[0])
                    except PermissionError as error:
                        self._send_json(403, {"error": str(error)})
                    except (ValueError, RuntimeError) as error:
                        self._send_json(502, {"error": str(error)})
                    else:
                        self._send_json(200, {"networks": networks})
                    return

                if self.path == "/api/network-status":
                    try:
                        status = get_network_status()
                    except RuntimeError as error:
                        self._send_json(503, {"error": str(error)})
                    else:
                        self._send_json(200, status)
                    return

                if self.path != "/stream.mjpg":
                    self.send_error(404)
                    return

                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    "multipart/x-mixed-replace; boundary=frame",
                )
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Connection", "close")
                self.end_headers()

                version = 0
                try:
                    while True:
                        version, jpeg = frame_source.wait_for_frame(version)
                        if jpeg is None:
                            continue
                        self.wfile.write(
                            b"--frame\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            + f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
                            + jpeg
                            + b"\r\n"
                        )
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return

            def do_POST(self):
                if self.path != "/api/wifi":
                    self.send_error(404)
                    return

                try:
                    origin = self.headers.get("Origin")
                    if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                        raise PermissionError("Wi-Fi setup requests must come from this page")
                    content_type = self.headers.get("Content-Type", "").split(";", 1)[0]
                    if content_type.strip().lower() != "application/json":
                        raise ValueError("Expected JSON Wi-Fi settings")
                    content_length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < content_length <= 1024:
                        raise ValueError("Invalid request size")
                    payload = json.loads(self.rfile.read(content_length))
                    if not isinstance(payload, dict):
                        raise ValueError("Invalid Wi-Fi settings")
                    message = configure_site_wifi(
                        self.client_address[0],
                        payload.get("ssid"),
                        payload.get("password"),
                    )
                except PermissionError as error:
                    self._send_json(403, {"error": str(error)})
                except (ValueError, json.JSONDecodeError) as error:
                    self._send_json(400, {"error": str(error)})
                except RuntimeError as error:
                    self._send_json(502, {"error": str(error)})
                else:
                    self._send_json(200, {"message": message})
                    threading.Thread(
                        target=activate_site_wifi,
                        name="yuta-site-wifi-activation",
                        daemon=True,
                    ).start()

            def _send_json(self, status, payload):
                response = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(response)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(response)
                self.wfile.flush()

            def log_message(self, _format, *_args):
                return

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._server.daemon_threads = True
        self._thread = None
        self._last_frame_at = 0.0
        self._publish_interval = 1 / 8

    @property
    def address(self):
        return self._server.server_address

    def start(self):
        if self._thread is not None:
            raise RuntimeError("Camera preview server has already been started")
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="yuta-camera-preview",
            daemon=True,
        )
        self._thread.start()

    def publish_frame(self, frame, cv2_module):
        now = time.monotonic()
        if now - self._last_frame_at < self._publish_interval:
            return

        height, width = frame.shape[:2]
        if width > 960:
            resized_height = round(height * 960 / width)
            frame = cv2_module.resize(frame, (960, resized_height))
        success, encoded = cv2_module.imencode(
            ".jpg",
            frame,
            [cv2_module.IMWRITE_JPEG_QUALITY, 75],
        )
        if not success:
            raise RuntimeError("Unable to encode a camera preview frame")

        self.frame_buffer.publish(encoded.tobytes())
        self._last_frame_at = now

    def close(self):
        if self._thread is not None:
            self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
