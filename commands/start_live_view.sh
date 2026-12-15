#!/bin/sh
PHP_BIN="$(command -v php || true)"
if [ -z "${PHP_BIN}" ] && [ -x /usr/bin/php ]; then
    PHP_BIN=/usr/bin/php
fi
if [ -z "${PHP_BIN}" ]; then
    echo "PHP is unavailable; install the FPP PHP runtime." >&2
    exit 127
fi
exec "${PHP_BIN}" "$(dirname "$0")/command.php" start_live_view
