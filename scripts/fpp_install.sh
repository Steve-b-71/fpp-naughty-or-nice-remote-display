#!/bin/bash
set -e

# FPP resolves the declared apt dependencies from pluginInfo.json before this
# script runs. These are separate plugin services; FPP itself is not changed.
. "${FPPDIR}/scripts/common"

PLUGIN_NAME="fpp-naughty-or-nice"
PLUGIN_DIR="${MEDIADIR}/plugins/${PLUGIN_NAME}"
DATA_DIR="${MEDIADIR}/plugindata/${PLUGIN_NAME}"
LOG_DIR="${MEDIADIR}/logs"

# python3-opencv is only needed for the live camera view and is imported lazily,
# so install it best-effort: a failure (e.g. an interrupted dpkg) must not
# abort the whole plugin install.
(
    dpkg --configure -a || true
    apt-get install -y python3-opencv
) || echo "WARNING: could not install python3-opencv; live view will be unavailable until 'sudo apt-get install python3-opencv' succeeds."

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

cat > "/etc/systemd/system/${PLUGIN_NAME}-live-view.service" <<EOF
[Unit]
Description=Naughty or Nice live camera view
After=local-fs.target

[Service]
Type=simple
User=fpp
WorkingDirectory=${PLUGIN_DIR}/scripts
ExecStart=/usr/bin/python3 ${PLUGIN_DIR}/scripts/live_view.py --data-directory ${DATA_DIR} --log ${LOG_DIR}/plugin-${PLUGIN_NAME}-live-view.log
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > "/etc/systemd/system/${PLUGIN_NAME}-remote-receiver.service" <<EOF
[Unit]
Description=Naughty or Nice authenticated photo receiver
After=local-fs.target network.target

[Service]
Type=simple
User=fpp
WorkingDirectory=${PLUGIN_DIR}/scripts
ExecStart=/usr/bin/python3 ${PLUGIN_DIR}/scripts/remote_receiver.py --settings ${DATA_DIR}/receiver-settings.json --data-directory ${DATA_DIR} --log ${LOG_DIR}/plugin-${PLUGIN_NAME}-remote-receiver.log --port 8766
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now "${PLUGIN_NAME}-gpio.service"
systemctl enable --now "${PLUGIN_NAME}-live-view.service"
systemctl enable --now "${PLUGIN_NAME}-remote-receiver.service"
systemctl restart "${PLUGIN_NAME}-gpio.service"
systemctl restart "${PLUGIN_NAME}-live-view.service"
