#!/usr/bin/env bash
# Oracle Cloud Always Free VM bootstrap for Lead Machine (Ubuntu 22.04/24.04, ARM ok).
# Run as the VM's default user (ubuntu/opc) AFTER creating the VM — see DEPLOY.md.
set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/lead-machine}"
REPO_URL="${REPO_URL:-}"   # e.g. https://github.com/YOU/lead-machine.git

sudo apt-get update -y
sudo apt-get install -y git curl python3 python3-venv python3-pip nodejs npm chromium-browser || \
sudo apt-get install -y git curl python3 python3-venv python3-pip nodejs npm chromium

if [ -n "$REPO_URL" ]; then
  [ -d "$APP_DIR" ] || git clone "$REPO_URL" "$APP_DIR"
fi
cd "$APP_DIR"

python3 -m venv .venv
./.venv/bin/pip install -U pip
./.venv/bin/pip install -e .
./.venv/bin/python -m playwright install --with-deps chromium || true
npm install lighthouse @playwright/mcp axe-core || true

[ -f .env ] || cp .env.example .env
mkdir -p data/reports

# systemd service: runs the web UI on :8777 forever, restarts on crash/reboot
sudo tee /etc/systemd/system/lead-machine.service >/dev/null <<EOF
[Unit]
Description=Lead Machine
After=network.target

[Service]
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python -m lead_stack.cli serve --port 8777
Restart=always
RestartSec=5
User=$USER

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now lead-machine
echo "Lead Machine running: http://<VM-PUBLIC-IP>:8777  (open port 8777 in the VM security list + NSG)"
echo "Daily batch (optional cron): 0 6 * * * cd $APP_DIR && .venv/bin/python -m lead_stack.cli batch 'plumber in Austin, Texas' >> data/daily.log 2>&1"
