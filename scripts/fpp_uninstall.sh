#!/bin/bash
set -e

. "${FPPDIR}/scripts/common"

PLUGIN_NAME="fpp-naughty-or-nice"
PLUGIN_DATA_DIR="${MEDIADIR}/plugindata/${PLUGIN_NAME}"
PLUGIN_SETTINGS="${MEDIADIR}/config/plugin.${PLUGIN_NAME}"

if [ -d "${PLUGIN_DATA_DIR}" ]; then
    rm -rf -- "${PLUGIN_DATA_DIR}"
fi

if [ "${FPP_PLUGIN_REINSTALL:-0}" != "1" ]; then
    rm -f -- "${PLUGIN_SETTINGS}"
fi
