import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("naughty_or_nice_gpio", SCRIPTS / "gpio_monitor.py")
gpio = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gpio)


class GpioMonitorTests(unittest.TestCase):
    def test_settings_validate_both_pins_and_allow_old_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            for settings in ({"gpioPin": 17}, {"gpioPin": 17, "liveViewGpioPin": 18}):
                path.write_text(json.dumps(settings), encoding="utf-8")
                self.assertEqual(gpio.read_settings(path), settings)
            for pin in (1, [], 17):
                path.write_text(json.dumps({"gpioPin": 17, "liveViewGpioPin": pin}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    gpio.read_settings(path)

    def test_button_toggles_using_current_status_and_saved_stream_settings(self):
        settings = {"camera": "/dev/video0", "resolution": "640x480", "model": "HDMI", "sharedSecret": "ignored"}
        for active, action in ((False, "start"), (True, "stop")):
            with self.subTest(active=active), patch.object(
                gpio, "urlopen", side_effect=[
                    io.BytesIO(json.dumps({"active": active}).encode()),
                    io.BytesIO(b'{"ok": true}'),
                ]
            ) as urlopen:
                gpio.toggle_live_view(settings)
                self.assertEqual(urlopen.call_args_list[0].args[0], gpio.LIVE_VIEW_CONTROL_URL + "/status")
                request = urlopen.call_args_list[1].args[0]
                self.assertEqual(request.full_url, gpio.LIVE_VIEW_CONTROL_URL + "/" + action)
                self.assertEqual(request.get_method(), "POST")
                self.assertEqual(
                    json.loads(request.data),
                    {key: settings[key] for key in ("camera", "resolution", "model")} if not active else {},
                )

    def test_invalid_status_does_not_send_control_request(self):
        with patch.object(gpio, "urlopen", return_value=io.BytesIO(b'{"active": "false"}')) as urlopen:
            gpio.toggle_live_view({})
            self.assertEqual(urlopen.call_count, 1)

    def test_monitor_registers_both_buttons_and_callbacks(self):
        settings = {"gpioPin": 17, "liveViewGpioPin": 18}
        photo_button, live_button = MagicMock(), MagicMock()
        button_factory = MagicMock(side_effect=[photo_button, live_button])
        with patch.dict(sys.modules, {"gpiozero": types.SimpleNamespace(Button=button_factory)}), \
             patch.object(gpio, "read_settings", return_value=settings), \
             patch.object(gpio.time, "sleep", side_effect=KeyboardInterrupt), \
             patch.object(gpio, "queue_capture") as capture, \
             patch.object(gpio, "toggle_live_view") as toggle:
            with self.assertRaises(KeyboardInterrupt):
                gpio.monitor("settings", "worker", "log", "data")
            self.assertEqual(button_factory.call_args_list[0].args, (17,))
            self.assertEqual(button_factory.call_args_list[1].args, (18,))
            for call in button_factory.call_args_list:
                self.assertEqual(call.kwargs, {"pull_up": True, "bounce_time": 0.1})
            photo_button.when_pressed()
            live_button.when_pressed()
            capture.assert_called_once_with(settings, "worker", "log", "data")
            toggle.assert_called_once_with(settings)

    def test_monitor_closes_old_buttons_when_settings_change(self):
        photo_button, live_button = MagicMock(), MagicMock()
        button_factory = MagicMock(side_effect=[photo_button, live_button])
        settings = [{"gpioPin": 17}, {"gpioPin": 0, "liveViewGpioPin": 18}]
        with patch.dict(sys.modules, {"gpiozero": types.SimpleNamespace(Button=button_factory)}), \
             patch.object(gpio, "read_settings", side_effect=settings), \
             patch.object(gpio.time, "sleep", side_effect=[None, KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                gpio.monitor("settings", "worker", "log", "data")
        photo_button.close.assert_called_once_with()
        live_button.close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
