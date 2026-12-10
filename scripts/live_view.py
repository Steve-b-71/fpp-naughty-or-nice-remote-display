#!/usr/bin/env python3
"""Serve a local MJPEG preview for the plugin's USB camera."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import logging.handlers
import os
from pathlib import Path
import re
import threading
import time

try:
    import fcntl
except ImportError:
    fcntl = None


PORT = 8765
CAMERA_PATTERN = re.compile(r"^/dev/video[0-9]+$")
RESOLUTIONS = {"320x240", "640x480", "1280x720"}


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
    width, height = (int(value) for value in resolution.split("x"))
    return camera, width, height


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


class LiveView:
    def __init__(self, data_directory):
        self.data_directory = Path(data_directory)
        self._lock = threading.RLock()
        self._frame_lock = threading.Lock()
        self._capture = None
        self._capture_thread = None
        self._camera_lock = None
        self._stop_event = None
        self._first_frame = None
        self._latest_frame = None
        self._capture_error = ""
        self._camera = ""
        self._resolution = ""

    def status(self):
        with self._lock:
            return {
                "active": self._capture is not None,
                "camera": self._camera,
                "resolution": self._resolution,
                "error": self._capture_error,
            }

    def latest_frame(self):
        with self._frame_lock:
            return self._latest_frame

    def start(self, settings):
        camera, width, height = validate_stream_settings(settings)
        resolution = settings["resolution"]
        worker_lock = acquire_lock(self.data_directory / "worker.lock")
        if worker_lock is None:
            raise LiveViewError("A photo capture or display is already in progress.", 409)

        try:
            with self._lock:
                if self._capture is not None:
                    if self._camera == camera and self._resolution == resolution:
                        return self.status()
                    self._stop_locked()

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
                    with self._frame_lock:
                        self._latest_frame = None
                    self._capture_thread = threading.Thread(
                        target=self._capture_frames,
                        args=(cv2, capture, stop_event, first_frame),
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
                    with self._frame_lock:
                        has_frame = self._latest_frame is not None
                    if not has_frame:
                        message = self._capture_error or "The camera did not produce a video frame."
                        self._stop_locked()
                        raise LiveViewError(message, 504)
                    logging.info("Started live view from %s at %s.", camera, resolution)
                    return self.status()
                finally:
                    if capture is not None:
                        capture.release()
                    release_lock(camera_lock)
        finally:
            release_lock(worker_lock)

    def _capture_frames(self, cv2, capture, stop_event, first_frame):
        failed_reads = 0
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
                    with self._frame_lock:
                        self._latest_frame = jpeg.tobytes()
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
        with self._lock:
            return self._stop_locked()

    def _stop_locked(self):
        if self._capture is None:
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
        self._capture = None
        self._capture_thread = None
        self._camera_lock = None
        self._stop_event = None
        self._first_frame = None
        self._camera = ""
        self._resolution = ""
        with self._frame_lock:
            self._latest_frame = None
        release_lock(camera_lock)
        logging.info("Stopped live view.")
        return self.status()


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
        if self.path == "/stream":
            status = self.server.live_view.status()
            if not status["active"] or status["error"]:
                message = status["error"] or "Live view is not running."
                self._send_json(503, {"error": message})
                return

            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    status = self.server.live_view.status()
                    if not status["active"] or status["error"]:
                        break
                    frame = self.server.live_view.latest_frame()
                    if frame is None:
                        time.sleep(0.05)
                        continue
                    self.wfile.write(
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(frame)).encode("ascii") +
                        b"\r\n\r\n" + frame + b"\r\n"
                    )
                    self.wfile.flush()
                    time.sleep(1 / 15)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return
        self._send_json(404, {"error": "Not found."})

    def do_POST(self):
        if self.path not in ("/start", "/stop"):
            self._send_json(404, {"ok": False, "message": "Not found."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 4096:
                raise ValueError("Invalid request body size.")
            if self.path == "/start":
                if length == 0:
                    raise ValueError("Live-view settings are missing.")
                settings = json.loads(self.rfile.read(length).decode("utf-8"))
                result = self.server.live_view.start(settings)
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
    server = LiveViewServer(("127.0.0.1", arguments.port), LiveView(data_directory), LiveViewHandler)
    logging.info("Live-view control service listening on localhost:%s.", arguments.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.live_view.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
