import ipaddress
import json
import math
import os
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


SETUP_NETWORK = ipaddress.ip_network("10.42.0.0/24")
WIFI_CONFIGURATOR = "/usr/local/sbin/yuta-configure-wifi"
FIREBASE_DATABASE_URL = os.getenv(
    "FIREBASE_DATABASE_URL",
    "https://yuta-db-default-rtdb.asia-southeast1.firebasedatabase.app",
).rstrip("/")
OCR_REGION_FIELDS = {"x", "y", "width", "height"}


def validate_ocr_region(region):
    if region is None:
        return None
    if not isinstance(region, dict) or set(region) != OCR_REGION_FIELDS:
        raise ValueError("OCR region must contain x, y, width, and height")

    coordinates = {}
    for field in OCR_REGION_FIELDS:
        value = region[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("OCR region coordinates must be numbers")
        try:
            numeric_value = float(value)
        except OverflowError as error:
            raise ValueError("OCR region coordinates must be finite") from error
        if not math.isfinite(numeric_value):
            raise ValueError("OCR region coordinates must be finite")
        coordinates[field] = numeric_value

    x, y = coordinates["x"], coordinates["y"]
    width, height = coordinates["width"], coordinates["height"]
    if (
        x < 0
        or y < 0
        or width <= 0
        or height <= 0
        or x + width > 1
        or y + height > 1
    ):
        raise ValueError("OCR region must fit inside the camera frame")
    return coordinates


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
                "action": "connect",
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
        "The Pi joined this Wi-Fi. This page may disconnect. "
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
            timeout=15,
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


def get_camera_ip_address():
    try:
        active_result = subprocess.run(
            ["nmcli", "-g", "NAME", "connection", "show", "--active"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Could not read the active Wi-Fi connection") from error

    active_connections = set(active_result.stdout.splitlines())
    profile = next(
        (name for name in ("YUTA-Site", "YUTA-Setup") if name in active_connections),
        None,
    )
    if profile is None:
        return None

    try:
        address_result = subprocess.run(
            [
                "nmcli",
                "-g",
                "IP4.ADDRESS",
                "connection",
                "show",
                "--active",
                "id",
                profile,
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"Could not read the IP address for {profile}") from error

    for candidate in address_result.stdout.splitlines():
        try:
            address = ipaddress.ip_interface(candidate.strip()).ip
        except ValueError:
            continue
        if isinstance(address, ipaddress.IPv4Address) and not address.is_unspecified:
            return str(address)
    return None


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
    :root { color-scheme: light; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace; background: #fbf9f5; color: #1c1917; }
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
    .frame { overflow: hidden; background: #1c1917; border: 2px solid #cbd5e1; }
    .frame-image { position: relative; width: 100%; touch-action: none; user-select: none; }
    .frame-image img { display: block; width: 100%; height: auto; max-height: 68vh; object-fit: contain; pointer-events: none; }
    .ocr-region-box { position: absolute; z-index: 1; border: 3px solid #a855f7; background: #a855f726; box-shadow: 0 0 0 9999px #00000055; pointer-events: none; }
    .ocr-monitor { position: absolute; z-index: 2; top: .65rem; right: .65rem; max-width: min(80%, 19rem); padding: .55rem .7rem; border: 2px solid #a8a29e; background: #1c1917eF; color: #fbf9f5; box-shadow: 0 2px 6px #0008; pointer-events: none; }
    .ocr-monitor-label { display: block; margin-bottom: .2rem; color: #d6d3d1; font-size: .58rem; font-weight: 900; letter-spacing: .14em; }
    #ocr-monitor-message { display: block; overflow-wrap: anywhere; font-size: .75rem; font-weight: 800; line-height: 1.35; }
    .ocr-monitor[data-phase="captured"] { border-color: #86efac; }
    .ocr-monitor[data-phase="candidate"] { border-color: #c084fc; }
    .ocr-monitor[data-phase="failed"], .ocr-monitor[data-phase="unreadable"] { border-color: #fca5a5; }
    .ocr-region-controls { display: grid; gap: .65rem; margin-top: .9rem; }
    .ocr-region-help, #ocr-region-status { margin: 0; color: #57534e; font-size: .75rem; line-height: 1.5; }
    .ocr-region-actions { display: flex; flex-wrap: wrap; gap: .65rem; }
    .ocr-region-actions button { min-height: 2.4rem; }
    .ocr-region-actions .secondary-button { background: #ede5d8; color: #1c1917; }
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
      .ocr-region-actions button { flex: 1 1 9rem; }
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
        <p class="subtitle">Live view and wireless setup for your tester. Select the meter display to focus OCR.</p>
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
        <div class="frame-image" id="frame-image">
          <img id="camera" src="/stream.mjpg" alt="Live camera feed">
          <div id="ocr-region-box" class="ocr-region-box" hidden></div>
          <div id="ocr-monitor" class="ocr-monitor" data-phase="waiting" role="status" aria-live="polite">
            <span class="ocr-monitor-label">OCR MONITOR</span>
            <strong id="ocr-monitor-message">Waiting for capture</strong>
          </div>
        </div>
      </div>
      <div class="ocr-region-controls">
        <p class="ocr-region-help">Drag a box around the large reading. OCR automatically analyzes extra space to the right for the M/G unit, and applies the box. The live video remains unchanged.</p>
        <div class="ocr-region-actions">
          <button type="button" id="apply-ocr-region">APPLY OCR BOX</button>
          <button type="button" class="secondary-button" id="clear-ocr-region">USE FULL FRAME</button>
        </div>
        <p id="ocr-region-status" role="status" aria-live="polite">Draw a box around the main meter reading.</p>
      </div>
    </section>
    <details>
      <summary>Set up site Wi-Fi</summary>
      <p>Scan for nearby WPA/WPA2-Personal Wi-Fi, choose a network, then enter its password. Hidden networks can be entered manually. Available only while connected to YUTA-Setup. Scanning uses recently seen networks for a faster result; wait a few seconds after enabling a hotspot before trying again.</p>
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
    const frameImage = document.getElementById('frame-image');
    const regionBox = document.getElementById('ocr-region-box');
    const regionStatus = document.getElementById('ocr-region-status');
    const applyRegionButton = document.getElementById('apply-ocr-region');
    const clearRegionButton = document.getElementById('clear-ocr-region');
    const ocrMonitor = document.getElementById('ocr-monitor');
    const ocrMonitorMessage = document.getElementById('ocr-monitor-message');
    let ocrRegion = null;
    let dragStart = null;
    let regionBeforeDrag = null;

    const validRegion = (region) => region &&
      ['x', 'y', 'width', 'height'].every((field) => Number.isFinite(region[field])) &&
      region.x >= 0 && region.y >= 0 && region.width > 0 && region.height > 0 &&
      region.x + region.width <= 1 && region.y + region.height <= 1;
    const drawRegion = () => {
      if (!validRegion(ocrRegion)) {
        regionBox.hidden = true;
        return;
      }
      regionBox.hidden = false;
      regionBox.style.left = (ocrRegion.x * 100) + '%';
      regionBox.style.top = (ocrRegion.y * 100) + '%';
      regionBox.style.width = (ocrRegion.width * 100) + '%';
      regionBox.style.height = (ocrRegion.height * 100) + '%';
    };
    const postRegion = async (region) => {
      const response = await fetch('/api/ocr-region', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ region })
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Unable to save the OCR box.');
      return result.region;
    };
    const restoreRegion = async () => {
      try {
        const saved = localStorage.getItem('yuta-ocr-region');
        if (saved) {
          const parsed = JSON.parse(saved);
          if (validRegion(parsed)) {
            ocrRegion = await postRegion(parsed);
            drawRegion();
            regionStatus.textContent = 'Saved OCR box restored. Include the full reading and M/G unit.';
            return;
          }
          localStorage.removeItem('yuta-ocr-region');
        }
        const response = await fetch('/api/ocr-region', { cache: 'no-store' });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'Unable to load the OCR box.');
        ocrRegion = result.region;
        drawRegion();
        if (validRegion(ocrRegion)) {
          regionStatus.textContent = 'OCR box loaded. Include the full reading and M/G unit.';
        }
      } catch (error) {
        regionStatus.textContent = error.message || 'Unable to load the OCR box.';
      }
    };
    const pointInFrame = (event) => {
      const bounds = frameImage.getBoundingClientRect();
      return {
        x: Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width)),
        y: Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height))
      };
    };
    frameImage.addEventListener('pointerdown', (event) => {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      regionBeforeDrag = validRegion(ocrRegion) ? { ...ocrRegion } : null;
      dragStart = pointInFrame(event);
      ocrRegion = { x: dragStart.x, y: dragStart.y, width: 0, height: 0 };
      frameImage.setPointerCapture(event.pointerId);
      drawRegion();
      regionStatus.textContent = 'Drag to include the complete large reading and its M/G unit.';
    });
    frameImage.addEventListener('pointermove', (event) => {
      if (!dragStart) return;
      const point = pointInFrame(event);
      ocrRegion = {
        x: Math.min(dragStart.x, point.x),
        y: Math.min(dragStart.y, point.y),
        width: Math.abs(point.x - dragStart.x),
        height: Math.abs(point.y - dragStart.y)
      };
      drawRegion();
    });
    frameImage.addEventListener('pointerup', () => {
      if (!dragStart) return;
      dragStart = null;
      regionBeforeDrag = null;
      if (!validRegion(ocrRegion) || ocrRegion.width < 0.02 || ocrRegion.height < 0.02) {
        ocrRegion = null;
        drawRegion();
        regionStatus.textContent = 'Box too small. Drag a larger box around the reading and unit.';
        return;
      }
      regionStatus.textContent = 'Box selected. Applying OCR region...';
      applyRegionButton.click();
    });
    frameImage.addEventListener('pointercancel', () => {
      if (!dragStart) return;
      dragStart = null;
      ocrRegion = regionBeforeDrag;
      regionBeforeDrag = null;
      drawRegion();
      regionStatus.textContent = 'Box selection cancelled.';
    });
    applyRegionButton.addEventListener('click', async () => {
      if (!validRegion(ocrRegion)) {
        regionStatus.textContent = 'Draw a box around the reading and M/G unit first.';
        return;
      }
      applyRegionButton.disabled = true;
      try {
        ocrRegion = await postRegion(ocrRegion);
        localStorage.setItem('yuta-ocr-region', JSON.stringify(ocrRegion));
        drawRegion();
        regionStatus.textContent = 'OCR box applied. Only this area will be analyzed.';
      } catch (error) {
        regionStatus.textContent = error.message || 'Unable to apply the OCR box.';
      } finally {
        applyRegionButton.disabled = false;
      }
    });
    clearRegionButton.addEventListener('click', async () => {
      clearRegionButton.disabled = true;
      try {
        await postRegion(null);
        localStorage.removeItem('yuta-ocr-region');
        ocrRegion = null;
        drawRegion();
        regionStatus.textContent = 'Using the full camera frame for OCR.';
      } catch (error) {
        regionStatus.textContent = error.message || 'Unable to clear the OCR box.';
      } finally {
        clearRegionButton.disabled = false;
      }
    });
    restoreRegion();

    const refreshOcrStatus = async () => {
      try {
        const response = await fetch('/api/ocr-status', { cache: 'no-store' });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || 'OCR status unavailable');
        ocrMonitor.dataset.phase = result.phase;
        ocrMonitorMessage.textContent = result.message;
      } catch (_error) {
        ocrMonitor.dataset.phase = 'unreadable';
        ocrMonitorMessage.textContent = 'OCR status unavailable';
      }
    };
    refreshOcrStatus();
    window.setInterval(refreshOcrStatus, 500);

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
      const previousLabel = scanButton.textContent;
      scanButton.textContent = 'SCANNING...';
      networkStatus.textContent = 'Scanning nearby Wi-Fi networks...';
      try {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), 18000);
        let response;
        try { response = await fetch('/api/wifi', { signal: controller.signal, cache: 'no-store' }); }
        finally { window.clearTimeout(timeout); }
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
        networkStatus.textContent = error.name === 'AbortError'
          ? 'Scanning is taking too long. Try again, or enter the network name manually.'
          : (error.message || 'Unable to scan Wi-Fi networks.');
      } finally {
        scanButton.disabled = false;
        scanButton.textContent = previousLabel;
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
      networkStatus.textContent = 'Checking the password and joining Wi-Fi. Keep this page open; it can take up to 30 seconds.';
      const controller = new AbortController();
      const timeout = window.setTimeout(() => controller.abort(), 35000);
      try {
        const response = await fetch('/api/wifi', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          signal: controller.signal,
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
        networkStatus.textContent = error.name === 'AbortError'
          ? 'The request timed out. Check the connection status above; if the Pi is still on YUTA-Setup, try again.'
          : (error.message || 'Unable to configure Wi-Fi.');
      } finally {
        window.clearTimeout(timeout);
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
    def __init__(self, host="0.0.0.0", port=8080, frame_buffer=None, region_path=None):
        self.frame_buffer = frame_buffer or CameraFrameBuffer()
        frame_source = self.frame_buffer
        self._ocr_region = None
        self._ocr_region_lock = threading.Lock()
        self._ocr_region_path = (
            Path(os.path.expanduser(region_path)) if region_path else None
        )
        if self._ocr_region_path is not None:
            try:
                stored_region = json.loads(self._ocr_region_path.read_text())
                self._ocr_region = validate_ocr_region(stored_region)
            except (OSError, json.JSONDecodeError, ValueError):
                self._ocr_region = None
        self._ocr_status = {
            "phase": "waiting",
            "message": "Waiting for capture",
            "valueGOhm": None,
        }
        self._ocr_status_lock = threading.Lock()
        preview_server = self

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

                if self.path == "/api/ocr-region":
                    self._send_json(200, {"region": preview_server.get_ocr_region()})
                    return

                if self.path == "/api/ocr-status":
                    self._send_json(200, preview_server.get_ocr_status())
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
                if self.path == "/api/ocr-region":
                    try:
                        origin = self.headers.get("Origin")
                        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                            raise PermissionError("OCR settings must come from this page")
                        content_type = self.headers.get("Content-Type", "").split(";", 1)[0]
                        if content_type.strip().lower() != "application/json":
                            raise ValueError("Expected JSON OCR settings")
                        content_length = int(self.headers.get("Content-Length", "0"))
                        if not 0 < content_length <= 1024:
                            raise ValueError("Invalid request size")
                        payload = json.loads(self.rfile.read(content_length))
                        if not isinstance(payload, dict) or set(payload) != {"region"}:
                            raise ValueError("Invalid OCR region settings")
                        region = preview_server.set_ocr_region(payload["region"])
                    except PermissionError as error:
                        self._send_json(403, {"error": str(error)})
                    except (ValueError, json.JSONDecodeError) as error:
                        self._send_json(400, {"error": str(error)})
                    except OSError as error:
                        self._send_json(500, {"error": f"Unable to save OCR box: {error}"})
                    else:
                        self._send_json(200, {"region": region})
                    return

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

    def get_ocr_region(self):
        with self._ocr_region_lock:
            return dict(self._ocr_region) if self._ocr_region else None

    def set_ocr_region(self, region):
        validated = validate_ocr_region(region)
        with self._ocr_region_lock:
            if self._ocr_region_path is not None:
                if validated is None:
                    try:
                        self._ocr_region_path.unlink()
                    except FileNotFoundError:
                        pass
                else:
                    self._ocr_region_path.parent.mkdir(parents=True, exist_ok=True)
                    temporary_path = self._ocr_region_path.with_suffix(
                        self._ocr_region_path.suffix + ".tmp"
                    )
                    temporary_path.write_text(json.dumps(validated))
                    os.replace(temporary_path, self._ocr_region_path)
            self._ocr_region = validated
            return dict(validated) if validated else None

    def get_ocr_status(self):
        with self._ocr_status_lock:
            return dict(self._ocr_status)

    def set_ocr_status(self, phase, message, value_gohm=None):
        with self._ocr_status_lock:
            self._ocr_status = {
                "phase": phase,
                "message": f"{value_gohm:g}" if value_gohm is not None else message,
                "valueGOhm": value_gohm,
            }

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
