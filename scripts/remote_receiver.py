#!/usr/bin/env python3
"""Receive authenticated composed photos and show them on a dedicated FPP model."""

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import logging.handlers
import os
from pathlib import Path
import re
import secrets
import threading
import time
import warnings

from worker import (
    MAX_DURATION_SECONDS,
    MAX_MODEL_PIXELS,
    PluginError,
    get_model,
    start_fpp_image_effect,
    validate_framebuffer_model,
)


PORT = 8766
MAX_IMAGE_BYTES = 20 * 1024 * 1024
NONCE_PATTERN = re.compile(r"^[a-f0-9]{32}$")
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9 _.-]{1,64}$")
IMAGE_PATTERN = re.compile(r"^remote-[a-f0-9]{16}\.png$")
STATE_NAME = "remote-display-state.json"
TIMESTAMP_WINDOW = 60


class RemoteDisplayError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def load_settings(settings_path, default_port=PORT):
    try:
        settings = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RemoteDisplayError("Receiver configuration is unavailable.", 503) from error
    if not isinstance(settings, dict) or settings.get("role") != "receiver":
        raise RemoteDisplayError("This FPP is not configured as a photo receiver.", 503)
    secret = settings.get("receiverSecret")
    model = settings.get("receiverModel")
    duration = settings.get("duration", 10)
    port = settings.get("receiverPort", default_port)
    if not isinstance(secret, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", secret):
        raise RemoteDisplayError("The receiver shared secret is not configured.", 503)
    if not isinstance(model, str) or not MODEL_PATTERN.fullmatch(model) or ".." in model:
        raise RemoteDisplayError("The receiver Frame Buffer model is not configured.", 503)
    if (
        isinstance(duration, bool)
        or not isinstance(duration, (int, str))
        or (isinstance(duration, str) and not re.fullmatch(r"[0-9]{1,2}", duration))
    ):
        raise RemoteDisplayError("The receiver display duration is not configured.", 503)
    duration = int(duration)
    if not 1 <= duration <= MAX_DURATION_SECONDS:
        raise RemoteDisplayError("The receiver display duration must be from 1 to 60 seconds.", 503)
    if (
        isinstance(port, bool)
        or not isinstance(port, (int, str))
        or (isinstance(port, str) and not re.fullmatch(r"[0-9]{1,5}", port))
        or not 1 <= int(port) <= 65535
    ):
        raise RemoteDisplayError("The receiver port must be from 1 to 65535.", 503)
    return secret, model, duration, int(port)


def verify_request(secret, timestamp, nonce, signature, duration, body, now=None):
    if not isinstance(timestamp, str) or not re.fullmatch(r"[0-9]{1,11}", timestamp):
        raise RemoteDisplayError("The request timestamp is invalid.", 401)
    if not isinstance(nonce, str) or not NONCE_PATTERN.fullmatch(nonce):
        raise RemoteDisplayError("The request nonce is invalid.", 401)
    if not isinstance(signature, str) or not re.fullmatch(r"[a-f0-9]{64}", signature):
        raise RemoteDisplayError("The request signature is invalid.", 401)
    if not isinstance(duration, str) or not re.fullmatch(r"[0-9]{1,2}", duration):
        raise RemoteDisplayError("The photo display duration is invalid.")
    try:
        request_time = int(timestamp)
    except ValueError as error:
        raise RemoteDisplayError("The request timestamp is invalid.", 401) from error
    current_time = int(time.time()) if now is None else now
    if abs(current_time - request_time) > TIMESTAMP_WINDOW:
        raise RemoteDisplayError("The signed photo request has expired.", 401)
    signed_data = (
        timestamp.encode("ascii")
        + b"."
        + nonce.encode("ascii")
        + b"."
        + duration.encode("ascii")
        + b"."
        + body
    )
    expected = hmac.new(secret.encode("utf-8"), signed_data, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise RemoteDisplayError("The request signature did not match.", 401)


def validate_and_store_image(body, destination):
    if not body or len(body) > MAX_IMAGE_BYTES:
        raise RemoteDisplayError("The photo is empty or exceeds the 20 MiB limit.", 413)
    try:
        from PIL import Image
    except ImportError as error:
        raise RemoteDisplayError("Python Pillow is missing on the receiver.", 503) from error

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            from io import BytesIO

            with Image.open(BytesIO(body)) as uploaded:
                if uploaded.format != "PNG":
                    raise RemoteDisplayError("Only composed PNG photos are accepted.", 415)
                width, height = uploaded.size
                if width < 1 or height < 1 or width * height > MAX_MODEL_PIXELS:
                    raise RemoteDisplayError("The photo dimensions exceed the receiver limit.", 413)
                uploaded.verify()
            with Image.open(BytesIO(body)) as uploaded:
                image = uploaded.convert("RGB")
                image.save(destination, format="PNG", optimize=True)
    except RemoteDisplayError:
        raise
    except Exception as error:
        raise RemoteDisplayError("The uploaded photo is not a valid PNG image.", 400) from error
    os.chmod(destination, 0o600)


class Receiver:
    def __init__(self, settings_path, data_directory):
        self.settings_path = Path(settings_path)
        self.data_directory = Path(data_directory)
        self._lock = threading.Lock()
        self._active_until = 0
        self._seen_nonces = {}
        self._nonce_lock = threading.Lock()

    def preflight(self, headers):
        load_settings(self.settings_path)
        timestamp = headers.get("X-NON-Timestamp")
        nonce = headers.get("X-NON-Nonce")
        signature = headers.get("X-NON-Signature")
        duration = headers.get("X-NON-Duration")
        if (
            not isinstance(timestamp, str)
            or not re.fullmatch(r"[0-9]{1,11}", timestamp)
            or not isinstance(nonce, str)
            or not NONCE_PATTERN.fullmatch(nonce)
            or not isinstance(signature, str)
            or not re.fullmatch(r"[a-f0-9]{64}", signature)
            or not isinstance(duration, str)
            or not re.fullmatch(r"[0-9]{1,2}", duration)
            or not 1 <= int(duration) <= MAX_DURATION_SECONDS
        ):
            raise RemoteDisplayError("The photo authentication headers are invalid.", 401)
        if abs(int(time.time()) - int(timestamp)) > TIMESTAMP_WINDOW:
            raise RemoteDisplayError("The signed photo request has expired.", 401)

    def recover(self):
        state_path = self.data_directory / STATE_NAME
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._remove_stale_images()
            return
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise RemoteDisplayError(f"Could not recover the previous receiver display: {error}.", 500) from error
        if not isinstance(state, dict):
            raise RemoteDisplayError("The previous receiver display state is invalid.", 500)
        model = state.get("model")
        filename = state.get("image")
        if not isinstance(model, str) or not MODEL_PATTERN.fullmatch(model) or ".." in model:
            raise RemoteDisplayError("The previous receiver display model is invalid.", 500)
        if not isinstance(filename, str) or not IMAGE_PATTERN.fullmatch(filename):
            raise RemoteDisplayError("The previous receiver image path is invalid.", 500)
        try:
            from live_view import disable_model

            disable_model(model)
        except Exception as error:
            raise RemoteDisplayError(f"Could not disable the interrupted receiver model: {error}.", 503) from error
        (self.data_directory / filename).unlink(missing_ok=True)
        state_path.unlink(missing_ok=True)
        self._remove_stale_images()

    def _remove_stale_images(self):
        for path in self.data_directory.iterdir():
            if IMAGE_PATTERN.fullmatch(path.name) and path.is_file():
                path.unlink(missing_ok=True)

    def _remember_nonce(self, nonce):
        now = int(time.time())
        with self._nonce_lock:
            nonce_path = self.data_directory / "remote-nonces.json"
            try:
                stored = json.loads(nonce_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                stored = {}
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
                raise RemoteDisplayError("The receiver replay-protection data is unavailable.", 503) from error
            if not isinstance(stored, dict):
                raise RemoteDisplayError("The receiver replay-protection data is invalid.", 503)
            self._seen_nonces = {
                seen: expiry
                for seen, expiry in stored.items()
                if isinstance(seen, str) and isinstance(expiry, int) and expiry >= now
            }
            if nonce in self._seen_nonces:
                raise RemoteDisplayError("This signed photo request has already been used.", 409)
            self._seen_nonces[nonce] = now + TIMESTAMP_WINDOW
            temporary = nonce_path.with_name(nonce_path.name + ".tmp." + secrets.token_hex(4))
            try:
                temporary.write_text(json.dumps(self._seen_nonces), encoding="utf-8")
                os.chmod(temporary, 0o600)
                temporary.replace(nonce_path)
            except OSError as error:
                temporary.unlink(missing_ok=True)
                raise RemoteDisplayError("Could not save receiver replay-protection data.", 503) from error

    def display(self, headers, body):
        secret, model_name, duration, _port = load_settings(self.settings_path)
        verify_request(
            secret,
            headers.get("X-NON-Timestamp"),
            headers.get("X-NON-Nonce"),
            headers.get("X-NON-Signature"),
            headers.get("X-NON-Duration"),
            body,
        )
        self._remember_nonce(headers["X-NON-Nonce"])
        try:
            request_duration = int(headers.get("X-NON-Duration", ""))
        except (TypeError, ValueError) as error:
            raise RemoteDisplayError("The photo display duration is invalid.") from error
        if not 1 <= request_duration <= MAX_DURATION_SECONDS:
            raise RemoteDisplayError("The photo display duration must be from 1 to 60 seconds.")

        state_path = self.data_directory / STATE_NAME
        with self._lock:
            if time.monotonic() < self._active_until:
                raise RemoteDisplayError("The receiver is already displaying a photo.", 409)
            if state_path.exists():
                raise RemoteDisplayError("Receiver display recovery is required; restart the receiver service.", 503)
            model = get_model(model_name)
            validate_framebuffer_model(model)
            image_path = self.data_directory / f"remote-{secrets.token_hex(8)}.png"
            temporary_state = state_path.with_name(state_path.name + ".tmp")
            effect_start_attempted = False
            try:
                validate_and_store_image(body, image_path)
                state = {
                    "image": image_path.name,
                    "model": model_name,
                    "startedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                temporary_state.write_text(json.dumps(state), encoding="utf-8")
                os.chmod(temporary_state, 0o600)
                temporary_state.replace(state_path)
                effect_start_attempted = True
                start_fpp_image_effect(model_name, duration, image_path)
            except Exception:
                if effect_start_attempted:
                    self._active_until = time.monotonic() + duration + 1
                    try:
                        threading.Thread(
                            target=self._cleanup_after_display,
                            args=(image_path, state_path, duration),
                            name="remote-photo-cleanup",
                            daemon=True,
                        ).start()
                    except Exception:
                        logging.exception("Could not schedule cleanup for a photo with uncertain display state.")
                else:
                    image_path.unlink(missing_ok=True)
                    state_path.unlink(missing_ok=True)
                    temporary_state.unlink(missing_ok=True)
                raise

            self._active_until = time.monotonic() + duration + 1
            threading.Thread(
                target=self._cleanup_after_display,
                args=(image_path, state_path, duration),
                name="remote-photo-cleanup",
                daemon=True,
            ).start()
        return {"ok": True, "message": "Photo display started."}

    def _cleanup_after_display(self, image_path, state_path, duration):
        time.sleep(duration + 1)
        with self._lock:
            image_path.unlink(missing_ok=True)
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                logging.exception("Could not read the receiver cleanup state.")
                return
            if isinstance(state, dict) and state.get("image") == image_path.name:
                state_path.unlink(missing_ok=True)
            self._active_until = 0


class ReceiverHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def _send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/display":
            self._send_json(404, {"ok": False, "message": "Not found."})
            return
        try:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise RemoteDisplayError("The photo upload length is invalid.") from error
            if length < 1 or length > MAX_IMAGE_BYTES:
                raise RemoteDisplayError("The photo is empty or exceeds the 20 MiB limit.", 413)
            if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "image/png":
                raise RemoteDisplayError("Only composed PNG photos are accepted.", 415)
            self.server.receiver.preflight(self.headers)
            body = self.rfile.read(length)
            if len(body) != length:
                raise RemoteDisplayError("The photo upload was incomplete.", 400)
            result = self.server.receiver.display(self.headers, body)
        except RemoteDisplayError as error:
            self._send_json(error.status, {"ok": False, "message": str(error)})
            return
        except (OSError, PluginError) as error:
            logging.exception("Could not display a received photo.")
            self._send_json(503, {"ok": False, "message": str(error)})
            return
        except Exception:
            logging.exception("Photo receiver request failed.")
            self._send_json(500, {"ok": False, "message": "The photo could not be displayed."})
            return
        self._send_json(200, result)

    def log_message(self, format_string, *args):
        logging.info("Remote photo request: " + format_string, *args)


class ReceiverServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, receiver):
        self.receiver = receiver
        super().__init__(address, handler)


def create_server(settings_path, data_directory, host="127.0.0.1", port=PORT):
    return ReceiverServer(
        (host, port),
        ReceiverHandler,
        Receiver(settings_path, data_directory),
    )


def listener_address(settings_path, host, default_port):
    try:
        _secret, _model, _duration, port = load_settings(settings_path, default_port)
    except RemoteDisplayError:
        return "127.0.0.1", default_port
    return host, port


def settings_signature(settings_path):
    try:
        stat = Path(settings_path).stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def configure_logging(log_path):
    handler = logging.handlers.WatchedFileHandler(log_path, encoding="utf-8")
    logging.basicConfig(
        handlers=[handler],
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--settings", required=True)
    parser.add_argument("--data-directory", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=PORT)
    arguments = parser.parse_args(argv)
    os.umask(0o077)
    configure_logging(arguments.log)
    data_directory = Path(arguments.data_directory)
    data_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(data_directory, 0o700)
    receiver = Receiver(arguments.settings, data_directory)
    try:
        receiver.recover()
    except RemoteDisplayError as error:
        logging.error("%s", error)
        return 1
    host, port = listener_address(arguments.settings, arguments.host, arguments.port)
    server = create_server(arguments.settings, data_directory, host=host, port=port)
    server_thread = threading.Thread(target=server.serve_forever, name="remote-receiver-http", daemon=True)
    server_thread.start()
    signature = settings_signature(arguments.settings)
    logging.info("Photo receiver listening on %s:%s.", host, port)
    try:
        while True:
            time.sleep(1)
            current_signature = settings_signature(arguments.settings)
            if current_signature != signature:
                new_host, new_port = listener_address(arguments.settings, arguments.host, arguments.port)
                if (new_host, new_port) != (host, port):
                    server.shutdown()
                    server_thread.join(timeout=5)
                    server.server_close()
                    host, port = new_host, new_port
                    server = create_server(
                        arguments.settings,
                        data_directory,
                        host=host,
                        port=port,
                    )
                    server_thread = threading.Thread(
                        target=server.serve_forever,
                        name="remote-receiver-http",
                        daemon=True,
                    )
                    server_thread.start()
                    logging.info("Photo receiver listening on %s:%s.", host, port)
                signature = current_signature
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server_thread.join(timeout=5)
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
