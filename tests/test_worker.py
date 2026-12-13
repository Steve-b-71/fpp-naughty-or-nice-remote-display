import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch


WORKER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "worker.py"
SPEC = importlib.util.spec_from_file_location("naughty_or_nice_worker", WORKER_PATH)
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)


class WorkerValidationTests(unittest.TestCase):
    def test_valid_framebuffer_model_returns_dimensions(self):
        model = {"Type": "FB", "width": 64, "height": 32, "isActive": 0}
        self.assertEqual(worker.validate_framebuffer_model(model), (64, 32))

    def test_rejects_non_framebuffer_model(self):
        with self.assertRaisesRegex(worker.PluginError, "not an FPP Frame Buffer"):
            worker.validate_framebuffer_model({"Type": "Model", "width": 64, "height": 32})

    def test_rejects_active_model(self):
        with self.assertRaisesRegex(worker.PluginError, "already active"):
            worker.validate_framebuffer_model({"Type": "FB", "width": 64, "height": 32, "isActive": 1})

    def test_rejects_oversized_model(self):
        with self.assertRaisesRegex(worker.PluginError, "2,000,000 pixels"):
            worker.validate_framebuffer_model({"Type": "FB", "width": 2000, "height": 2000, "isActive": 0})

    def test_settings_validate_and_duration_is_bounded(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "random",
            "duration": 10,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
        }
        self.assertEqual(worker.validate_settings(settings), 10)
        settings["verdictMode"] = "nice60"
        self.assertEqual(worker.validate_settings(settings), 10)
        settings["verdictMode"] = "none"
        self.assertEqual(worker.validate_settings(settings), 10)
        settings["duration"] = 61
        with self.assertRaisesRegex(worker.PluginError, "1 to 60 seconds"):
            worker.validate_settings(settings)

    def test_gpio_pin_defaults_to_disabled_and_accepts_bcm_pin(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "random",
            "duration": 10,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
        }
        self.assertEqual(worker.validate_settings(settings), 10)
        settings["gpioPin"] = 17
        self.assertEqual(worker.validate_settings(settings), 10)

    def test_settings_reject_reserved_or_invalid_gpio_pin(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "random",
            "duration": 10,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
            "gpioPin": 1,
        }
        with self.assertRaisesRegex(worker.PluginError, "supported Raspberry Pi BCM GPIO pin"):
            worker.validate_settings(settings)
        settings["gpioPin"] = []
        with self.assertRaisesRegex(worker.PluginError, "supported Raspberry Pi BCM GPIO pin"):
            worker.validate_settings(settings)

    def test_remote_sender_settings_require_http_address_and_shared_secret(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "random",
            "duration": 10,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
            "remoteEnabled": True,
            "remoteUrl": "http://192.168.1.20",
            "sharedSecret": "a" * 32,
        }
        self.assertEqual(worker.validate_settings(settings), 10)
        settings["remoteUrl"] = "https://192.168.1.20"
        with self.assertRaisesRegex(worker.PluginError, "second FPP address"):
            worker.validate_settings(settings)
        settings["remoteUrl"] = "http://192.168.1.20:invalid"
        with self.assertRaisesRegex(worker.PluginError, "valid port"):
            worker.validate_settings(settings)
        settings["remoteUrl"] = "http://192.168.1.20:"
        with self.assertRaisesRegex(worker.PluginError, "second FPP address"):
            worker.validate_settings(settings)
        settings["remoteUrl"] = "http://192.168.1.20:0"
        with self.assertRaisesRegex(worker.PluginError, "valid port"):
            worker.validate_settings(settings)

    def test_remote_display_urls_validate_every_address(self):
        self.assertEqual(
            worker.remote_display_urls(" http://192.168.1.20 , http://[::1]:9000/ "),
            ["http://192.168.1.20:8766/display", "http://[::1]:9000/display"],
        )
        for value in ("", "http://192.168.1.20,", ",http://192.168.1.20",
                      "http://192.168.1.20, https://192.168.1.21"):
            with self.subTest(value=value), self.assertRaises(worker.PluginError):
                worker.remote_display_urls(value)

    def test_effect_arguments_use_fpp_timed_image_effect(self):
        args = worker.build_effect_arguments("Photo Matrix", 10, "/media/plugindata/photo.png")
        self.assertEqual(args, [
            "Photo Matrix", "Enabled", "Image", "Stretch", "Center", "0", "10",
            "/media/plugindata/photo.png",
        ])

    def test_local_fpp_model_request_uses_json_api(self):
        response = type("Response", (), {
            "__enter__": lambda self: self,
            "__exit__": lambda self, *_args: None,
            "read": lambda self: b'{"Type":"FB"}',
        })()
        with patch.object(worker, "urlopen", return_value=response) as urlopen:
            result = worker.get_model("Photo Matrix")

        self.assertEqual(result, {"Type": "FB"})
        self.assertEqual(urlopen.call_args.args[0].full_url, "http://localhost/api/overlays/model/Photo%20Matrix")

    def test_verdict_mode_can_be_deterministic(self):
        self.assertEqual(worker.choose_verdict("naughty"), "Naughty")
        self.assertEqual(worker.choose_verdict("nice"), "Nice")
        self.assertIsNone(worker.choose_verdict("none"))

    def test_weighted_verdict_mode_uses_a_sixty_percent_nice_threshold(self):
        with patch.object(worker.random, "random", side_effect=(0.5999, 0.6)):
            self.assertEqual(worker.choose_verdict("nice60"), "Nice")
            self.assertEqual(worker.choose_verdict("nice60"), "Naughty")

    def test_no_verdict_renders_without_text_and_preserves_frame(self):
        try:
            from PIL import Image, ImageChops
        except ImportError:
            self.skipTest("Pillow is not installed.")

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.png"
            output = Path(directory) / "output.png"
            Image.new("RGB", (160, 90), (25, 30, 35)).save(source)
            for frame in ("none", "classic"):
                with self.subTest(frame=frame):
                    worker.compose_image(source, output, 160, 90, None, "A caption", frame)
                    with Image.open(source) as original, Image.open(output) as result:
                        difference = ImageChops.difference(original, result)
                        if frame == "none":
                            self.assertIsNone(difference.getbbox())
                        else:
                            self.assertIsNotNone(difference.getbbox())
                            self.assertIsNone(difference.crop((10, 10, 150, 80)).getbbox())

    def test_no_verdict_job_captures_and_displays_photo(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "none",
            "duration": 1,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
            "remoteEnabled": True,
            "remoteUrl": "http://192.168.1.20",
            "sharedSecret": "a" * 32,
        }
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory) / "job-0123456789abcdef.json"
            job.write_text(json.dumps(settings), encoding="utf-8")
            with patch.object(worker, "configure_logging"), patch.object(
                worker, "write_status"
            ) as status, patch.object(worker, "stop_live_view", return_value=False), patch.object(
                worker, "get_model", return_value={"Type": "FB", "width": 64, "height": 32, "isActive": 0}
            ), patch.object(worker, "capture_camera") as capture, patch.object(
                worker, "compose_image"
            ) as compose, patch.object(worker, "start_fpp_image_effect") as display, patch.object(
                worker, "send_remote_image"
            ) as send, patch.object(worker.time, "sleep"):
                result = worker.run_job(str(job), str(Path(directory) / "plugin.log"), directory)

        self.assertEqual(result, 0)
        capture.assert_called_once()
        self.assertEqual(compose.call_args.args[4:], (None, None, "classic"))
        display.assert_called_once()
        send.assert_called_once()
        self.assertEqual(display.call_args.args[2], send.call_args.args[1])
        self.assertIsNone(status.call_args.args[3])

    def test_christmas_frame_styles_are_valid_and_add_decoration(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "nice",
            "duration": 10,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "holly",
        }
        self.assertEqual(worker.validate_settings(settings), 10)

        try:
            from PIL import Image, ImageChops
        except ImportError:
            self.skipTest("Pillow is not installed.")

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.png"
            baseline_path = Path(directory) / "baseline.png"
            Image.new("RGB", (160, 90), (25, 30, 35)).save(source)
            worker.compose_image(source, baseline_path, 160, 90, "Nice", "Santa says so!", "none")
            with Image.open(baseline_path) as baseline:
                for style in ("holly", "snowflakes"):
                    settings["frameStyle"] = style
                    self.assertEqual(worker.validate_settings(settings), 10)
                    themed_path = Path(directory) / f"{style}.png"
                    worker.compose_image(source, themed_path, 160, 90, "Nice", "Santa says so!", style)
                    with Image.open(themed_path) as themed:
                        difference = ImageChops.difference(baseline, themed)
                        self.assertIsNotNone(difference.getbbox(), f"{style} did not add visible decoration")

    def test_photo_stops_live_view_before_camera_capture(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "nice",
            "duration": 1,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
        }
        events = []
        fake_fcntl = SimpleNamespace(
            LOCK_EX=1,
            LOCK_NB=2,
            LOCK_UN=4,
            flock=lambda *_args: None,
        )

        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory) / "job-0123456789abcdef.json"
            job.write_text(json.dumps(settings), encoding="utf-8")
            with patch.object(worker, "fcntl", fake_fcntl), patch.object(
                worker, "configure_logging"
            ), patch.object(worker, "write_status"), patch.object(
                worker, "stop_live_view", side_effect=lambda: events.append("stop")
            ), patch.object(
                worker, "get_model", return_value={"Type": "FB", "width": 64, "height": 32, "isActive": 0}
            ), patch.object(
                worker, "capture_camera", side_effect=lambda *_args: events.append("capture")
            ), patch.object(worker, "compose_image"), patch.object(
                worker, "start_fpp_image_effect"
            ), patch.object(worker.time, "sleep"):
                result = worker.run_job(
                    str(job),
                    str(Path(directory) / "plugin.log"),
                    directory,
                )

        self.assertEqual(result, 0)
        self.assertEqual(events, ["stop", "capture"])

    def test_stopping_live_view_reports_whether_it_was_active(self):
        responses = []
        for body in (b'{"active":true}', b'{"ok":true}'):
            response = MagicMock()
            response.read.return_value = body
            response.__enter__.return_value = response
            responses.append(response)

        with patch.object(worker, "urlopen", side_effect=responses) as urlopen:
            was_active = worker.stop_live_view()

        self.assertTrue(was_active)
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(urlopen.call_args_list[0].args[0].full_url, "http://127.0.0.1:8765/status")
        self.assertEqual(urlopen.call_args_list[1].args[0].full_url, "http://127.0.0.1:8765/stop")

    def test_photo_restores_live_view_only_when_it_was_previously_active(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "nice",
            "duration": 1,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
        }
        fake_fcntl = SimpleNamespace(
            LOCK_EX=1,
            LOCK_NB=2,
            LOCK_UN=4,
            flock=lambda *_args: None,
        )

        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory) / "job-0123456789abcdef.json"
            job.write_text(json.dumps(settings), encoding="utf-8")
            events = []
            with patch.object(worker, "fcntl", fake_fcntl), patch.object(
                worker, "configure_logging"
            ), patch.object(worker, "write_status"), patch.object(
                worker, "stop_live_view", return_value=True
            ), patch.object(
                worker, "get_model", return_value={"Type": "FB", "width": 64, "height": 32, "isActive": 0}
            ), patch.object(
                worker, "capture_camera", side_effect=lambda *_args: events.append("capture")
            ), patch.object(worker, "compose_image"), patch.object(
                worker, "start_fpp_image_effect", side_effect=lambda *_args: events.append("display")
            ), patch.object(worker, "restore_live_view", side_effect=lambda *_args: events.append("restore")), patch.object(
                worker.time, "sleep"
            ):
                result = worker.run_job(
                    str(job),
                    str(Path(directory) / "plugin.log"),
                    directory,
                )

        self.assertEqual(result, 0)
        self.assertEqual(events, ["capture", "display", "restore"])

    def test_remote_delivery_failure_does_not_skip_local_display(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "nice",
            "duration": 1,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
            "remoteEnabled": True,
            "remoteUrl": "http://192.168.1.20:8766",
            "sharedSecret": "a" * 32,
        }
        fake_fcntl = SimpleNamespace(
            LOCK_EX=1,
            LOCK_NB=2,
            LOCK_UN=4,
            flock=lambda *_args: None,
        )

        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory) / "job-0123456789abcdef.json"
            job.write_text(json.dumps(settings), encoding="utf-8")
            status_calls = []
            with patch.object(worker, "fcntl", fake_fcntl), patch.object(
                worker, "configure_logging"
            ), patch.object(
                worker, "write_status", side_effect=lambda _directory, state, message, *_args: status_calls.append((state, message))
            ), patch.object(worker, "stop_live_view"), patch.object(
                worker, "get_model", return_value={"Type": "FB", "width": 64, "height": 32, "isActive": 0}
            ), patch.object(worker, "capture_camera"), patch.object(worker, "compose_image"), patch.object(
                worker, "start_fpp_image_effect"
            ) as start_local, patch.object(
                worker, "send_remote_image", side_effect=worker.PluginError("receiver unavailable")
            ), patch.object(worker.time, "sleep"):
                result = worker.run_job(
                    str(job),
                    str(Path(directory) / "plugin.log"),
                    directory,
                )

        self.assertEqual(result, 1)
        start_local.assert_called_once()
        self.assertTrue(any(state == "partial" and "displayed locally" in message for state, message in status_calls))

    def test_unexpected_error_updates_status_instead_of_leaving_starting(self):
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "Photo Matrix",
            "verdictMode": "nice",
            "duration": 1,
            "naughtyCaption": "The elves are watching!",
            "niceCaption": "Santa says keep it up!",
            "frameStyle": "classic",
        }
        fake_fcntl = SimpleNamespace(
            LOCK_EX=1,
            LOCK_NB=2,
            LOCK_UN=4,
            flock=lambda *_args: None,
        )

        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory) / "job-0123456789abcdef.json"
            job.write_text(json.dumps(settings), encoding="utf-8")
            status_calls = []
            with patch.object(worker, "fcntl", fake_fcntl), patch.object(
                worker, "configure_logging"
            ), patch.object(
                worker, "write_status", side_effect=lambda _directory, state, message, *_args: status_calls.append((state, message))
            ), patch.object(worker, "stop_live_view"), patch.object(
                worker, "get_model", side_effect=RuntimeError("unexpected model API response")
            ):
                result = worker.run_job(
                    str(job),
                    str(Path(directory) / "plugin.log"),
                    directory,
                )

        self.assertEqual(result, 1)
        self.assertTrue(any(
            state == "failed" and "Unexpected RuntimeError" in message
            for state, message in status_calls
        ))


if __name__ == "__main__":
    unittest.main()
