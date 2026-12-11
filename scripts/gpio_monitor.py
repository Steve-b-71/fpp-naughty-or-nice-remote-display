#!/usr/bin/env python3
"""Watch optional Raspberry Pi buttons for capture and live view."""

import argparse
import json
import logging
import logging.handlers
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

from worker import LIVE_VIEW_CONTROL_URL, validate_gpio_pin


live_view_lock = threading.Lock()


def configure_logging(log_path):
    handler = logging.handlers.WatchedFileHandler(log_path, encoding="utf-8")
    logging.basicConfig(
        handlers=[handler],
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def read_settings(path):
    try:
        settings = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read GPIO trigger settings: {error}.")
    if not isinstance(settings, dict):
        raise ValueError("GPIO trigger settings are invalid.")
    try:
        photo_pin = validate_gpio_pin(settings.get("gpioPin", 0))
        live_view_pin = validate_gpio_pin(settings.get("liveViewGpioPin", 0))
        if photo_pin and photo_pin == live_view_pin:
            raise ValueError("Choose different GPIO pins for photo capture and live view.")
    except ValueError as error:
        raise ValueError(f"GPIO trigger settings are invalid: {error}")
    return settings


def toggle_live_view(settings):
    if not live_view_lock.acquire(blocking=False):
        return
    try:
        with urlopen(LIVE_VIEW_CONTROL_URL + "/status", timeout=5) as response:
            status = json.load(response)
        if not isinstance(status, dict) or not isinstance(status.get("active"), bool):
            raise ValueError("The live-view service returned an invalid status.")
        action = "stop" if status["active"] else "start"
        payload = (
            {key: settings.get(key) for key in ("camera", "resolution", "model")}
            if action == "start" else {}
        )
        request = Request(
            LIVE_VIEW_CONTROL_URL + "/" + action,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=12) as response:
            result = json.load(response)
        if not isinstance(result, dict) or not result.get("ok"):
            raise ValueError("The live-view service rejected the request.")
        logging.info("GPIO button requested live-view %s.", action)
    except (OSError, URLError, ValueError, UnicodeDecodeError) as error:
        logging.error("Could not toggle live view: %s", error)
    finally:
        live_view_lock.release()


def queue_capture(settings, worker_path, log_path, data_directory):
    directory = Path(data_directory)
    if not directory.is_dir():
        logging.error("The private plugin data directory is missing.")
        return
    job_path = directory / f"job-{secrets.token_hex(8)}.json"
    try:
        job_path.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
        os.chmod(job_path, 0o600)
        subprocess.Popen(
            [sys.executable, worker_path, str(job_path), log_path, str(directory)],
            close_fds=True,
            start_new_session=True,
        )
    except OSError as error:
        try:
            job_path.unlink(missing_ok=True)
        except OSError:
            logging.exception("Could not remove an incomplete capture request.")
        logging.error("Could not start the GPIO capture worker: %s", error)


def monitor(settings_path, worker_path, log_path, data_directory):
    try:
        from gpiozero import Button
    except ImportError as error:
        raise RuntimeError("GPIO support is unavailable; install the python3-gpiozero package.") from error

    os.umask(0o077)
    buttons = []
    settings_signature = None
    while True:
        try:
            settings = read_settings(settings_path)
            signature = json.dumps(settings, sort_keys=True) if settings is not None else None
            if signature != settings_signature:
                for button in buttons:
                    button.close()
                buttons = []
                pin = validate_gpio_pin(settings.get("gpioPin", 0)) if settings is not None else 0
                if pin:
                    button = Button(pin, pull_up=True, bounce_time=0.1)
                    buttons.append(button)
                    button.when_pressed = lambda current=settings: queue_capture(
                        current, worker_path, log_path, data_directory
                    )
                    logging.info("Watching BCM GPIO %s for photo capture.", pin)
                pin = validate_gpio_pin(settings.get("liveViewGpioPin", 0)) if settings is not None else 0
                if pin:
                    button = Button(pin, pull_up=True, bounce_time=0.1)
                    buttons.append(button)
                    button.when_pressed = lambda current=settings: toggle_live_view(current)
                    logging.info("Watching BCM GPIO %s for live-view toggling.", pin)
                settings_signature = signature
        except (OSError, RuntimeError, ValueError) as error:
            logging.error("%s", error)
            for button in buttons:
                button.close()
            buttons = []
            settings_signature = None
        time.sleep(1)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--settings", required=True)
    parser.add_argument("--worker", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--data-directory", required=True)
    arguments = parser.parse_args(argv)
    configure_logging(arguments.log)
    try:
        monitor(arguments.settings, arguments.worker, arguments.log, arguments.data_directory)
    except (OSError, RuntimeError) as error:
        logging.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
