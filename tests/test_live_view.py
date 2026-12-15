import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen


LIVE_VIEW_PATH = Path(__file__).resolve().parents[1] / "scripts" / "live_view.py"
SPEC = importlib.util.spec_from_file_location("naughty_or_nice_live_view", LIVE_VIEW_PATH)
live_view = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(live_view)


class LiveViewValidationTests(unittest.TestCase):
    def test_valid_camera_and_resolution_are_parsed(self):
        self.assertEqual(
            live_view.validate_stream_settings(
                {"camera": "/dev/video0", "resolution": "640x480", "model": "HDMI Live View"}
            ),
            ("/dev/video0", 640, 480, "HDMI Live View"),
        )

    def test_rejects_unsupported_camera_and_resolution(self):
        with self.assertRaisesRegex(ValueError, "USB camera"):
            live_view.validate_stream_settings(
                {"camera": "/tmp/video0", "resolution": "640x480", "model": "HDMI"}
            )
        with self.assertRaisesRegex(ValueError, "supported camera resolution"):
            live_view.validate_stream_settings(
                {"camera": "/dev/video0", "resolution": [], "model": "HDMI"}
            )
        with self.assertRaisesRegex(ValueError, "Frame Buffer model"):
            live_view.validate_stream_settings(
                {"camera": "/dev/video0", "resolution": "640x480", "model": "../invalid"}
            )

    def test_live_view_requires_a_disabled_framebuffer_model(self):
        live_view.validate_framebuffer_model(
            {"Type": "FB", "isActive": 0, "effectRunning": False, "isLocked": False}
        )
        with self.assertRaisesRegex(live_view.LiveViewError, "dedicated disabled"):
            live_view.validate_framebuffer_model(
                {"Type": "FB", "isActive": 1, "effectRunning": False, "isLocked": False}
            )

    def test_live_frames_are_written_to_the_selected_fpp_model(self):
        response = MagicMock()
        response.read.return_value = b'{"Status":"OK"}'
        response.__enter__.return_value = response
        with patch.object(live_view, "urlopen", return_value=response) as urlopen:
            live_view.write_frame_to_model("HDMI Live View", b"jpeg-frame")

        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://localhost/api/overlays/model/HDMI%20Live%20View/"
            "data?autoEnable=true&stopEffect=true&scale=stretch",
        )
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.data, b"jpeg-frame")
        self.assertEqual(request.get_header("Content-type"), "image/jpeg")

    def test_stopping_disables_the_fpp_model(self):
        response = MagicMock()
        response.read.return_value = b'{"Status":"OK"}'
        response.__enter__.return_value = response
        with patch.object(live_view, "urlopen", return_value=response) as urlopen:
            live_view.disable_model("HDMI Live View")

        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://localhost/api/overlays/model/HDMI%20Live%20View/state",
        )
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.data, b'{"State": 0}')

    def test_live_view_starts_inactive(self):
        self.assertFalse(live_view.LiveView(Path("unused")).status()["active"])

    def test_auto_start_settings_are_read_only_when_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / live_view.AUTO_START_SETTINGS_NAME
            settings = {
                "autoStart": False,
                "camera": "/dev/video0",
                "resolution": "640x480",
                "model": "HDMI Live View",
            }
            settings_path.write_text(json.dumps(settings), encoding="utf-8")
            self.assertIsNone(live_view.load_auto_start_settings(directory))

            settings["autoStart"] = True
            settings_path.write_text(json.dumps(settings), encoding="utf-8")
            self.assertEqual(
                live_view.load_auto_start_settings(directory),
                {
                    "camera": "/dev/video0",
                    "resolution": "640x480",
                    "model": "HDMI Live View",
                },
            )

    def test_boot_auto_start_retries_when_fpp_is_not_ready(self):
        service = live_view.LiveView(Path("unused"))
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "HDMI Live View",
        }
        with patch.object(
            service,
            "start",
            side_effect=[live_view.LiveViewError("FPP is not ready.", 502), {"active": True}],
        ) as start, patch.object(live_view.time, "monotonic", side_effect=[0, 1]), patch.object(
            service._auto_start_cancel, "wait", return_value=False
        ):
            service._start_on_boot(settings)

        self.assertEqual(start.call_count, 2)
        self.assertTrue(start.call_args.kwargs["automatic"])
        self.assertEqual(service._startup_error, "")

    def test_resume_after_capture_schedules_live_view_restart(self):
        service = live_view.LiveView(Path("unused"))
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "HDMI Live View",
        }
        with patch.object(live_view.threading, "Thread") as thread:
            result = service.resume_after_capture(settings)

        self.assertEqual(result, {"active": False, "restoring": True})
        thread.assert_called_once()
        self.assertEqual(thread.call_args.kwargs["target"].__func__, service._resume_after_capture.__func__)
        thread.return_value.start.assert_called_once()

    def test_resume_waits_for_capture_lock_then_restarts_live_view(self):
        service = live_view.LiveView(Path("unused"))
        settings = {
            "camera": "/dev/video0",
            "resolution": "640x480",
            "model": "HDMI Live View",
        }
        worker_lock = object()

        with patch.object(live_view, "acquire_lock", return_value=worker_lock), patch.object(
            service, "start"
        ) as start, patch.object(live_view, "release_lock") as release:
            service._resume_after_capture(settings)

        start.assert_called_once_with(settings, capture_worker_lock_held=True)
        release.assert_called_once_with(worker_lock)

    def test_server_uses_http_handler_and_live_view_instance(self):
        server = live_view.create_server(Path("unused"), port=0)
        try:
            self.assertIs(server.RequestHandlerClass, live_view.LiveViewHandler)
            self.assertIsInstance(server.live_view, live_view.LiveView)
        finally:
            server.server_close()

    def test_command_requests_return_before_work_and_run_in_order(self):
        started = threading.Event()
        release = threading.Event()
        stopped = threading.Event()
        actions = []
        service = MagicMock()

        def start(settings):
            actions.append(("start", settings))
            started.set()
            release.wait(5)

        def stop():
            actions.append(("stop", None))
            stopped.set()

        service.start.side_effect = start
        service.stop.side_effect = stop
        server = live_view.LiveViewServer(("127.0.0.1", 0), live_view.LiveViewHandler, service)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        settings = {"camera": "/dev/video0", "resolution": "640x480", "model": "HDMI"}

        def post(path, payload):
            request = Request(
                f"http://127.0.0.1:{server.server_port}{path}",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=2) as response:
                return json.load(response)

        try:
            self.assertTrue(post("/command/start", settings)["queued"])
            self.assertTrue(started.wait(2))
            self.assertTrue(post("/command/stop", {})["queued"])
            self.assertFalse(stopped.is_set())
            release.set()
            self.assertTrue(stopped.wait(2))
            self.assertEqual(actions, [("start", settings), ("stop", None)])
            with self.assertRaises(HTTPError) as error:
                post("/command/start", {})
            self.assertEqual(error.exception.code, 400)
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            server_thread.join()

    def test_queued_command_failure_does_not_block_following_commands(self):
        stopped = threading.Event()
        service = MagicMock()
        service.start.side_effect = RuntimeError("failed")
        service.stop.side_effect = stopped.set
        server = live_view.LiveViewServer(("127.0.0.1", 0), live_view.LiveViewHandler, service)
        try:
            with self.assertLogs(level="ERROR") as logs:
                server.commands.put(("start", {}))
                server.commands.put(("stop", None))
                self.assertTrue(stopped.wait(2))
            self.assertIn("Queued live-view start command failed", logs.output[0])
        finally:
            server.server_close()

    def test_interrupted_stream_disables_its_model_during_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            live_view.save_stream_state(directory, "HDMI Live View")
            service = live_view.LiveView(Path(directory))
            with patch.object(live_view, "disable_model") as disable:
                status = service.status()

            self.assertFalse(status["active"])
            disable.assert_called_once_with("HDMI Live View")
            self.assertFalse((Path(directory) / live_view.STREAM_STATE_NAME).exists())

    def test_failed_recovery_keeps_model_state_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / live_view.STREAM_STATE_NAME
            live_view.save_stream_state(directory, "HDMI Live View")
            service = live_view.LiveView(Path(directory))
            with patch.object(
                live_view, "disable_model", side_effect=live_view.LiveViewError("FPP unavailable.", 502)
            ):
                status = service.status()

            self.assertEqual(status["error"], "FPP unavailable.")
            self.assertTrue(state_path.exists())

    def test_invalid_recovery_state_is_removed_without_disabling_a_model(self):
        for contents in (b"", b'{"model":', b"\xff", b'{"model": "../invalid"}', b"null"):
            with self.subTest(contents=contents), tempfile.TemporaryDirectory() as directory:
                state_path = Path(directory) / live_view.STREAM_STATE_NAME
                state_path.write_bytes(contents)
                service = live_view.LiveView(Path(directory))
                with patch.object(live_view, "disable_model") as disable:
                    status = service.status()

                self.assertEqual(status["error"], "")
                self.assertFalse(state_path.exists())
                disable.assert_not_called()

    def test_invalid_recovery_state_removal_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / live_view.STREAM_STATE_NAME
            state_path.write_text("", encoding="utf-8")
            service = live_view.LiveView(Path(directory))
            with patch.object(Path, "unlink", side_effect=PermissionError("denied")):
                status = service.status()

            self.assertIn("recovery state could not be removed", status["error"])
            self.assertTrue(state_path.exists())

    def test_invalid_recovery_state_does_not_override_active_model(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / live_view.STREAM_STATE_NAME).write_text("", encoding="utf-8")
            service = live_view.LiveView(Path(directory))
            settings = {"camera": "/dev/video0", "resolution": "640x480", "model": "HDMI"}
            with patch.object(live_view, "acquire_lock", return_value=object()), patch.object(
                live_view, "release_lock"
            ), patch.object(
                live_view, "fpp_model_request", return_value={"Type": "FB", "isActive": 1}
            ), patch.object(live_view, "disable_model") as disable:
                service._start_on_boot(settings)

            self.assertIn("dedicated disabled", service.status()["error"])
            disable.assert_not_called()

    def test_boot_start_continues_after_empty_recovery_state(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / live_view.STREAM_STATE_NAME
            state_path.write_text("", encoding="utf-8")
            service = live_view.LiveView(Path(directory))
            settings = {"camera": "/dev/video0", "resolution": "640x480", "model": "HDMI"}
            cv2 = MagicMock()
            cv2.VideoCapture.return_value.isOpened.return_value = True
            with patch.dict(sys.modules, {"cv2": cv2}), patch.object(
                live_view, "acquire_lock", return_value=object()
            ), patch.object(live_view, "release_lock"), patch.object(
                live_view, "fpp_model_request", return_value={"Type": "FB", "isActive": 0}
            ), patch.object(live_view, "disable_model") as disable, patch.object(
                Path, "exists", return_value=True
            ), patch.object(live_view.os, "access", return_value=True), patch.object(
                service, "_capture_frames", side_effect=lambda cv2, capture, stop, first, model: first.set()
            ):
                service._start_on_boot(settings)

            self.assertTrue(service.status()["active"])
            self.assertEqual(service.status()["error"], "")
            self.assertFalse(state_path.exists())
            disable.assert_not_called()

    def test_frame_persists_recovery_state_before_enabling_model(self):
        service = live_view.LiveView(Path("unused"))
        stop_event = MagicMock()
        stop_event.is_set.side_effect = [False, True]
        stop_event.wait.return_value = None
        capture = MagicMock()
        capture.read.return_value = (True, object())
        cv2 = MagicMock()
        cv2.imencode.return_value = (True, MagicMock(tobytes=lambda: b"jpeg-frame"))
        sequence = []

        with patch.object(live_view, "save_stream_state") as save_state, patch.object(
            live_view, "write_frame_to_model"
        ) as write_frame:
            save_state.side_effect = lambda *args: sequence.append("state")
            write_frame.side_effect = lambda *args: sequence.append("frame")
            service._capture_frames(cv2, capture, stop_event, MagicMock(), "HDMI Live View")

        self.assertEqual(sequence, ["state", "frame"])
        write_frame.assert_called_once_with("HDMI Live View", b"jpeg-frame")


if __name__ == "__main__":
    unittest.main()
