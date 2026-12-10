<?php

while (ob_get_level() > 0) {
    ob_end_clean();
}
if (session_status() === PHP_SESSION_ACTIVE) {
    session_write_close();
}

$context = stream_context_create(array(
    'http' => array(
        'timeout' => 10,
        'ignore_errors' => true
    )
));
$stream = @fopen('http://127.0.0.1:8765/stream', 'rb', false, $context);
if ($stream === false) {
    http_response_code(503);
    header('Content-Type: text/plain; charset=utf-8');
    echo 'The live-view service is unavailable.';
    exit;
}

$statusLine = isset($http_response_header[0]) ? $http_response_header[0] : '';
if (!preg_match('/\s200\s/', $statusLine)) {
    http_response_code(503);
    header('Content-Type: text/plain; charset=utf-8');
    echo stream_get_contents($stream);
    fclose($stream);
    exit;
}

if (session_status() === PHP_SESSION_ACTIVE) {
    session_write_close();
}
set_time_limit(0);
ini_set('zlib.output_compression', '0');
header('Content-Type: multipart/x-mixed-replace; boundary=frame');
header('Cache-Control: no-store, no-cache, must-revalidate');
header('X-Accel-Buffering: no');

while (!feof($stream) && !connection_aborted()) {
    $chunk = fread($stream, 8192);
    if ($chunk === false) {
        break;
    }
    if ($chunk === '') {
        $streamStatus = stream_get_meta_data($stream);
        if (!empty($streamStatus['timed_out'])) {
            break;
        }
        continue;
    }
    echo $chunk;
    flush();
}

fclose($stream);
exit;
