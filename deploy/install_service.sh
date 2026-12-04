#!/bin/bash
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cat <<UNIT | sudo tee /etc/systemd/system/tw-oddlot-bot.service >/dev/null
[Unit]
Description=TW odd-lot notification bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python main.py
Restart=always
RestartSec=20
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now tw-oddlot-bot
sleep 15
systemctl is-active tw-oddlot-bot
tail -5 "$DIR/logs/bot.log"
