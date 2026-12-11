#!/usr/bin/env python3
"""Send a live USB camera feed to an FPP HDMI Frame Buffer model."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import logging.handlers
import os
from pathlib import Path
import queue
import re
import signal
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

try:
    import fcntl
except ImportError:
    fcntl = None


PORT = 8765
FPP_API_BASE = "http://localhost/api/overlays/model"
CAMERA_PATTERN = re.compile(r"^/dev/video[0-9]+$")
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9 _.-]{1,64}$")
RESOLUTIONS = {"320x240", "640x480", "1280x720"}
STREAM_STATE_NAME = "live-view-state.json"
AUTO_START_SETTINGS_NAME = "live-view-settings.json"
AUTO_START_RETRY_INTERVAL = 5
AUTO_START_RETRY_WINDOW = 120


class LiveViewError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def validate_stream_settings(settings):
    if not isinstance(settings, dict):
        raise ValueError("Invalid live-view settings.")
    camera = settings.get("camera")
    resolution = settings.get("resolution")
    if not isinstance(camera, str) or not CAMERA_PATTERN.fullmatch(camera):
        raise ValueError("Choose a USB camera device such as /dev/video0.")
    if not isinstance(resolution, str) or resolution not in RESOLUTIONS:
        raise ValueError("Choose a supported camera resolution.")
    model = settings.get("model")
    if not isinstance(model, str) or not MODEL_PATTERN.fullmatch(model) or ".." in model:
        raise ValueError("Choose a valid Frame Buffer model for the HDMI output.")
    width, height = (int(value) for value in resolution.split("x"))
    return camera, width, height, model


def load_auto_start_settings(data_directory):
    settings_path = Path(data_directory) / AUTO_START_SETTINGS_NAME
    try:
        saved = json.loads(settings_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read live-view startup settings: {error}.") from error
    if not isinstance(saved, dict) or not isinstance(saved.get("autoStart"), bool):
        raise ValueError("Live-view startup settings are invalid.")
    if not saved["autoStart"]:
        return None

    stream_settings = {
        "camera": saved.get("camera"),
        "resolution": saved.get("resolution"),
        "model": saved.get("model"),
    }
    validate_stream_settings(stream_settings)
    return stream_settings


def fpp_model_request(model, endpoint, method="GET", body=None, content_type="application/json"):
    suffix = f"/{endpoint}" if endpoint else ""
    url = f"{FPP_API_BASE}/{quote(model, safe='')}{suffix}"
    request = Request(
        url,
        data=body,
        headers={"Accept": "application/json", "Content-Type": content_type},
        method=method,
    )
    try:
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        try:
            detail = error.read().decode("utf-8")
            message = json.loads(detail).get("Message", detail)
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            message = f"HTTP {error.code}"
        raise LiveViewError(f"FPP could not update the HDMI overlay model: {message}.", 502) from error
    except (URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise LiveViewError(f"Could not contact FPP's Pixel Overlay API: {error}.", 502) from error
    if not isinstance(result, dict):
        raise LiveViewError("FPP returned an invalid Pixel Overlay response.", 502)
    if result.get("Status") not in (None, "OK"):
        message = result.get("Message") or "FPP rejected the HDMI overlay update."
        raise LiveViewError(str(message), 502)
    return result


def validate_framebuffer_model(model):
    if not isinstance(model, dict) or model.get("Type") != "FB":
        raise LiveViewError("The selected model is not a Frame Buffer model.", 400)
    try:
        active = int(model.get("isActive", 0))
    except (TypeError, ValueError) as error:
        raise LiveViewError("FPP returned an invalid HDMI model state.", 502) from error
    if active != 0 or model.get("effectRunning") or model.get("isLocked"):
        raise LiveViewError("Choose a dedicated disabled Frame Buffer model for live view.", 409)


def write_frame_to_model(model, frame):
    fpp_model_request(
        model,
        "data?autoEnable=true&stopEffect=true&scale=stretch",
        method="PUT",
        body=frame,
        content_type="image/jpeg",
    )


def disable_model(model):
    fpp_model_request(
        model,
        "state",
        method="PUT",
        body=json.dumps({"State": 0}).encode("utf-8"),
    )


def save_stream_state(data_directory, model):
    path = Path(data_directory) / STREAM_STATE_NAME
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"model": model}), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def remove_stream_state(data_directory):
    (Path(data_directory) / STREAM_STATE_NAME).unlink(missing_ok=True)


def configure_logging(log_path):
    handler = logging.handlers.WatchedFileHandler(log_path, encoding="utf-8")
    logging.basicConfig(
        handlers=[handler],
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def acquire_lock(path):
    if fcntl is None:
        raise LiveViewError("Live view requires the Linux file-lock API.", 500)
    lock_file = Path(path).open("a+", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    except OSError:
        lock_file.close()
        raise
    return lock_file


def release_lock(lock_file):
    if lock_file is not None:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()


def handle_shutdown_signal(_signum, _frame):
    raise KeyboardInterrupt


class LiveView:
    def __init__(self, data_directory):
        self.data_directory = Path(data_directory)
        self._lock = threading.RLock()
        self._capture = None
        self._capture_thread = None
        self._camera_lock = None
        self._stop_event = None
        self._first_frame = None
        self._capture_error = ""
        self._startup_error = ""
        self._auto_start_cancel = threading.Event()
        self._camera = ""
        self._resolution = ""
        self._model = ""

    def status(self):
        with self._lock:
            if self._capture is None:
                try:
                    self._recover_stale_model()
                    self._capture_error = ""
                except LiveViewError as error:
                    self._capture_error = str(error)
            return {
                "active": self._capture is not None,
                "camera": self._camera,
                "resolution": self._resolution,
                "model": self._model,
                "error": self._capture_error or self._startup_error,
            }

    def start_on_boot(self, settings):
        thread = threading.Thread(
            target=self._start_on_boot,
            args=(settings,),
            name="live-view-boot-start",
            daemon=True,
        )
        thread.start()
        return thread

    def _start_on_boot(self, settings):
        deadline = time.monotonic() + AUTO_START_RETRY_WINDOW
        while not self._auto_start_cancel.is_set():
            try:
                self.start(settings, automatic=True)
                self._startup_error = ""
                logging.info("Started HDMI live view automatically after FPP startup.")
                return
            except (LiveViewError, ValueError) as error:
                self._startup_error = str(error)
                if isinstance(error, LiveViewError) and error.status != 409 and time.monotonic() < deadline:
                    logging.warning("Live-view startup is waiting for FPP: %s", error)
                    if self._auto_start_cancel.wait(AUTO_START_RETRY_INTERVAL):
                        return
                    continue
                logging.error("Could not start HDMI live view automatically: %s", error)
                return

    def start(self, settings, capture_worker_lock_held=False, automatic=False):
        if not automatic:
            self._auto_start_cancel.set()
            self._startup_error = ""
        camera, width, height, model = validate_stream_settings(settings)
        resolution = settings["resolution"]
        worker_lock = None
        if not capture_worker_lock_held:
            worker_lock = acquire_lock(self.data_directory / "worker.lock")
            if worker_lock is None:
                raise LiveViewError("A photo capture or display is already in progress.", 409)

        try:
            with self._lock:
                if self._capture is not None:
                    if self._camera == camera and self._resolution == resolution and self._model == model:
                        return self.status()
                    self._stop_locked()
                else:
                    self._recover_stale_model()

                overlay_model = fpp_model_request(model, "", method="GET")
                validate_framebuffer_model(overlay_model)

                camera_lock = acquire_lock(self.data_directory / "camera.lock")
                if camera_lock is None:
                    raise LiveViewError("The camera is currently being used by a capture.", 409)

                capture = None
                try:
                    try:
                        import cv2
                    except ImportError as error:
                        raise LiveViewError(
                            "OpenCV is missing; reinstall the plugin dependencies from the FPP Plugin Manager.",
                            500,
                        ) from error

                    if not Path(camera).exists() or not os.access(camera, os.R_OK | os.W_OK):
                        raise LiveViewError(
                            f"FPP cannot access {camera}; check that the camera is connected and that the FPP user has camera-device access.",
                            400,
                        )
                    capture = cv2.VideoCapture(camera)
                    if not capture.isOpened():
                        raise LiveViewError(f"Could not open camera device {camera}.", 400)
                    capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                    capture.set(cv2.CAP_PROP_FPS, 15)

                    stop_event = threading.Event()
                    first_frame = threading.Event()
                    self._capture = capture
                    self._camera_lock = camera_lock
                    self._stop_event = stop_event
                    self._first_frame = first_frame
                    self._capture_error = ""
                    self._camera = camera
                    self._resolution = resolution
                    self._model = model
                    self._capture_thread = threading.Thread(
                        target=self._capture_frames,
                        args=(cv2, capture, stop_event, first_frame, model),
                        name="live-view-capture",
                        daemon=True,
                    )
                    try:
                        self._capture_thread.start()
                    except Exception:
                        self._capture = None
                        self._capture_thread = None
                        self._camera_lock = None
                        self._stop_event = None
                        self._first_frame = None
                        self._camera = ""
                        self._resolution = ""
                        self._model = ""
                        self._capture_error = ""
                        capture.release()
                        release_lock(camera_lock)
                        capture = None
                        camera_lock = None
                        raise
                    capture = None
                    camera_lock = None
                    release_lock(worker_lock)
                    worker_lock = None

                    if not first_frame.wait(timeout=8):
                        self._stop_locked()
                        raise LiveViewError("The camera did not produce a video frame.", 504)
                    if self._capture_error:
                        message = self._capture_error
                        self._stop_locked()
                        raise LiveViewError(message, 502)
                    if self._capture is None:
                        message = self._capture_error or "The camera did not produce a video frame."
                        self._stop_locked()
                        raise LiveViewError(message, 504)
                    logging.info("Started live view from %s at %s on model %s.", camera, resolution, model)
                    return self.status()
                finally:
                    if capture is not None:
                        capture.release()
                    release_lock(camera_lock)
        finally:
            release_lock(worker_lock)

    def resume_after_capture(self, settings):
        validate_stream_settings(settings)
        thread = threading.Thread(
            target=self._resume_after_capture,
            args=(settings,),
            name="live-view-resume",
            daemon=True,
        )
        thread.start()
        return {"active": False, "restoring": True}

    def _resume_after_capture(self, settings):
        worker_lock = None
        deadline = time.monotonic() + 30
        try:
            while time.monotonic() < deadline:
                worker_lock = acquire_lock(self.data_directory / "worker.lock")
                if worker_lock is not None:
                    break
                time.sleep(0.1)
            if worker_lock is None:
                raise LiveViewError("Timed out waiting for photo display to finish before restoring live view.", 504)
            self.start(settings, capture_worker_lock_held=True)
            logging.info("Restored HDMI live view after the photo display.")
        except Exception as error:
            self._capture_error = str(error)
            logging.exception("Could not restore HDMI live view after photo display.")
        finally:
            release_lock(worker_lock)

    def _capture_frames(self, cv2, capture, stop_event, first_frame, model):
        failed_reads = 0
        state_saved = False
        try:
            while not stop_event.is_set():
                frame_start = time.monotonic()
                success, frame = capture.read()
                if not success:
                    failed_reads += 1
                    if failed_reads >= 20:
                        self._capture_error = "The camera stopped providing video frames."
                        logging.error(self._capture_error)
                        break
                    stop_event.wait(0.1)
                    continue
                failed_reads = 0
                encoded, jpeg = cv2.imencode(
                    ".jpg",
                    frame,
                    [int(cv2.IMWRITE_JPEG_QUALITY), 80],
                )
                if encoded:
                    if not state_saved:
                        save_stream_state(self.data_directory, model)
                        state_saved = True
                    write_frame_to_model(model, jpeg.tobytes())
                    first_frame.set()
                delay = (1 / 15) - (time.monotonic() - frame_start)
                if delay > 0:
                    stop_event.wait(delay)
        except Exception as error:
            self._capture_error = f"Live camera capture failed: {error}"
            logging.exception("Live camera capture failed.")
        finally:
            first_frame.set()

    def stop(self):
        self._auto_start_cancel.set()
        self._startup_error = ""
        with self._lock:
            return self._stop_locked()

    def _stop_locked(self):
        if self._capture is None:
            self._recover_stale_model()
            return self.status()

        capture = self._capture
        thread = self._capture_thread
        stop_event = self._stop_event
        stop_event.set()
        capture.release()
        if thread is not None:
            thread.join(timeout=5)
        if thread is not None and thread.is_alive():
            raise LiveViewError("The camera stream did not stop; restart the live-view service.", 500)

        camera_lock = self._camera_lock
        model = self._model
        if model:
            try:
                disable_model(model)
                remove_stream_state(self.data_directory)
            except (LiveViewError, OSError) as error:
                self._capture_error = str(error)
                raise

        self._capture = None
        self._capture_thread = None
        self._camera_lock = None
        self._stop_event = None
        self._first_frame = None
        self._camera = ""
        self._resolution = ""
        self._model = ""
        self._capture_error = ""
        release_lock(camera_lock)
        logging.info("Stopped live view.")
        return self.status()

    def _recover_stale_model(self):
        state_path = self.data_directory / STREAM_STATE_NAME
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            logging.warning("Discarding invalid interrupted live-view state: %s", error)
            state = None
        except OSError as error:
            raise LiveViewError(f"Could not read the interrupted live-view state: {error}.", 500) from error
        model = state.get("model") if isinstance(state, dict) else None
        if not isinstance(model, str) or not MODEL_PATTERN.fullmatch(model) or ".." in model:
            logging.warning("Interrupted live-view state has no valid model; it cannot be disabled.")
        else:
            disable_model(model)
        try:
            state_path.unlink()
        except OSError as error:
            raise LiveViewError(f"Live-view recovery state could not be removed: {error}.", 500) from error


class LiveViewHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def _send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/status":
            self._send_json(200, self.server.live_view.status())
            return
        self._send_json(404, {"error": "Not found."})

    def do_POST(self):
        if self.path not in ("/start", "/stop", "/resume", "/command/start", "/command/stop"):
            self._send_json(404, {"ok": False, "message": "Not found."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 4096:
                raise ValueError("Invalid request body size.")
            if self.path in ("/start", "/resume", "/command/start"):
                if length == 0:
                    raise ValueError("Live-view settings are missing.")
                settings = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/command/start":
                    validate_stream_settings(settings)
                    self.server.commands.put(("start", settings))
                    result = {"queued": True}
                elif self.path == "/resume":
                    result = self.server.live_view.resume_after_capture(settings)
                else:
                    result = self.server.live_view.start(settings)
            elif self.path == "/command/stop":
                self.server.commands.put(("stop", None))
                result = {"queued": True}
            else:
                result = self.server.live_view.stop()
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            self._send_json(400, {"ok": False, "message": str(error)})
            return
        except LiveViewError as error:
            self._send_json(error.status, {"ok": False, "message": str(error)})
            return
        except Exception:
            logging.exception("Live-view request failed.")
            self._send_json(500, {"ok": False, "message": "The live-view operation failed."})
            return
        self._send_json(200, {"ok": True, **result})

    def log_message(self, format_string, *args):
        logging.info("Live-view HTTP request: " + format_string, *args)


class LiveViewServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, live_view):
        self.live_view = live_view
        super().__init__(address, handler)
        self.commands = queue.Queue()
        threading.Thread(target=self._run_commands, name="live-view-commands", daemon=True).start()

    def _run_commands(self):
        while True:
            command = self.commands.get()
            if command is None:
                return
            action, settings = command
            try:
                if action == "start":
                    self.live_view.start(settings)
                else:
                    self.live_view.stop()
            except Exception:
                logging.exception("Queued live-view %s command failed.", action)

    def server_close(self):
        self.commands.put(None)
        super().server_close()


def create_server(data_directory, port=PORT):
    return LiveViewServer(
        ("127.0.0.1", port),
        LiveViewHandler,
        LiveView(data_directory),
    )


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-directory", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--port", type=int, default=PORT)
    arguments = parser.parse_args(argv)
    os.umask(0o077)
    configure_logging(arguments.log)
    data_directory = Path(arguments.data_directory)
    data_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(data_directory, 0o700)
    server = create_server(data_directory, arguments.port)
    try:
        startup_settings = load_auto_start_settings(data_directory)
    except (OSError, ValueError) as error:
        logging.error("Could not load automatic live-view settings: %s", error)
    else:
        if startup_settings is not None:
            server.live_view.start_on_boot(startup_settings)
    signal.signal(signal.SIGTERM, handle_shutdown_signal)
    logging.info("Live-view control service listening on localhost:%s.", arguments.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.live_view.stop()
        finally:
            server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
