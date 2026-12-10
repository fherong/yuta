#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run this installer with sudo: sudo bash deploy/install-yuta-ocr-service.sh <pi-username>" >&2
  exit 1
fi

SERVICE_USER="${1:-}"
SERIAL_PORT="${2:-/dev/ttyACM0}"
CAMERA_BACKEND="${3:-picamera2}"
if [[ ! "$SERVICE_USER" =~ ^[a-z_][a-z0-9_-]*[$]?$ ]] || ! id "$SERVICE_USER" >/dev/null 2>&1; then
  echo "Usage: sudo bash deploy/install-yuta-ocr-service.sh <pi-username> [serial-port] [picamera2|usb]" >&2
  exit 2
fi
if [[ ! "$SERIAL_PORT" =~ ^[a-zA-Z0-9_./:-]+$ ]]; then
  echo "Invalid serial port path." >&2
  exit 2
fi
if [[ "$CAMERA_BACKEND" != "picamera2" && "$CAMERA_BACKEND" != "usb" ]]; then
  echo "Camera backend must be 'picamera2' or 'usb'." >&2
  exit 2
fi

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
PYTHON="$PROJECT_DIR/.venv/bin/python"
if [[ ! "$PROJECT_DIR" =~ ^/[a-zA-Z0-9_./-]+$ ]]; then
  echo "Move the repository to a path using only letters, numbers, '.', '_', '/', or '-' before installing the service." >&2
  exit 1
fi
if [[ ! -f "$PROJECT_DIR/gateway.py" || ! -x "$PYTHON" ]]; then
  echo "Expected gateway.py and an executable .venv/bin/python in $PROJECT_DIR." >&2
  echo "Set up the repository and Python environment before installing the startup service." >&2
  exit 1
fi
if ! getent group dialout >/dev/null || ! getent group video >/dev/null; then
  echo "The dialout and video groups are required for Arduino and camera access." >&2
  exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
  echo "systemd is required to install the Raspberry Pi startup service." >&2
  exit 1
fi

escape_sed_replacement() {
  printf '%s' "$1" | sed 's/[\\&|]/\\&/g'
}

TEMPLATE="$PROJECT_DIR/deploy/yuta-ocr-gateway.service"
if [[ ! -f "$TEMPLATE" ]]; then
  echo "Service template not found: $TEMPLATE" >&2
  exit 1
fi

TMP_UNIT="$(mktemp)"
trap 'rm -f "$TMP_UNIT"' EXIT
sed \
  -e "s|@SERVICE_USER@|$(escape_sed_replacement "$SERVICE_USER")|g" \
  -e "s|@PROJECT_DIR@|$(escape_sed_replacement "$PROJECT_DIR")|g" \
  -e "s|@SERIAL_PORT@|$(escape_sed_replacement "$SERIAL_PORT")|g" \
  -e "s|@CAMERA_BACKEND@|$(escape_sed_replacement "$CAMERA_BACKEND")|g" \
  "$TEMPLATE" > "$TMP_UNIT"

install -o root -g root -m 0644 "$TMP_UNIT" /etc/systemd/system/yuta-ocr-gateway.service
install -o root -g root -m 0755 "$PROJECT_DIR/deploy/yuta-poweroff" /usr/local/sbin/yuta-poweroff
printf '%s ALL=(root) NOPASSWD: /usr/local/sbin/yuta-poweroff --check, /usr/local/sbin/yuta-poweroff --poweroff\n' "$SERVICE_USER" \
  > /etc/sudoers.d/yuta-shutdown
chmod 0440 /etc/sudoers.d/yuta-shutdown
visudo -cf /etc/sudoers.d/yuta-shutdown
systemctl daemon-reload
systemctl enable --now yuta-ocr-gateway.service

printf 'YUTA OCR gateway is installed and enabled to start on boot.\n'
printf 'Check status with: systemctl status yuta-ocr-gateway.service\n'
printf 'Follow logs with: journalctl -u yuta-ocr-gateway.service -f\n'
