import importlib.util
from pathlib import Path
import unittest


LIVE_VIEW_PATH = Path(__file__).resolve().parents[1] / "scripts" / "live_view.py"
SPEC = importlib.util.spec_from_file_location("naughty_or_nice_live_view", LIVE_VIEW_PATH)
live_view = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(live_view)


class LiveViewValidationTests(unittest.TestCase):
    def test_valid_camera_and_resolution_are_parsed(self):
        self.assertEqual(
            live_view.validate_stream_settings(
                {"camera": "/dev/video0", "resolution": "640x480"}
            ),
            ("/dev/video0", 640, 480),
        )

    def test_rejects_unsupported_camera_and_resolution(self):
        with self.assertRaisesRegex(ValueError, "USB camera"):
            live_view.validate_stream_settings(
                {"camera": "/tmp/video0", "resolution": "640x480"}
            )
        with self.assertRaisesRegex(ValueError, "supported camera resolution"):
            live_view.validate_stream_settings(
                {"camera": "/dev/video0", "resolution": []}
            )

    def test_live_view_starts_inactive(self):
        self.assertFalse(live_view.LiveView(Path("unused")).status()["active"])


if __name__ == "__main__":
    unittest.main()
