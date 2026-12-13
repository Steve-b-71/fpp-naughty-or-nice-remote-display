import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import URLError


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
RECEIVER_PATH = SCRIPTS / "remote_receiver.py"
SPEC = importlib.util.spec_from_file_location("naughty_or_nice_remote_receiver", RECEIVER_PATH)
receiver_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(receiver_module)
import worker as worker_module


class RemoteReceiverTests(unittest.TestCase):
    def signed_headers(self, secret, body, duration="10", timestamp=None, nonce=None):
        timestamp = str(int(time.time())) if timestamp is None else timestamp
        nonce = "0123456789abcdef0123456789abcdef" if nonce is None else nonce
        signed = (
            timestamp.encode("ascii")
            + b"."
            + nonce.encode("ascii")
            + b"."
            + duration.encode("ascii")
            + b"."
            + body
        )
        return {
            "X-NON-Timestamp": timestamp,
            "X-NON-Nonce": nonce,
            "X-NON-Duration": duration,
            "X-NON-Signature": hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest(),
        }

    def test_signature_covers_image_and_duration(self):
        body = b"composed-photo"
        headers = self.signed_headers("s" * 32, body)
        receiver_module.verify_request(
            "s" * 32,
            headers["X-NON-Timestamp"],
            headers["X-NON-Nonce"],
            headers["X-NON-Signature"],
            headers["X-NON-Duration"],
            body,
        )
        with self.assertRaisesRegex(receiver_module.RemoteDisplayError, "signature did not match"):
            receiver_module.verify_request(
                "s" * 32,
                headers["X-NON-Timestamp"],
                headers["X-NON-Nonce"],
                headers["X-NON-Signature"],
                "60",
                body,
            )

    def test_sender_request_matches_receiver_hmac_contract(self):
        body = b"final-composed-png"
        response = MagicMock()
        response.read.return_value = b'{"ok": true}'
        response.__enter__.return_value = response
        opener = MagicMock()
        opener.open.return_value = response
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "photo.png"
            image_path.write_bytes(body)
            with patch.object(worker_module, "build_opener", return_value=opener):
                worker_module.send_remote_image(
                    {
                        "remoteUrl": "http://192.168.1.20",
                        "sharedSecret": "s" * 32,
                    },
                    image_path,
                    10,
                )

        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://192.168.1.20:8766/display")
        receiver_module.verify_request(
            "s" * 32,
            request.get_header("X-non-timestamp"),
            request.get_header("X-non-nonce"),
            request.get_header("X-non-signature"),
            request.get_header("X-non-duration"),
            body,
        )

    def test_sender_signs_and_delivers_to_each_receiver(self):
        body = b"final-composed-png"
        response = MagicMock()
        response.read.return_value = b'{"ok": true}'
        response.__enter__.return_value = response
        opener = MagicMock()
        opener.open.return_value = response
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "photo.png"
            image_path.write_bytes(body)
            with patch.object(worker_module, "build_opener", return_value=opener):
                worker_module.send_remote_image(
                    {"remoteUrl": "http://192.168.1.20, http://192.168.1.21:9000", "sharedSecret": "s" * 32},
                    image_path,
                    10,
                )

        requests = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual(
            [request.full_url for request in requests],
            ["http://192.168.1.20:8766/display", "http://192.168.1.21:9000/display"],
        )
        self.assertNotEqual(requests[0].get_header("X-non-nonce"), requests[1].get_header("X-non-nonce"))
        for request in requests:
            receiver_module.verify_request(
                "s" * 32,
                request.get_header("X-non-timestamp"),
                request.get_header("X-non-nonce"),
                request.get_header("X-non-signature"),
                request.get_header("X-non-duration"),
                body,
            )

    def test_sender_attempts_other_receivers_after_failure(self):
        response = MagicMock()
        response.read.return_value = b'{"ok": true}'
        response.__enter__.return_value = response
        opener = MagicMock()
        opener.open.side_effect = [URLError("unavailable"), response, URLError("unavailable")]
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "photo.png"
            image_path.write_bytes(b"photo")
            with patch.object(worker_module, "build_opener", return_value=opener):
                with self.assertRaises(worker_module.PluginError) as raised:
                    worker_module.send_remote_image(
                        {"remoteUrl": "http://one, http://two, http://three", "sharedSecret": "s" * 32},
                        image_path,
                        10,
                    )

        self.assertEqual(opener.open.call_count, 3)
        self.assertIn("http://one:8766/display", str(raised.exception))
        self.assertIn("http://three:8766/display", str(raised.exception))
        self.assertNotIn("http://two:8766/display", str(raised.exception))

    def test_expired_request_is_rejected(self):
        headers = self.signed_headers("s" * 32, b"photo", timestamp="1000")
        with self.assertRaisesRegex(receiver_module.RemoteDisplayError, "expired"):
            receiver_module.verify_request(
                "s" * 32,
                headers["X-NON-Timestamp"],
                headers["X-NON-Nonce"],
                headers["X-NON-Signature"],
                headers["X-NON-Duration"],
                b"photo",
                now=1061,
            )

    def test_receiver_displays_a_valid_signed_photo_on_its_configured_model(self):
        secret = "s" * 32
        body = b"valid-png-is-mocked-in-this-unit-test"
        headers = self.signed_headers(secret, body, duration="5")
        with tempfile.TemporaryDirectory() as directory:
            data_directory = Path(directory)
            settings_path = data_directory / "receiver-settings.json"
            settings_path.write_text(
                json.dumps({
                    "role": "receiver",
                    "receiverSecret": secret,
                    "receiverModel": "Projector HDMI",
                    "duration": 10,
                }),
                encoding="utf-8",
            )
            receiver = receiver_module.Receiver(settings_path, data_directory)
            with patch.object(
                receiver_module, "get_model", return_value={"Type": "FB", "width": 64, "height": 32, "isActive": 0}
            ), patch.object(receiver_module, "validate_framebuffer_model"), patch.object(
                receiver_module, "validate_and_store_image"
            ) as store_image, patch.object(
                receiver_module, "start_fpp_image_effect"
            ) as start_effect, patch.object(receiver_module.threading, "Thread") as cleanup_thread:
                result = receiver.display(headers, body)

            self.assertTrue(result["ok"])
            store_image.assert_called_once()
            image_path = store_image.call_args.args[1]
            start_effect.assert_called_once_with("Projector HDMI", 10, image_path)
            self.assertTrue((data_directory / receiver_module.STATE_NAME).is_file())
            cleanup_thread.return_value.start.assert_called_once()
            next_headers = self.signed_headers(
                secret,
                body,
                nonce="fedcba9876543210fedcba9876543210",
            )
            with self.assertRaisesRegex(receiver_module.RemoteDisplayError, "already displaying"):
                receiver.display(next_headers, body)

    def test_receiver_uses_default_duration_for_older_settings(self):
        secret = "s" * 32
        body = b"valid-png-is-mocked-in-this-unit-test"
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "receiver-settings.json"
            settings_path.write_text(
                json.dumps({
                    "role": "receiver",
                    "receiverSecret": secret,
                    "receiverModel": "Projector HDMI",
                }),
                encoding="utf-8",
            )
            self.assertEqual(receiver_module.load_settings(settings_path), (secret, "Projector HDMI", 10, 8766))

    def test_receiver_port_validation_and_listener_address(self):
        settings = {"role": "receiver", "receiverSecret": "s" * 32, "receiverModel": "Projector"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receiver-settings.json"
            for value, expected in ((None, 8766), (1024, 1024), ("65535", 65535)):
                if value is None:
                    settings.pop("receiverPort", None)
                else:
                    settings["receiverPort"] = value
                path.write_text(json.dumps(settings), encoding="utf-8")
                self.assertEqual(receiver_module.listener_address(path, "0.0.0.0", 8766), ("0.0.0.0", expected))
            for value in (0, 65536, True, "", "1.5", [], -1):
                settings["receiverPort"] = value
                path.write_text(json.dumps(settings), encoding="utf-8")
                with self.assertRaisesRegex(receiver_module.RemoteDisplayError, "receiver port"):
                    receiver_module.load_settings(path)
                self.assertEqual(receiver_module.listener_address(path, "0.0.0.0", 8766), ("127.0.0.1", 8766))

    def test_listener_rebinds_when_saved_port_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receiver-settings.json"
            settings = {"role": "receiver", "receiverSecret": "s" * 32, "receiverModel": "Projector"}
            path.write_text(json.dumps(settings), encoding="utf-8")
            servers = [MagicMock(), MagicMock()]

            def change_settings():
                settings["receiverPort"] = 9876
                path.write_text(json.dumps(settings), encoding="utf-8")

            with patch.object(receiver_module, "configure_logging"), patch.object(
                receiver_module.Receiver, "recover"
            ), patch.object(receiver_module, "create_server", side_effect=servers) as create_server, patch.object(
                receiver_module.threading, "Thread"
            ), patch.object(receiver_module.time, "sleep", side_effect=[None, KeyboardInterrupt]            ), patch.object(receiver_module, "settings_signature") as signature:
                signature.side_effect = lambda _path: 1 if signature.call_count == 1 else (change_settings() or 2)
                self.assertEqual(receiver_module.main([
                    "--settings", str(path), "--data-directory", directory,
                    "--log", str(Path(directory) / "receiver.log"), "--port", "8766",
                ]), 0)
            self.assertEqual([call.kwargs["port"] for call in create_server.call_args_list], [8766, 9876])
            servers[0].shutdown.assert_called_once()
            servers[0].server_close.assert_called_once()
            servers[1].server_close.assert_called_once()

    def test_receiver_rejects_replayed_photo_request(self):
        secret = "s" * 32
        body = b"valid-png-is-mocked-in-this-unit-test"
        headers = self.signed_headers(secret, body)
        with tempfile.TemporaryDirectory() as directory:
            data_directory = Path(directory)
            settings_path = data_directory / "receiver-settings.json"
            settings_path.write_text(
                json.dumps({
                    "role": "receiver",
                    "receiverSecret": secret,
                    "receiverModel": "Projector HDMI",
                }),
                encoding="utf-8",
            )
            receiver = receiver_module.Receiver(settings_path, data_directory)
            with patch.object(
                receiver_module, "get_model", return_value={"Type": "FB", "width": 64, "height": 32, "isActive": 0}
            ), patch.object(receiver_module, "validate_framebuffer_model"), patch.object(
                receiver_module, "validate_and_store_image"
            ), patch.object(receiver_module, "start_fpp_image_effect"), patch.object(
                receiver_module.threading, "Thread"
            ):
                receiver.display(headers, body)
                restarted_receiver = receiver_module.Receiver(settings_path, data_directory)
                with self.assertRaisesRegex(receiver_module.RemoteDisplayError, "already been used"):
                    restarted_receiver.display(headers, body)

    def test_missing_receiver_configuration_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "receiver-settings.json"
            settings_path.write_text(json.dumps({"role": "sender"}), encoding="utf-8")
            with self.assertRaisesRegex(receiver_module.RemoteDisplayError, "not configured as a photo receiver"):
                receiver_module.load_settings(settings_path)

    def test_empty_uploaded_image_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "photo.png"
            with self.assertRaisesRegex(receiver_module.RemoteDisplayError, "empty"):
                receiver_module.validate_and_store_image(b"", destination)

    def test_invalid_png_is_rejected(self):
        if importlib.util.find_spec("PIL") is None:
            self.skipTest("Pillow is not installed.")
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "photo.png"
            with self.assertRaisesRegex(receiver_module.RemoteDisplayError, "valid PNG"):
                receiver_module.validate_and_store_image(b"not an image", destination)


if __name__ == "__main__":
    unittest.main()
