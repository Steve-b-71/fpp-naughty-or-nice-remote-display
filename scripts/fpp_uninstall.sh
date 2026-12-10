#!/bin/bash
set -e

. "${FPPDIR}/scripts/common"

PLUGIN_NAME="fpp-naughty-or-nice"
PLUGIN_DATA_DIR="${MEDIADIR}/plugindata/${PLUGIN_NAME}"
PLUGIN_SETTINGS="${MEDIADIR}/config/plugin.${PLUGIN_NAME}"
GPIO_SERVICE="${PLUGIN_NAME}-gpio.service"
LIVE_VIEW_SERVICE="${PLUGIN_NAME}-live-view.service"
REMOTE_RECEIVER_SERVICE="${PLUGIN_NAME}-remote-receiver.service"

systemctl disable --now "${GPIO_SERVICE}" 2>/dev/null || true
systemctl disable --now "${LIVE_VIEW_SERVICE}" 2>/dev/null || true
systemctl disable --now "${REMOTE_RECEIVER_SERVICE}" 2>/dev/null || true
rm -f -- "/etc/systemd/system/${GPIO_SERVICE}"
rm -f -- "/etc/systemd/system/${LIVE_VIEW_SERVICE}"
rm -f -- "/etc/systemd/system/${REMOTE_RECEIVER_SERVICE}"
systemctl daemon-reload

if [ -d "${PLUGIN_DATA_DIR}" ]; then
    rm -rf -- "${PLUGIN_DATA_DIR}"
fi

if [ "${FPP_PLUGIN_REINSTALL:-0}" != "1" ]; then
    rm -f -- "${PLUGIN_SETTINGS}"
fi
