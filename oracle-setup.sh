#!/usr/bin/env bash
# Oracle Cloud Always Free VM setup for TraderGPT Cloud (Ubuntu 22.04/24.04, ARM or AMD).
# Run from the folder containing app.py, model.json, requirements.txt:
#   chmod +x oracle-setup.sh && ./oracle-setup.sh
set -e
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip
sudo mkdir -p /opt/tradergpt
sudo cp app.py model.json requirements.txt /opt/tradergpt/
sudo chown -R "$USER":"$USER" /opt/tradergpt
cd /opt/tradergpt
python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt
if [ ! -f .env ]; then
  cat > .env <<'EOF'
TELEGRAM_BOT_TOKEN=PUT_YOUR_BOTFATHER_TOKEN_HERE
TELEGRAM_POLLING=1
ALLOW_ANON=1
EOF
  chmod 600 .env
  echo "Edit /opt/tradergpt/.env and set TELEGRAM_BOT_TOKEN, then: sudo systemctl restart tradergpt-cloud"
fi
sudo cp tradergpt-cloud.service /etc/systemd/system/tradergpt-cloud.service
sudo systemctl daemon-reload
sudo systemctl enable --now tradergpt-cloud
sleep 2
sudo systemctl status tradergpt-cloud --no-pager || true
echo "Health: http://$(curl -s ifconfig.me):8000/health"
