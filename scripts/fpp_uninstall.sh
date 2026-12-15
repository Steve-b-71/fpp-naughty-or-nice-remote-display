#!/bin/bash
set -e

. "${FPPDIR}/scripts/common"

PLUGIN_NAME="fpp-naughty-or-nice-remote-display"
LEGACY_PLUGIN_NAME="fpp-naughty-or-nice"
PLUGIN_DATA_DIR="${MEDIADIR}/plugindata/${PLUGIN_NAME}"
PLUGIN_SETTINGS="${MEDIADIR}/config/plugin.${PLUGIN_NAME}"
LEGACY_PLUGIN_DATA_DIR="${MEDIADIR}/plugindata/${LEGACY_PLUGIN_NAME}"
LEGACY_PLUGIN_SETTINGS="${MEDIADIR}/config/plugin.${LEGACY_PLUGIN_NAME}"
GPIO_SERVICE="${PLUGIN_NAME}-gpio.service"
LIVE_VIEW_SERVICE="${PLUGIN_NAME}-live-view.service"
REMOTE_RECEIVER_SERVICE="${PLUGIN_NAME}-remote-receiver.service"

systemctl disable --now "${GPIO_SERVICE}" 2>/dev/null || true
systemctl disable --now "${LIVE_VIEW_SERVICE}" 2>/dev/null || true
systemctl disable --now "${REMOTE_RECEIVER_SERVICE}" 2>/dev/null || true
systemctl disable --now "${LEGACY_PLUGIN_NAME}-gpio.service" 2>/dev/null || true
systemctl disable --now "${LEGACY_PLUGIN_NAME}-live-view.service" 2>/dev/null || true
systemctl disable --now "${LEGACY_PLUGIN_NAME}-remote-receiver.service" 2>/dev/null || true
rm -f -- "/etc/systemd/system/${GPIO_SERVICE}"
rm -f -- "/etc/systemd/system/${LIVE_VIEW_SERVICE}"
rm -f -- "/etc/systemd/system/${REMOTE_RECEIVER_SERVICE}"
rm -f -- "/etc/systemd/system/${LEGACY_PLUGIN_NAME}-gpio.service"
rm -f -- "/etc/systemd/system/${LEGACY_PLUGIN_NAME}-live-view.service"
rm -f -- "/etc/systemd/system/${LEGACY_PLUGIN_NAME}-remote-receiver.service"
systemctl daemon-reload

if [ "${FPP_PLUGIN_REINSTALL:-0}" != "1" ]; then
    if [ -d "${PLUGIN_DATA_DIR}" ]; then
        rm -rf -- "${PLUGIN_DATA_DIR}"
    fi
    if [ -d "${LEGACY_PLUGIN_DATA_DIR}" ]; then
        rm -rf -- "${LEGACY_PLUGIN_DATA_DIR}"
    fi
    rm -f -- "${PLUGIN_SETTINGS}"
    rm -f -- "${LEGACY_PLUGIN_SETTINGS}"
fi
