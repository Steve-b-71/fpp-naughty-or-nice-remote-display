import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = Path(__file__).resolve().parents[1]


class CommandHandler(BaseHTTPRequestHandler):
    requests = []
    response = {"ok": True}

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.requests.append((self.path, json.loads(body)))
        data = json.dumps(self.response).encode()
        self.send_response(200 if self.response["ok"] else 409)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


class CommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 8765), CommandHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.plugin = base / "media" / "plugins" / "fpp-naughty-or-nice-remote-display"
        self.plugin.mkdir(parents=True)
        shutil.copy(ROOT / "content.php", self.plugin)
        shutil.copytree(ROOT / "commands", self.plugin / "commands")
        (self.plugin / "scripts").mkdir()
        (self.plugin / "scripts" / "worker.py").write_text(
            "import pathlib, sys\n"
            "job = pathlib.Path(sys.argv[1])\n"
            "(pathlib.Path(sys.argv[3]) / 'captured.json').write_text(job.read_text())\n"
            "job.unlink()\n",
            encoding="utf-8",
        )
        self.fpp = base / "fpp" / "www"
        self.fpp.mkdir(parents=True)
        (self.fpp / "config.php").write_text(
            "<?php $settings = array('logDirectory' => getenv('TEST_LOG_DIR'));",
            encoding="utf-8",
        )
        (self.fpp / "common.php").write_text(
            "<?php function ReadSettingFromFile($key, $plugin) { return getenv('TEST_SETTINGS'); }",
            encoding="utf-8",
        )
        self.env = dict(os.environ, FPPDIR=str(self.fpp.parent), TEST_LOG_DIR=str(base))
        self.settings = {"role": "sender", "camera": "/dev/video2", "resolution": "800x600", "model": "Photo FB"}
        CommandHandler.requests = []
        CommandHandler.response = {"ok": True}

    def run_command(self, name):
        return subprocess.run(
            [str(self.plugin / "commands" / name)],
            env=dict(self.env, TEST_SETTINGS=json.dumps(self.settings)),
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_registered_commands_are_executable(self):
        descriptions = json.loads((self.plugin / "commands" / "descriptions.json").read_text())
        self.assertEqual(len(descriptions), 3)
        for description in descriptions:
            self.assertEqual(description["args"], [])
            self.assertTrue(os.access(self.plugin / "commands" / description["script"], os.X_OK))

    def test_photo_queues_saved_settings(self):
        result = self.run_command("take_photo.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("queued", result.stdout)
        captured = self.plugin.parent.parent / "plugindata" / "fpp-naughty-or-nice-remote-display" / "captured.json"
        for _ in range(100):
            if captured.exists() and captured.stat().st_size:
                break
            time.sleep(0.01)
        self.assertEqual(json.loads(captured.read_text())["model"], "Photo FB")
        self.assertEqual(json.loads(captured.read_text())["camera"], "/dev/video2")

    def test_live_view_uses_saved_settings_and_stop_works_for_receiver(self):
        result = self.run_command("start_live_view.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("queued", result.stdout)
        self.assertEqual(CommandHandler.requests, [("/command/start", {
            "camera": "/dev/video2", "resolution": "800x600", "model": "Photo FB",
        })])
        self.settings["role"] = "receiver"
        result = self.run_command("stop_live_view.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("queued", result.stdout)
        self.assertEqual(CommandHandler.requests[-1], ("/command/stop", {}))

    def test_receiver_cannot_capture_or_start_live_view(self):
        self.settings["role"] = "receiver"
        for script in ("take_photo.sh", "start_live_view.sh"):
            result = self.run_command(script)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Camera station role", result.stderr)
        self.assertEqual(CommandHandler.requests, [])

    def test_receiver_port_is_validated_and_saved(self):
        php = """
            define('NON_COMMAND_MODE', true);
            require $argv[1];
            $input = json_decode($argv[2], true);
            $errors = array();
            $settings = non_validate_settings($input, $errors);
            $error = '';
            if (!$errors && !non_write_receiver_settings($settings, $error)) {
                $errors[] = $error;
            }
            echo json_encode(array('errors' => $errors, 'settings' => $settings));
        """
        settings = {
            "role": "receiver", "camera": "/dev/video0", "resolution": "640x480",
            "model": "", "verdictMode": "random", "duration": "10",
            "naughtyCaption": "Naughty", "niceCaption": "Nice", "frameStyle": "classic",
            "gpioPin": "0", "liveViewGpioPin": "0", "sharedSecret": "s" * 32,
            "receiverModel": "Projector", "receiverPort": "9876",
        }
        def validate():
            result = subprocess.run(
                ["php", "-r", php, str(self.plugin / "content.php"), json.dumps(settings)],
                capture_output=True, text=True, check=True,
            )
            return json.loads(result.stdout)

        result = validate()
        self.assertEqual(result["errors"], [])
        path = self.plugin.parent.parent / "plugindata" / "fpp-naughty-or-nice-remote-display" / "receiver-settings.json"
        self.assertEqual(json.loads(path.read_text())["receiverPort"], 9876)
        for port in ("0", "65536", "1.5", ""):
            settings["receiverPort"] = port
            self.assertIn("Receiver port", " ".join(validate()["errors"]))

    def test_live_view_service_errors_are_reported(self):
        CommandHandler.response = {"ok": False, "message": "Camera busy."}
        result = self.run_command("start_live_view.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Camera busy.", result.stderr)


if __name__ == "__main__":
    unittest.main()
