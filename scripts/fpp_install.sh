#!/bin/bash
set -e

# FPP resolves the declared apt dependencies from pluginInfo.json before this
# script runs. No FPP service or core configuration is changed by this plugin.
. "${FPPDIR}/scripts/common"
