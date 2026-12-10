import importlib.util
from pathlib import Path
import unittest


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

    def test_effect_arguments_use_fpp_timed_image_effect(self):
        args = worker.build_effect_arguments("Photo Matrix", 10, "/media/plugindata/photo.png")
        self.assertEqual(args, [
            "Photo Matrix", "Enabled", "Image", "Stretch", "Center", "0", "10",
            "/media/plugindata/photo.png",
        ])

    def test_verdict_mode_can_be_deterministic(self):
        self.assertEqual(worker.choose_verdict("naughty"), "Naughty")
        self.assertEqual(worker.choose_verdict("nice"), "Nice")


if __name__ == "__main__":
    unittest.main()
