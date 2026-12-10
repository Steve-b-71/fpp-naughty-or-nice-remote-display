#!/usr/bin/env python3
"""Watch an optional Raspberry Pi button and submit capture jobs."""

import argparse
import json
import logging
import logging.handlers
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from worker import validate_gpio_pin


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
        validate_gpio_pin(settings.get("gpioPin", 0))
    except ValueError as error:
        raise ValueError(f"GPIO trigger settings are invalid: {error}")
    return settings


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
    button = None
    settings_signature = None
    while True:
        try:
            settings = read_settings(settings_path)
            signature = json.dumps(settings, sort_keys=True) if settings is not None else None
            if signature != settings_signature:
                if button is not None:
                    button.close()
                    button = None
                settings_signature = signature
                pin = validate_gpio_pin(settings.get("gpioPin", 0)) if settings is not None else 0
                if pin:
                    button = Button(pin, pull_up=True, bounce_time=0.1)
                    button.when_pressed = lambda current=settings: queue_capture(
                        current, worker_path, log_path, data_directory
                    )
                    logging.info("Watching BCM GPIO %s for a button press.", pin)
                elif settings is not None:
                    logging.info("GPIO photo trigger is disabled.")
        except (OSError, RuntimeError, ValueError) as error:
            logging.error("%s", error)
            if button is not None:
                button.close()
                button = None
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
