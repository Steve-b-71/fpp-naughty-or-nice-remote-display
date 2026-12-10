import importlib.util
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch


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

    def test_live_view_starts_inactive(self):
        self.assertFalse(live_view.LiveView(Path("unused")).status()["active"])


if __name__ == "__main__":
    unittest.main()
