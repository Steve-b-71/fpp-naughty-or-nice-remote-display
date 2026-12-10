<?php

const NON_PLUGIN_NAME = 'fpp-naughty-or-nice';
const NON_LIVE_VIEW_URL = 'http://127.0.0.1:8765';
const NON_DEFAULTS = array(
    'camera' => '/dev/video0',
    'resolution' => '640x480',
    'model' => '',
    'verdictMode' => 'random',
    'duration' => 10,
    'naughtyCaption' => 'The elves are watching!',
    'niceCaption' => 'Santa says keep it up!',
    'frameStyle' => 'classic',
    'gpioPin' => 0
);

function non_h($value)
{
    return htmlspecialchars((string)$value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function non_read_settings()
{
    $stored = ReadSettingFromFile('Settings', NON_PLUGIN_NAME);
    if ($stored !== false) {
        $decoded = json_decode($stored, true);
        if (is_array($decoded)) {
            return array_merge(NON_DEFAULTS, $decoded);
        }
    }
    return NON_DEFAULTS;
}

function non_clean_text($value, $maxLength)
{
    if (!is_string($value)) {
        return '';
    }
    $value = trim((string)$value);
    $value = preg_replace('/[\x00-\x1F\x7F]/u', ' ', $value);
    if ($value === null) {
        return '';
    }
    return function_exists('mb_substr')
        ? mb_substr($value, 0, $maxLength, 'UTF-8')
        : substr($value, 0, $maxLength);
}

function non_post_string($input, $key)
{
    return isset($input[$key]) && is_string($input[$key]) ? trim($input[$key]) : '';
}

function non_validate_settings($input, &$errors)
{
    $settings = array(
        'camera' => non_post_string($input, 'camera'),
        'resolution' => non_post_string($input, 'resolution'),
        'model' => non_post_string($input, 'model'),
        'verdictMode' => non_post_string($input, 'verdictMode'),
        'duration' => non_post_string($input, 'duration'),
        'naughtyCaption' => non_clean_text(isset($input['naughtyCaption']) ? $input['naughtyCaption'] : '', 100),
        'niceCaption' => non_clean_text(isset($input['niceCaption']) ? $input['niceCaption'] : '', 100),
        'frameStyle' => non_post_string($input, 'frameStyle'),
        'gpioPin' => non_post_string($input, 'gpioPin')
    );

    if (!preg_match('#^/dev/video[0-9]+$#', $settings['camera'])) {
        $errors[] = 'Choose a camera device such as /dev/video0.';
    }
    if (!in_array($settings['resolution'], array('320x240', '640x480', '1280x720'), true)) {
        $errors[] = 'Choose one of the supported camera resolutions.';
    }
    if ($settings['model'] !== '' &&
        (!preg_match('/^[A-Za-z0-9 _.-]{1,64}$/', $settings['model']) ||
         strpos($settings['model'], '..') !== false)) {
        $errors[] = 'The overlay model name contains unsupported characters.';
    }
    if (!in_array($settings['verdictMode'], array('random', 'naughty', 'nice'), true)) {
        $errors[] = 'Choose Random, Always Naughty, or Always Nice.';
    }
    if (!preg_match('/^[0-9]+$/', $settings['duration']) ||
        (int)$settings['duration'] < 1 || (int)$settings['duration'] > 60) {
        $errors[] = 'Display duration must be from 1 to 60 seconds.';
    } else {
        $settings['duration'] = (int)$settings['duration'];
    }
    if ($settings['naughtyCaption'] === '' || $settings['niceCaption'] === '') {
        $errors[] = 'Enter a caption for both verdicts.';
    }
    if (!in_array($settings['frameStyle'], array('classic', 'candy-cane', 'minimal', 'none'), true)) {
        $errors[] = 'Choose a supported frame style.';
    }
    $gpioPins = array('0', '2', '3', '4', '5', '6', '7', '8', '9', '10', '11', '12', '13', '14', '15', '16', '17', '18', '19', '20', '21', '22', '23', '24', '25', '26', '27');
    if (!in_array($settings['gpioPin'], $gpioPins, true)) {
        $errors[] = 'Choose a supported Raspberry Pi BCM GPIO pin.';
    } else {
        $settings['gpioPin'] = (int)$settings['gpioPin'];
    }

    return $settings;
}

function non_get_models(&$error)
{
    $context = stream_context_create(array(
        'http' => array('timeout' => 2, 'ignore_errors' => true)
    ));
    $response = @file_get_contents('http://localhost/api/overlays/models', false, $context);
    if ($response === false) {
        $error = 'FPP did not respond to its local Pixel Overlay API.';
        return array();
    }

    $models = json_decode($response, true);
    if (!is_array($models)) {
        $error = 'FPP returned an unreadable Pixel Overlay model list.';
        return array();
    }

    return array_values(array_filter($models, function ($model) {
        return is_array($model) && isset($model['Name'], $model['Type']) &&
            $model['Type'] === 'FB';
    }));
}

function non_data_directory()
{
    return dirname(dirname(__DIR__)) . '/plugindata/' . NON_PLUGIN_NAME;
}

function non_write_status($directory, $status)
{
    $path = $directory . '/status.json';
    $temporary = $path . '.tmp.' . bin2hex(random_bytes(4));
    $encoded = json_encode($status, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    if ($encoded === false || file_put_contents($temporary, $encoded, LOCK_EX) === false) {
        @unlink($temporary);
        return false;
    }
    if (!chmod($temporary, 0600)) {
        @unlink($temporary);
        return false;
    }
    if (!rename($temporary, $path)) {
        @unlink($temporary);
        return false;
    }
    return true;
}

function non_write_gpio_settings($settings, &$error)
{
    $directory = non_data_directory();
    if (!is_dir($directory) && !@mkdir($directory, 0700, true) && !is_dir($directory)) {
        $error = 'Could not create the private plugin data directory.';
        return false;
    }
    if (!@chmod($directory, 0700)) {
        $error = 'Could not secure the private plugin data directory.';
        return false;
    }
    try {
        $temporary = $directory . '/gpio-settings.json.tmp.' . bin2hex(random_bytes(4));
    } catch (Exception $exception) {
        $error = 'Could not create a secure GPIO settings file.';
        return false;
    }

    $payload = json_encode($settings, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    $previousUmask = umask(0077);
    $written = $payload !== false && file_put_contents($temporary, $payload, LOCK_EX) !== false;
    umask($previousUmask);
    if (!$written || !chmod($temporary, 0600)) {
        @unlink($temporary);
        $error = 'Could not save GPIO trigger settings.';
        return false;
    }
    if (!rename($temporary, $directory . '/gpio-settings.json')) {
        @unlink($temporary);
        $error = 'Could not activate GPIO trigger settings.';
        return false;
    }
    return true;
}

function non_live_view_status(&$error)
{
    $context = stream_context_create(array(
        'http' => array('timeout' => 2, 'ignore_errors' => true)
    ));
    $response = @file_get_contents(NON_LIVE_VIEW_URL . '/status', false, $context);
    $status = $response === false ? null : json_decode($response, true);
    if (!is_array($status) || !array_key_exists('active', $status)) {
        $error = 'The HDMI live-view service cannot be contacted. Check that the plugin service is running, then reload this page.';
        return array('active' => false);
    }
    if (!empty($status['error'])) {
        $error = $status['error'];
    }
    return $status;
}

function non_live_view_control($action, $settings, &$error)
{
    $payload = $action === 'start'
        ? json_encode(array(
            'camera' => $settings['camera'],
            'resolution' => $settings['resolution'],
            'model' => $settings['model']
        ))
        : '{}';
    if ($payload === false) {
        $error = 'Could not prepare the live-view request.';
        return false;
    }
    $context = stream_context_create(array(
        'http' => array(
            'method' => 'POST',
            'header' => "Content-Type: application/json\r\n",
            'content' => $payload,
            'timeout' => 12,
            'ignore_errors' => true
        )
    ));
    $response = @file_get_contents(NON_LIVE_VIEW_URL . '/' . rawurlencode($action), false, $context);
    $result = $response === false ? null : json_decode($response, true);
    if (!is_array($result) || empty($result['ok'])) {
        $error = is_array($result) && isset($result['message'])
            ? $result['message']
            : 'Could not contact the live-view service.';
        return false;
    }
    return true;
}

function non_worker_busy($directory)
{
    $lock = @fopen($directory . '/worker.lock', 'c');
    if ($lock === false) {
        return true;
    }
    $busy = !flock($lock, LOCK_EX | LOCK_NB);
    if (!$busy) {
        flock($lock, LOCK_UN);
    }
    fclose($lock);
    if ($busy) {
        return true;
    }

    $statusPath = $directory . '/status.json';
    if (is_file($statusPath)) {
        $status = json_decode(file_get_contents($statusPath), true);
        if (is_array($status) && isset($status['state'], $status['updatedAt']) &&
            $status['state'] === 'queued') {
            $updatedAt = strtotime($status['updatedAt']);
            return $updatedAt !== false && time() - $updatedAt < 10;
        }
    }
    return false;
}

function non_clear_temporary_files($directory)
{
    $patterns = array(
        $directory . '/job-*.json',
        $directory . '/capture-*.jpg',
        $directory . '/overlay-*.png',
        $directory . '/status.json'
    );
    foreach ($patterns as $pattern) {
        foreach (glob($pattern) ?: array() as $file) {
            if (is_file($file) && !unlink($file)) {
                return false;
            }
        }
    }
    return true;
}

function non_trigger_worker($settings, &$error)
{
    $fppSettings = isset($GLOBALS['settings']) && is_array($GLOBALS['settings'])
        ? $GLOBALS['settings']
        : array();
    $directory = non_data_directory();
    if (!is_dir($directory) && !@mkdir($directory, 0700, true) && !is_dir($directory)) {
        $error = 'Could not create the private plugin data directory.';
        return false;
    }
    if (!@chmod($directory, 0700)) {
        $error = 'Could not secure the private plugin data directory.';
        return false;
    }
    if (non_worker_busy($directory)) {
        $error = 'A Naughty or Nice display is already in progress.';
        return false;
    }
    if (empty($settings['model'])) {
        $error = 'Select a Frame Buffer overlay model before taking a photo.';
        return false;
    }
    if (empty($fppSettings['logDirectory'])) {
        $error = 'FPP did not provide its plugin log directory.';
        return false;
    }

    try {
        $jobPath = $directory . '/job-' . bin2hex(random_bytes(8)) . '.json';
    } catch (Exception $exception) {
        $error = 'Could not create a secure temporary job identifier.';
        return false;
    }

    $payload = json_encode($settings, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    $previousUmask = umask(0077);
    $written = $payload !== false && file_put_contents($jobPath, $payload, LOCK_EX) !== false;
    umask($previousUmask);
    if (!$written || !chmod($jobPath, 0600)) {
        @unlink($jobPath);
        $error = 'Could not save the temporary capture request.';
        return false;
    }
    if (!non_write_status($directory, array(
        'state' => 'queued',
        'message' => 'Capture request queued.',
        'updatedAt' => gmdate('c')
    ))) {
        @unlink($jobPath);
        $error = 'Could not write plugin status.';
        return false;
    }

    $worker = __DIR__ . '/scripts/worker.py';
    $logFile = rtrim($fppSettings['logDirectory'], '/') . '/plugin-' . NON_PLUGIN_NAME . '.log';
    $command = 'nohup /usr/bin/python3 ' . escapeshellarg($worker) . ' ' .
        escapeshellarg($jobPath) . ' ' . escapeshellarg($logFile) . ' ' .
        escapeshellarg($directory) . ' > /dev/null 2>&1 &';
    exec($command, $output, $result);
    if ($result !== 0) {
        @unlink($jobPath);
        non_write_status($directory, array(
            'state' => 'failed',
            'message' => 'Could not start the capture worker.',
            'updatedAt' => gmdate('c')
        ));
        $error = 'Could not start the capture worker.';
        return false;
    }
    return true;
}

$errors = array();
$notice = '';
$pluginSettings = non_read_settings();
$postRedirectUrl = '';
$modelError = '';
$models = non_get_models($modelError);

$noticeMessages = array(
    'saved' => 'Settings saved.',
    'triggered' => 'Photo request queued. Check the Status section below for completion or failure.',
    'live-started' => 'Live view started. It will keep running until you stop it.',
    'live-stopped' => 'Live view stopped.',
    'no-temporary-files' => 'There are no temporary files to clear.',
    'cleared' => 'Temporary camera and overlay files were cleared.'
);
if (isset($_GET['nonNotice']) && is_string($_GET['nonNotice']) &&
    isset($noticeMessages[$_GET['nonNotice']])) {
    $notice = $noticeMessages[$_GET['nonNotice']];
}

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $action = isset($_POST['action']) ? $_POST['action'] : '';
    if ($action === 'clear') {
        $directory = non_data_directory();
        if (!is_dir($directory)) {
            $redirectNotice = 'no-temporary-files';
        } elseif (non_worker_busy($directory)) {
            $errors[] = 'Wait until the current display finishes before clearing temporary files.';
        } elseif (!non_clear_temporary_files($directory)) {
            $errors[] = 'One or more temporary files could not be removed.';
        } else {
            $redirectNotice = 'cleared';
        }
    } elseif ($action === 'live_stop') {
        $liveViewError = '';
        if (non_live_view_control('stop', array(), $liveViewError)) {
            $redirectNotice = 'live-stopped';
        } else {
            $errors[] = $liveViewError;
        }
    } elseif ($action === 'save' || $action === 'trigger' || $action === 'live_start') {
        $submitted = non_validate_settings($_POST, $errors);
        if (!$errors) {
            $encoded = json_encode($submitted, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
            if ($encoded === false || !WriteSettingToFile('Settings', $encoded, NON_PLUGIN_NAME)) {
                $errors[] = 'FPP could not save the plugin settings.';
            } elseif (!non_write_gpio_settings($submitted, $gpioSettingsError)) {
                $errors[] = $gpioSettingsError;
            } else {
                $pluginSettings = $submitted;
                if ($action === 'save') {
                    $redirectNotice = 'saved';
                } else {
                    if ($action === 'trigger') {
                        $triggerError = '';
                        if (non_trigger_worker($pluginSettings, $triggerError)) {
                            $redirectNotice = 'triggered';
                        } else {
                            $errors[] = $triggerError;
                        }
                    } else {
                        $liveViewError = '';
                        if (non_live_view_control('start', $pluginSettings, $liveViewError)) {
                            $redirectNotice = 'live-started';
                        } else {
                            $errors[] = $liveViewError;
                        }
                    }
                }
            }
        }
    } else {
        $errors[] = 'Unknown plugin action.';
    }

    if (!$errors && isset($redirectNotice)) {
        $postRedirectUrl = '/plugin.php?' . http_build_query(array(
            'plugin' => NON_PLUGIN_NAME,
            'page' => 'content.php',
            'nonNotice' => $redirectNotice
        ));
    }
}

$directory = non_data_directory();
$status = array();
$statusPath = $directory . '/status.json';
if (is_file($statusPath)) {
    $decodedStatus = json_decode(file_get_contents($statusPath), true);
    if (is_array($decodedStatus)) {
        $status = $decodedStatus;
    }
}
$workerBusy = is_dir($directory) && non_worker_busy($directory);
$liveViewError = '';
$liveViewStatus = non_live_view_status($liveViewError);

function non_selected($actual, $expected)
{
    return $actual === $expected ? ' selected' : '';
}
?>

<div class="container-fluid">
    <h2>Naughty or Nice</h2>
    <p>Take a photo on demand or show the camera live on the HDMI output using a dedicated FPP Frame Buffer model. The running playlist is not stopped or restarted.</p>

    <?php if ($notice !== ''): ?>
        <div class="alert alert-success" role="status"><?php echo non_h($notice); ?></div>
    <?php endif; ?>
    <?php foreach ($errors as $error): ?>
        <div class="alert alert-danger" role="alert"><?php echo non_h($error); ?></div>
    <?php endforeach; ?>
    <?php if ($modelError !== ''): ?>
        <div class="alert alert-warning" role="status"><?php echo non_h($modelError); ?> Check that fppd is running.</div>
    <?php endif; ?>
    <?php if ($liveViewError !== ''): ?>
        <div class="alert alert-warning" role="status"><?php echo non_h($liveViewError); ?></div>
    <?php endif; ?>
    <?php if (count($models) === 0): ?>
        <div class="alert alert-warning" role="status">
            No Frame Buffer models were found. Create and test one under FPP's Pixel Overlay Models before triggering a capture.
        </div>
    <?php endif; ?>

    <form method="post" class="form-horizontal">
        <fieldset>
            <legend>Camera and HDMI output</legend>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="gpioPin">GPIO photo trigger</label>
                <div class="col-sm-9">
                    <select class="form-control" id="gpioPin" name="gpioPin">
                        <option value="0"<?php echo non_selected((string)$pluginSettings['gpioPin'], '0'); ?>>Disabled</option>
                        <?php foreach (array(2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27) as $gpioPin): ?>
                            <option value="<?php echo $gpioPin; ?>"<?php echo non_selected((string)$pluginSettings['gpioPin'], (string)$gpioPin); ?>>BCM GPIO <?php echo $gpioPin; ?></option>
                        <?php endforeach; ?>
                    </select>
                    <p class="help-block">Optional Raspberry Pi BCM pin. Wire a momentary button between the selected GPIO and ground; the internal pull-up is enabled. Avoid pins already used by other hardware.</p>
                </div>
            </div>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="camera">USB camera</label>
                <div class="col-sm-9">
                    <select class="form-control" id="camera" name="camera">
                        <?php
                        $cameras = glob('/dev/video[0-9]*') ?: array();
                        $cameraOptions = array_unique(array_merge(array($pluginSettings['camera']), $cameras, array('/dev/video0')));
                        foreach ($cameraOptions as $camera):
                        ?>
                            <option value="<?php echo non_h($camera); ?>"<?php echo non_selected($pluginSettings['camera'], $camera); ?>>
                                <?php echo non_h($camera); ?><?php echo file_exists($camera) ? '' : ' (not currently detected)'; ?>
                            </option>
                        <?php endforeach; ?>
                    </select>
                    <p class="help-block">A device such as /dev/video0. Device permissions are not changed by this plugin. Camera and resolution changes apply the next time live view starts.</p>
                </div>
            </div>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="resolution">Capture resolution</label>
                <div class="col-sm-9">
                    <select class="form-control" id="resolution" name="resolution">
                        <?php foreach (array('320x240', '640x480', '1280x720') as $resolution): ?>
                            <option value="<?php echo non_h($resolution); ?>"<?php echo non_selected($pluginSettings['resolution'], $resolution); ?>>
                                <?php echo non_h($resolution); ?>
                            </option>
                        <?php endforeach; ?>
                    </select>
                </div>
            </div>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="model">Frame Buffer model</label>
                <div class="col-sm-9">
                    <select class="form-control" id="model" name="model">
                        <option value="">Select a model</option>
                        <?php foreach ($models as $model): ?>
                            <?php
                            $modelName = isset($model['Name']) ? $model['Name'] : '';
                            $modelActive = isset($model['isActive']) && (int)$model['isActive'] !== 0;
                            ?>
                            <option value="<?php echo non_h($modelName); ?>"<?php echo non_selected($pluginSettings['model'], $modelName); ?>>
                                <?php echo non_h($modelName); ?><?php echo $modelActive ? ' (active — choose a dedicated disabled model)' : ''; ?>
                            </option>
                        <?php endforeach; ?>
                    </select>
                    <p class="help-block">Choose a dedicated, disabled FB model mapped to the HDMI output. Live view temporarily takes over this model; stopping it returns to the normal FPP output.</p>
                </div>
            </div>
        </fieldset>

        <fieldset>
            <legend>Verdict and appearance</legend>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="verdictMode">Verdict</label>
                <div class="col-sm-9">
                    <select class="form-control" id="verdictMode" name="verdictMode">
                        <option value="random"<?php echo non_selected($pluginSettings['verdictMode'], 'random'); ?>>Random Naughty or Nice</option>
                        <option value="naughty"<?php echo non_selected($pluginSettings['verdictMode'], 'naughty'); ?>>Always Naughty</option>
                        <option value="nice"<?php echo non_selected($pluginSettings['verdictMode'], 'nice'); ?>>Always Nice</option>
                    </select>
                </div>
            </div>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="naughtyCaption">Naughty caption</label>
                <div class="col-sm-9">
                    <input class="form-control" id="naughtyCaption" name="naughtyCaption" type="text" maxlength="100" required value="<?php echo non_h($pluginSettings['naughtyCaption']); ?>">
                </div>
            </div>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="niceCaption">Nice caption</label>
                <div class="col-sm-9">
                    <input class="form-control" id="niceCaption" name="niceCaption" type="text" maxlength="100" required value="<?php echo non_h($pluginSettings['niceCaption']); ?>">
                </div>
            </div>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="frameStyle">Frame style</label>
                <div class="col-sm-9">
                    <select class="form-control" id="frameStyle" name="frameStyle">
                        <option value="classic"<?php echo non_selected($pluginSettings['frameStyle'], 'classic'); ?>>Classic gold</option>
                        <option value="candy-cane"<?php echo non_selected($pluginSettings['frameStyle'], 'candy-cane'); ?>>Candy cane</option>
                        <option value="minimal"<?php echo non_selected($pluginSettings['frameStyle'], 'minimal'); ?>>Minimal</option>
                        <option value="none"<?php echo non_selected($pluginSettings['frameStyle'], 'none'); ?>>No frame</option>
                    </select>
                </div>
            </div>
            <div class="form-group">
                <label class="col-sm-3 control-label" for="duration">Display duration</label>
                <div class="col-sm-9">
                    <div class="input-group">
                        <input class="form-control" id="duration" name="duration" type="number" min="1" max="60" required value="<?php echo non_h($pluginSettings['duration']); ?>">
                        <span class="input-group-addon">seconds</span>
                    </div>
                    <p class="help-block">FPP's timed Image effect clears and disables the model after this interval. Maximum 60 seconds.</p>
                </div>
            </div>
        </fieldset>

        <div class="form-group">
            <div class="col-sm-offset-3 col-sm-9">
                <button class="btn btn-default" type="submit" name="action" value="save">Save settings</button>
                <button class="btn btn-primary" type="submit" name="action" value="trigger"<?php echo $workerBusy ? ' disabled' : ''; ?>>Take photo and display</button>
                <button class="btn btn-info" type="submit" name="action" value="<?php echo !empty($liveViewStatus['active']) ? 'live_stop' : 'live_start'; ?>"<?php echo ($workerBusy || ($liveViewError !== '' && empty($liveViewStatus['active']))) ? ' disabled' : ''; ?>>
                    <?php echo !empty($liveViewStatus['active']) ? 'Stop HDMI live view' : 'Start HDMI live view'; ?>
                </button>
            </div>
        </div>
    </form>

    <?php if (!empty($liveViewStatus['active']) && !$workerBusy && $liveViewError === ''): ?>
        <div class="well">
            <p><strong>Live camera view is being sent to the configured FPP HDMI output.</strong> It continues until stopped. A photo request stops live view first.</p>
        </div>
    <?php endif; ?>

    <hr>
    <h3>Status</h3>
    <?php if ($workerBusy): ?>
        <p><strong>A capture or timed display is in progress.</strong> This page updates automatically.</p>
    <?php elseif (!empty($status['state'])): ?>
        <p><strong><?php echo non_h(ucfirst($status['state'])); ?>:</strong>
            <?php echo non_h(isset($status['message']) ? $status['message'] : ''); ?>
            <?php if (!empty($status['verdict'])): ?> — <?php echo non_h($status['verdict']); ?><?php endif; ?>
        </p>
        <?php if (!empty($status['updatedAt'])): ?><p class="help-block">Updated <?php echo non_h($status['updatedAt']); ?> (UTC).</p><?php endif; ?>
    <?php else: ?>
        <p>No capture has been run yet.</p>
    <?php endif; ?>

    <form method="post">
        <button class="btn btn-default" type="submit" name="action" value="clear"<?php echo $workerBusy ? ' disabled' : ''; ?>>Clear temporary files</button>
        <p class="help-block">Photos and composites are removed automatically when the timed display finishes. This also removes any leftovers from an interrupted run.</p>
    </form>

    <div class="alert alert-info" role="note">
        The plugin captures only when you press the on-screen button or an enabled GPIO button. HDMI live view runs until stopped; a photo request stops it first. Live frames are sent to the selected Frame Buffer model and are not saved. Photos and composites are held temporarily on the player and deleted when the timed display finishes. If the camera covers a public area, provide any notices or consent required by local law.
    </div>
</div>

<?php if ($postRedirectUrl !== ''): ?>
    <script>
        window.location.replace(<?php echo json_encode($postRedirectUrl); ?>);
    </script>
<?php elseif ($workerBusy && $_SERVER['REQUEST_METHOD'] === 'GET'): ?>
    <script>
        window.setTimeout(function () {
            window.location.reload();
        }, 2000);
    </script>
<?php endif; ?>
