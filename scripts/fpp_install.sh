#!/bin/bash
set -e

# FPP resolves the declared apt dependencies from pluginInfo.json before this
# script runs. This manages a separate plugin service without changing FPP.
. "${FPPDIR}/scripts/common"

PLUGIN_NAME="fpp-naughty-or-nice"
PLUGIN_DIR="${MEDIADIR}/plugins/${PLUGIN_NAME}"
DATA_DIR="${MEDIADIR}/plugindata/${PLUGIN_NAME}"
LOG_DIR="${MEDIADIR}/logs"

cat > "/etc/systemd/system/${PLUGIN_NAME}-gpio.service" <<EOF
[Unit]
Description=Naughty or Nice GPIO photo trigger
After=local-fs.target

[Service]
Type=simple
User=fpp
WorkingDirectory=${PLUGIN_DIR}/scripts
ExecStart=/usr/bin/python3 ${PLUGIN_DIR}/scripts/gpio_monitor.py --settings ${DATA_DIR}/gpio-settings.json --worker ${PLUGIN_DIR}/scripts/worker.py --log ${LOG_DIR}/plugin-${PLUGIN_NAME}-gpio.log --data-directory ${DATA_DIR}
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now "${PLUGIN_NAME}-gpio.service"
