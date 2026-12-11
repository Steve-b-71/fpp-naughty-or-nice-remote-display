<?php

$skipJSsettings = true;
$fppDir = getenv('FPPDIR') ?: '/opt/fpp';
require_once $fppDir . '/www/config.php';
require_once $fppDir . '/www/common.php';
define('NON_COMMAND_MODE', true);
require_once __DIR__ . '/../content.php';

$action = $argv[1] ?? '';
$pluginSettings = non_read_settings();
$error = '';
if ($action === 'stop_live_view') {
    $success = non_live_view_control('stop', array(), $error, true);
} elseif ($action === 'take_photo') {
    $success = non_trigger_worker($pluginSettings, $error);
} elseif ($action === 'start_live_view') {
    if ($pluginSettings['role'] !== 'sender') {
        $success = false;
        $error = 'HDMI live view is available only in the Camera station role.';
    } else {
        $success = non_live_view_control('start', $pluginSettings, $error, true);
    }
} else {
    $success = false;
    $error = 'Unknown plugin command.';
}

if (!$success) {
    fwrite(STDERR, $error . PHP_EOL);
    exit(1);
}
echo ($action === 'take_photo' ? 'Capture request queued.' : 'Live-view request queued.') . PHP_EOL;
