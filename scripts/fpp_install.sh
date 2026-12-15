#!/bin/bash
set -e

# FPP resolves the declared apt dependencies from pluginInfo.json before this
# script runs. These are separate plugin services; FPP itself is not changed.
. "${FPPDIR}/scripts/common"

PLUGIN_NAME="fpp-naughty-or-nice-remote-display"
LEGACY_PLUGIN_NAME="fpp-naughty-or-nice"
PLUGIN_DIR="${MEDIADIR}/plugins/${PLUGIN_NAME}"
DATA_DIR="${MEDIADIR}/plugindata/${PLUGIN_NAME}"
LOG_DIR="${LOGDIR}"

mkdir -p "${DATA_DIR}"
chmod 0700 "${DATA_DIR}"
chown fpp:fpp "${DATA_DIR}"

# Preserve settings and data from releases that used the shorter repoName.
LEGACY_DATA_DIR="${MEDIADIR}/plugindata/${LEGACY_PLUGIN_NAME}"
LEGACY_SETTINGS="${MEDIADIR}/config/plugin.${LEGACY_PLUGIN_NAME}"
NEW_SETTINGS="${MEDIADIR}/config/plugin.${PLUGIN_NAME}"
if [ -d "${LEGACY_DATA_DIR}" ] && [ ! -f "${DATA_DIR}/legacy-migration" ]; then
    cp -a "${LEGACY_DATA_DIR}/." "${DATA_DIR}/"
    touch "${DATA_DIR}/legacy-migration"
fi
if [ -f "${LEGACY_SETTINGS}" ] && [ ! -f "${NEW_SETTINGS}" ]; then
    cp -p "${LEGACY_SETTINGS}" "${NEW_SETTINGS}"
fi
chown -R fpp:fpp "${DATA_DIR}"

# Stop units created by the pre-rename package so two copies cannot compete.
for LEGACY_SERVICE in "${LEGACY_PLUGIN_NAME}-gpio.service" "${LEGACY_PLUGIN_NAME}-live-view.service" "${LEGACY_PLUGIN_NAME}-remote-receiver.service"; do
    systemctl disable --now "${LEGACY_SERVICE}" 2>/dev/null || true
    rm -f "/etc/systemd/system/${LEGACY_SERVICE}"
done

cat > "/etc/systemd/system/${PLUGIN_NAME}-gpio.service" <<EOF
[Unit]
Description=Naughty or Nice GPIO photo trigger
After=local-fs.target

[Service]
Type=simple
User=fpp
WorkingDirectory=${PLUGIN_DIR}/scripts
ExecStart=/usr/bin/python3 ${PLUGIN_DIR}/scripts/gpio_monitor.py --settings ${DATA_DIR}/gpio-settings.json --worker ${PLUGIN_DIR}/scripts/worker.py --log ${LOG_DIR}/plugin-${PLUGIN_NAME}.log --data-directory ${DATA_DIR}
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
ExecStart=/usr/bin/python3 ${PLUGIN_DIR}/scripts/live_view.py --data-directory ${DATA_DIR} --log ${LOG_DIR}/plugin-${PLUGIN_NAME}.log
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
ExecStart=/usr/bin/python3 ${PLUGIN_DIR}/scripts/remote_receiver.py --settings ${DATA_DIR}/receiver-settings.json --data-directory ${DATA_DIR} --log ${LOG_DIR}/plugin-${PLUGIN_NAME}.log --port 8766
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
