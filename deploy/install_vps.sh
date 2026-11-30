#!/usr/bin/env bash
set -euo pipefail

# OutboundOS 24/7 Cloud VPS / Oracle Free Tier (ARM64 & x86_64) Installer
# Installs Python venv, dependencies, and a persistent systemd service.

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_USER="${SUDO_USER:-$USER}"
PYTHON_BIN="$(command -v python3 || true)"

if [ -z "$PYTHON_BIN" ]; then
  echo "[*] Installing Python 3..."
  sudo apt-get update -y
  sudo apt-get install -y python3 python3-venv python3-pip
  PYTHON_BIN="$(command -v python3)"
fi

cd "$APP_DIR"
mkdir -p data logs

if [ ! -d ".venv" ]; then
  echo "[*] Creating virtual environment..."
  "$PYTHON_BIN" -m venv .venv
fi

echo "[*] Installing dependencies..."
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp .env.example .env
  echo "[!] Created .env from .env.example — remember to add your API keys in $APP_DIR/.env"
fi

echo "[*] Creating systemd service (/etc/systemd/system/outboundos.service)..."
sudo tee /etc/systemd/system/outboundos.service >/dev/null <<EOF
[Unit]
Description=OutboundOS 24/7 Autonomous Outreach Daemon
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=-$APP_DIR/.env
ExecStart=$APP_DIR/.venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 8000
Restart=always
RestartSec=5
StandardOutput=append:$APP_DIR/logs/agent_daemon.log
StandardError=append:$APP_DIR/logs/agent_daemon.log

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable outboundos
sudo systemctl restart outboundos

echo ""
echo "[OK] OutboundOS is now running 24/7 as a systemd service!"
echo "     • Web Chat UI : http://$(hostname -I | awk '{print $1}'):8000/chat"
echo "     • Dashboard   : http://$(hostname -I | awk '{print $1}'):8000/"
echo "     • Logs        : tail -f $APP_DIR/logs/agent_daemon.log"
echo "     • CLI Chat    : cd $APP_DIR && .venv/bin/python chat.py"
