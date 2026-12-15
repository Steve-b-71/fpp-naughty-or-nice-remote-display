#!/usr/bin/env python3
"""Capture and display a one-shot Naughty or Nice image on an FPP overlay."""

import argparse
import hashlib
import hmac
import json
import logging
import logging.handlers
import math
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

try:
    import fcntl
except ImportError:
    fcntl = None


PLUGIN_NAME = "fpp-naughty-or-nice-remote-display"
API_BASE = "http://localhost/api"
LIVE_VIEW_CONTROL_URL = "http://127.0.0.1:8765"
MAX_DURATION_SECONDS = 60
MAX_MODEL_PIXELS = 2_000_000
MAX_REMOTE_IMAGE_BYTES = 20 * 1024 * 1024
CAMERA_PATTERN = re.compile(r"^/dev/video[0-9]+$")
RESOLUTIONS = {"320x240", "640x480", "1280x720"}
VERDICT_MODES = {"random", "nice60", "naughty", "nice", "none"}
FRAME_STYLES = {"classic", "candy-cane", "holly", "snowflakes", "minimal", "none"}
GPIO_PINS = {0, *range(2, 28)}


class PluginError(Exception):
    """A user-actionable plugin operation failure."""


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def remote_display_url(value):
    if not isinstance(value, str):
        raise PluginError("Enter the second FPP's HTTP address.")
    try:
        parsed_url = urlsplit(value)
        hostname = parsed_url.hostname
        port = parsed_url.port
    except ValueError as error:
        raise PluginError("Enter a valid port in the second FPP address.") from error
    if (
        parsed_url.scheme != "http"
        or not hostname
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.netloc.endswith(":")
        or parsed_url.path not in ("", "/")
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise PluginError("Enter a second FPP address such as http://192.168.1.20:8766.")
    if port is not None and not 1 <= port <= 65535:
        raise PluginError("Enter a valid port in the second FPP address.")
    formatted_host = f"[{hostname}]" if ":" in hostname else hostname
    return f"http://{formatted_host}:{port or 8766}/display"


def remote_display_urls(value):
    if not isinstance(value, str):
        raise PluginError("Enter the second FPP's HTTP address.")
    return [remote_display_url(address.strip()) for address in value.split(",")]


def validate_gpio_pin(pin):
    if isinstance(pin, bool):
        raise ValueError("Choose a supported Raspberry Pi BCM GPIO pin.")
    if isinstance(pin, str) and pin.isdigit():
        pin = int(pin)
    if not isinstance(pin, int):
        raise ValueError("Choose a supported Raspberry Pi BCM GPIO pin.")
    if pin not in GPIO_PINS:
        raise ValueError("Choose a supported Raspberry Pi BCM GPIO pin.")
    return pin


def current_time():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def configure_logging(log_path):
    handler = logging.handlers.WatchedFileHandler(log_path, encoding="utf-8")
    logging.basicConfig(
        handlers=[handler],
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def validate_settings(settings):
    if not isinstance(settings, dict):
        raise PluginError("The saved capture settings could not be read.")
    if not isinstance(settings.get("camera"), str) or not CAMERA_PATTERN.fullmatch(settings["camera"]):
        raise PluginError("Choose a USB camera device such as /dev/video0.")
    if settings.get("resolution") not in RESOLUTIONS:
        raise PluginError("Choose a supported camera resolution.")
    model = settings.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9 _.-]{1,64}", model) or ".." in model:
        raise PluginError("Select a valid Frame Buffer overlay model.")
    if settings.get("verdictMode") not in VERDICT_MODES:
        raise PluginError("Choose Random, 60% Nice / 40% Naughty, Always Naughty, Always Nice, or No Verdict.")
    try:
        duration = int(settings.get("duration"))
    except (TypeError, ValueError):
        raise PluginError("Display duration must be a whole number from 1 to 60 seconds.")
    if not 1 <= duration <= MAX_DURATION_SECONDS:
        raise PluginError("Display duration must be from 1 to 60 seconds.")
    for key in ("naughtyCaption", "niceCaption"):
        caption = settings.get(key)
        if not isinstance(caption, str) or not caption.strip() or len(caption) > 100:
            raise PluginError("Enter captions of 1 to 100 characters for both verdicts.")
    if settings.get("frameStyle") not in FRAME_STYLES:
        raise PluginError("Choose a supported frame style.")
    try:
        validate_gpio_pin(settings.get("gpioPin", 0))
    except ValueError as error:
        raise PluginError(str(error))
    role = settings.get("role", "sender")
    if role not in ("sender", "receiver"):
        raise PluginError("Choose Camera (Sender) or Display (Receiver) for the plugin role.")
    if role == "receiver":
        raise PluginError("Photo capture is disabled in the Projector display role.")
    if settings.get("remoteEnabled", False):
        secret = settings.get("sharedSecret")
        remote_display_urls(settings.get("remoteUrl"))
        if not isinstance(secret, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", secret):
            raise PluginError("Use a 32–128 character shared secret containing only letters, numbers, hyphens, or underscores.")
    return duration


def choose_verdict(mode):
    if mode == "random":
        return random.choice(("Naughty", "Nice"))
    if mode == "nice60":
        return "Nice" if random.random() < 0.6 else "Naughty"
    if mode == "naughty":
        return "Naughty"
    if mode == "nice":
        return "Nice"
    if mode == "none":
        return None
    raise PluginError("Choose Random, 60% Nice / 40% Naughty, Always Naughty, Always Nice, or No Verdict.")


def validate_framebuffer_model(model):
    if not isinstance(model, dict) or model.get("Type") != "FB":
        raise PluginError("The selected model is not an FPP Frame Buffer (FB) model.")
    try:
        width = int(model.get("width", 0))
        height = int(model.get("height", 0))
    except (TypeError, ValueError):
        raise PluginError("FPP returned invalid Frame Buffer model dimensions.")
    if width < 1 or height < 1 or width * height > MAX_MODEL_PIXELS:
        raise PluginError("The Frame Buffer model must be between 1 and 2,000,000 pixels.")
    try:
        active = int(model.get("isActive", 0))
    except (TypeError, ValueError):
        raise PluginError("FPP returned an invalid Frame Buffer model state.")
    if active != 0:
        raise PluginError("The selected Frame Buffer model is already active. Use a dedicated disabled model.")
    if model.get("effectRunning") or model.get("isLocked"):
        raise PluginError("The selected Frame Buffer model already has an effect running.")
    return width, height


def get_model(model_name):
    url = f"{API_BASE}/overlays/model/{quote(model_name, safe='')}"
    request = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=4) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        if error.code == 404:
            raise PluginError("FPP could not find the selected overlay model.")
        raise PluginError(f"FPP Pixel Overlay API returned HTTP {error.code}.")
    except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise PluginError(f"Could not read the selected FPP overlay model: {error}.")
    return result


def stop_live_view():
    was_active = False
    status_request = Request(
        f"{LIVE_VIEW_CONTROL_URL}/status",
        headers={"Accept": "application/json"},
    )
    try:
        with urlopen(status_request, timeout=5) as response:
            status = json.loads(response.read().decode("utf-8"))
    except URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            return False
        raise PluginError(f"Could not check the live camera view: {error}.")
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise PluginError(f"The live-view service returned an invalid status: {error}.")
    if not isinstance(status, dict) or not isinstance(status.get("active"), bool):
        raise PluginError("The live-view service returned an invalid status.")
    was_active = status["active"]

    request = Request(
        f"{LIVE_VIEW_CONTROL_URL}/stop",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise PluginError(f"Could not stop the live camera view (HTTP {error.code}).")
    except URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            return False
        raise PluginError(f"Could not contact the live-view service: {error}.")
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise PluginError(f"The live-view service returned an invalid response: {error}.")
    if not isinstance(result, dict) or not result.get("ok"):
        message = result.get("message", "The live-view service rejected the stop request.") if isinstance(result, dict) else "The live-view service returned an invalid response."
        raise PluginError(message)
    return was_active


def restore_live_view(settings):
    payload = json.dumps({
        "camera": settings["camera"],
        "resolution": settings["resolution"],
        "model": settings["model"],
    }).encode("utf-8")
    request = Request(
        f"{LIVE_VIEW_CONTROL_URL}/resume",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise PluginError(f"Could not restore the live camera view (HTTP {error.code}).") from error
    except URLError as error:
        raise PluginError(f"Could not contact the live-view service to restore the camera: {error}.") from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise PluginError(f"The live-view service returned an invalid resume response: {error}.") from error
    if not isinstance(result, dict) or not result.get("ok"):
        message = result.get("message", "The live-view service rejected the resume request.") if isinstance(result, dict) else "The live-view service returned an invalid response."
        raise PluginError(message)


def capture_camera(camera, resolution, destination):
    if not Path(camera).exists():
        raise PluginError(f"Camera device {camera} was not found.")
    if not os.access(camera, os.R_OK | os.W_OK):
        raise PluginError(f"FPP cannot access {camera}; check that the camera is connected and that the FPP user has camera-device access.")
    executable = shutil.which("fswebcam")
    if not executable:
        raise PluginError("fswebcam is missing; reinstall the plugin dependencies from the FPP Plugin Manager.")

    if fcntl is None:
        raise PluginError("Camera access requires the Linux file-lock API.")
    lock_path = destination.parent / "camera.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PluginError("The camera is still in use by live view. Stop the stream and try again.")

        command = [
            executable,
            "--no-banner",
            "--device",
            camera,
            "--resolution",
            resolution,
            "--frames",
            "1",
            "--skip",
            "2",
            str(destination),
        ]
        try:
            result = subprocess.run(command, capture_output=True, timeout=20, check=False)
        except subprocess.TimeoutExpired:
            raise PluginError("Camera capture timed out after 20 seconds.")
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    if result.returncode != 0 or not destination.is_file() or destination.stat().st_size == 0:
        raise PluginError(f"Camera capture failed (fswebcam exit code {result.returncode}).")


def load_font(font_path, size):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(font_path, size=size)
    except OSError:
        return ImageFont.load_default()


def wrap_caption(draw, text, font, max_width):
    words = text.split()
    lines = []
    current = ""
    for word in words:
        if draw.textbbox((0, 0), word, font=font)[2] > max_width:
            if current:
                lines.append(current)
                current = ""
            fragment = ""
            for character in word:
                candidate = fragment + character
                if fragment and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
                    lines.append(fragment)
                    fragment = character
                else:
                    fragment = candidate
            if fragment:
                current = fragment
            continue
        candidate = f"{current} {word}".strip()
        if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines[:2]


def draw_holly_leaf(draw, center_x, center_y, angle, length, half_width):
    radians = math.radians(angle)
    direction_x = math.cos(radians)
    direction_y = math.sin(radians)
    perpendicular_x = -direction_y
    perpendicular_y = direction_x
    points = (
        (center_x, center_y),
        (center_x + direction_x * length * 0.45 + perpendicular_x * half_width,
         center_y + direction_y * length * 0.45 + perpendicular_y * half_width),
        (center_x + direction_x * length, center_y + direction_y * length),
        (center_x + direction_x * length * 0.55 - perpendicular_x * half_width * 0.7,
         center_y + direction_y * length * 0.55 - perpendicular_y * half_width * 0.7),
    )
    draw.polygon(points, fill=(24, 112, 52, 245))
    draw.line(
        (center_x, center_y, center_x + direction_x * length * 0.8, center_y + direction_y * length * 0.8),
        fill=(113, 183, 91, 255),
        width=max(1, int(half_width // 5)),
    )


def draw_holly_cluster(draw, center_x, center_y, size, orientation):
    leaf_length = max(4, size * 1.8)
    leaf_width = max(2, size * 0.6)
    for angle_offset in (-48, 0, 48):
        draw_holly_leaf(
            draw,
            center_x,
            center_y,
            orientation + angle_offset,
            leaf_length,
            leaf_width,
        )

    berry_radius = max(1, size * 0.2)
    for offset_x, offset_y in ((-0.35, -0.15), (0.25, -0.25), (0.1, 0.35)):
        berry_x = center_x + size * offset_x
        berry_y = center_y + size * offset_y
        draw.ellipse(
            (
                berry_x - berry_radius,
                berry_y - berry_radius,
                berry_x + berry_radius,
                berry_y + berry_radius,
            ),
            fill=(215, 30, 45, 255),
            outline=(255, 190, 160, 255),
        )


def draw_snowflake(draw, center_x, center_y, radius):
    line_width = max(1, int(radius // 10))
    branch_length = radius * 0.38
    for angle in range(0, 360, 60):
        radians = math.radians(angle)
        direction_x = math.cos(radians)
        direction_y = math.sin(radians)
        end_x = center_x + direction_x * radius
        end_y = center_y + direction_y * radius
        draw.line(
            (center_x, center_y, end_x, end_y),
            fill=(235, 250, 255, 245),
            width=line_width,
        )
        branch_x = center_x + direction_x * radius * 0.62
        branch_y = center_y + direction_y * radius * 0.62
        for branch_angle in (angle + 135, angle + 225):
            branch_radians = math.radians(branch_angle)
            draw.line(
                (
                    branch_x,
                    branch_y,
                    branch_x + math.cos(branch_radians) * branch_length,
                    branch_y + math.sin(branch_radians) * branch_length,
                ),
                fill=(150, 220, 250, 245),
                width=line_width,
            )
    center_radius = max(1, radius // 6)
    draw.ellipse(
        (
            center_x - center_radius,
            center_y - center_radius,
            center_x + center_radius,
            center_y + center_radius,
        ),
        fill=(170, 230, 255, 255),
    )


def compose_image(source, destination, width, height, verdict, caption, frame_style):
    try:
        from PIL import Image, ImageDraw, ImageOps
    except ImportError:
        raise PluginError("Python Pillow is missing; reinstall the plugin dependencies.")

    try:
        with Image.open(source) as camera_image:
            image = ImageOps.fit(
                camera_image.convert("RGB"),
                (width, height),
                method=Image.Resampling.LANCZOS,
            ).convert("RGBA")
    except (OSError, ValueError) as error:
        raise PluginError(f"Could not read the captured camera image: {error}.")

    draw = ImageDraw.Draw(image, "RGBA")
    margin = max(2, min(width, height) // 40)
    if frame_style == "classic":
        draw.rectangle((1, 1, width - 2, height - 2), outline=(255, 215, 0, 255), width=max(1, margin // 2))
        draw.rectangle((margin, margin, width - margin - 1, height - margin - 1), outline=(255, 255, 255, 220), width=1)
    elif frame_style == "minimal":
        draw.rectangle((1, 1, width - 2, height - 2), outline=(255, 255, 255, 230), width=1)
    elif frame_style == "candy-cane":
        stripe = max(2, min(width, height) // 16)
        segment = max(4, min(width, height) // 7)
        for x in range(0, width, segment):
            color = (220, 30, 45, 255) if (x // segment) % 2 == 0 else (255, 255, 255, 255)
            draw.rectangle((x, 0, min(x + stripe - 1, width - 1), stripe - 1), fill=color)
            draw.rectangle((x, height - stripe, min(x + stripe - 1, width - 1), height - 1), fill=color)
        for y in range(0, height, segment):
            color = (220, 30, 45, 255) if (y // segment) % 2 == 0 else (255, 255, 255, 255)
            draw.rectangle((0, y, stripe - 1, min(y + stripe - 1, height - 1)), fill=color)
            draw.rectangle((width - stripe, y, width - 1, min(y + stripe - 1, height - 1)), fill=color)
    elif frame_style == "holly":
        short_side = min(width, height)
        stripe = max(2, short_side // 30)
        size = max(3, short_side // 36)
        spacing = max(48, short_side // 3)
        edge = stripe + size * 1.5
        draw.rectangle((1, 1, width - 2, height - 2), outline=(18, 92, 42, 255), width=stripe)
        draw.rectangle(
            (stripe + 2, stripe + 2, width - stripe - 3, height - stripe - 3),
            outline=(220, 190, 95, 220),
            width=max(1, stripe // 4),
        )
        for center_x in range(spacing // 2, width, spacing):
            draw_holly_cluster(draw, center_x, edge, size, -90)
            draw_holly_cluster(draw, center_x, height - edge, size, 90)
        for center_y in range(spacing, height - spacing // 2, spacing):
            draw_holly_cluster(draw, edge, center_y, size, 0)
            draw_holly_cluster(draw, width - edge, center_y, size, 180)
    elif frame_style == "snowflakes":
        short_side = min(width, height)
        radius = max(3, short_side // 18)
        spacing = max(48, short_side // 3)
        edge = radius + 2
        draw.rectangle((1, 1, width - 2, height - 2), outline=(125, 205, 240, 230), width=max(1, radius // 8))
        for center_x in range(spacing // 2, width, spacing):
            draw_snowflake(draw, center_x, edge, radius)
            draw_snowflake(draw, center_x, height - edge, radius)
        for center_y in range(spacing, height - spacing // 2, spacing):
            draw_snowflake(draw, edge, center_y, radius)
            draw_snowflake(draw, width - edge, center_y, radius)

    if verdict is None:
        image.convert("RGB").save(destination, format="PNG", optimize=True)
        return

    title = verdict.upper()
    title_size = max(4, min(48, height // 10, width // max(5, len(title))))
    title_font = load_font("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", title_size)
    caption_size = max(4, min(18, height // 24))
    caption_font = load_font("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", caption_size)
    title_box = draw.textbbox((0, 0), title, font=title_font)
    title_width = title_box[2] - title_box[0]
    title_height = title_box[3] - title_box[1]
    caption_lines = wrap_caption(draw, caption, caption_font, max(1, width - 2 * margin))
    caption_height = max(1, len(caption_lines)) * (caption_size + 2)
    bottom_padding = 2 * margin
    if frame_style == "candy-cane":
        bottom_padding = max(bottom_padding, max(2, min(width, height) // 16) + margin)
    elif frame_style == "holly":
        bottom_padding = max(bottom_padding, stripe + margin + int(size * 3))
    elif frame_style == "snowflakes":
        bottom_padding = max(bottom_padding, radius * 2 + margin)
    title_caption_gap = 2 * margin
    text_height = title_height + title_caption_gap + caption_height
    title_y = max(margin, height - bottom_padding - text_height)

    title_color = (235, 65, 65, 255) if verdict == "Naughty" else (70, 235, 125, 255)
    title_x = max(margin, (width - title_width) // 2)
    draw.text((title_x, title_y), title, font=title_font, fill=title_color, stroke_width=1, stroke_fill=(0, 0, 0, 230))
    y = min(height, title_y + title_height + title_caption_gap)
    for line in caption_lines:
        box = draw.textbbox((0, 0), line, font=caption_font)
        line_width = box[2] - box[0]
        draw.text(
            (max(margin, (width - line_width) // 2), y),
            line,
            font=caption_font,
            fill=(255, 255, 255, 255),
            stroke_width=1,
            stroke_fill=(0, 0, 0, 220),
        )
        y += caption_size + 2

    image.convert("RGB").save(destination, format="PNG", optimize=True)


def build_effect_arguments(model_name, duration, image_path):
    return [
        model_name,
        "Enabled",
        "Image",
        "Stretch",
        "Center",
        "0",
        str(duration),
        str(image_path),
    ]


def start_fpp_image_effect(model_name, duration, image_path):
    url = f"{API_BASE}/command/{quote('Overlay Model Effect', safe='')}"
    body = json.dumps(build_effect_arguments(model_name, duration, image_path)).encode("utf-8")
    request = Request(
        url,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=8) as response:
            response_body = response.read().decode("utf-8", errors="replace")
            if response.status < 200 or response.status >= 300:
                raise PluginError(f"FPP could not start the Image effect: HTTP {response.status}.")
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:200]
        raise PluginError(f"FPP could not start the Image effect (HTTP {error.code}): {detail}")
    except URLError as error:
        raise PluginError(f"Could not contact FPP to start the Image effect: {error}.")
    if "error" in response_body.lower() or "could not start" in response_body.lower():
        raise PluginError(f"FPP rejected the Image effect: {response_body[:200]}")


def send_remote_image(settings, image_path, duration):
    try:
        image = Path(image_path).read_bytes()
    except OSError as error:
        raise PluginError(f"Could not read the composed photo for remote delivery: {error}.") from error
    if not image or len(image) > MAX_REMOTE_IMAGE_BYTES:
        raise PluginError("The composed image is empty or too large to send to the second FPP.")

    urls = remote_display_urls(settings["remoteUrl"])
    failures = []
    for url in urls:
        try:
            send_remote_request(settings, image, duration, url)
        except PluginError as error:
            failures.append(f"{url}: {error}")
    if failures:
        raise PluginError("; ".join(failures))


def send_remote_request(settings, image, duration, url):
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(16)
    signed_data = (
        timestamp.encode("ascii")
        + b"."
        + nonce.encode("ascii")
        + b"."
        + str(duration).encode("ascii")
        + b"."
        + image
    )
    signature = hmac.new(
        settings["sharedSecret"].encode("utf-8"),
        signed_data,
        hashlib.sha256,
    ).hexdigest()
    request = Request(
        url,
        data=image,
        headers={
            "Accept": "application/json",
            "Content-Type": "image/png",
            "X-NON-Timestamp": timestamp,
            "X-NON-Nonce": nonce,
            "X-NON-Signature": signature,
            "X-NON-Duration": str(duration),
        },
        method="POST",
    )
    try:
        opener = build_opener(NoRedirectHandler())
        with opener.open(request, timeout=8) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise PluginError(f"The second FPP rejected the photo (HTTP {error.code}).") from error
    except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise PluginError(f"Could not deliver the photo to the second FPP: {error}.") from error
    if not isinstance(result, dict) or not result.get("ok"):
        raise PluginError("The second FPP returned an invalid delivery response.")


def write_status(directory, state, message, verdict=None):
    status = {"state": state, "message": message, "updatedAt": current_time()}
    if verdict:
        status["verdict"] = verdict
    path = directory / "status.json"
    temporary = path.with_name(path.name + ".tmp." + secrets.token_hex(4))
    temporary.write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def run_job(job_path, log_path, data_directory):
    os.umask(0o077)
    job = Path(job_path).resolve()
    directory = Path(data_directory).resolve()
    if job.parent != directory or not re.fullmatch(r"job-[a-f0-9]{16}\.json", job.name):
        raise PluginError("The temporary job file is outside the plugin data directory.")
    if not directory.is_dir():
        raise PluginError("The private plugin data directory is missing.")

    configure_logging(log_path)
    lock_path = directory / "worker.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        os.chmod(lock_path, 0o600)
        if fcntl is None:
            raise PluginError("The capture worker requires the Linux file-lock API.")
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            job.unlink(missing_ok=True)
            return 1

        photos = []
        try:
            write_status(directory, "starting", "Validating the capture settings.")
            settings = json.loads(job.read_text(encoding="utf-8"))
            duration = validate_settings(settings)
            write_status(directory, "starting", "Stopping HDMI live view before using the camera.")
            live_view_was_active = stop_live_view()
            write_status(directory, "starting", "Checking the camera and Frame Buffer model.")
            model = get_model(settings["model"])
            width, height = validate_framebuffer_model(model)
            verdict = choose_verdict(settings["verdictMode"])
            caption = settings["naughtyCaption"] if verdict == "Naughty" else settings["niceCaption"] if verdict else None
            token = secrets.token_hex(8)
            photo = directory / f"capture-{token}.jpg"
            composite = directory / f"overlay-{token}.png"
            photos.extend((photo, composite))

            write_status(directory, "starting", "Capturing a photo from the camera.")
            capture_camera(settings["camera"], settings["resolution"], photo)
            write_status(directory, "starting", "Composing the Naughty-or-Nice image.")
            compose_image(photo, composite, width, height, verdict, caption, settings["frameStyle"])

            # Recheck just before the command so we do not take over a model
            # that another FPP user enabled while the camera was capturing.
            write_status(directory, "starting", "Rechecking the Frame Buffer model before display.")
            model = get_model(settings["model"])
            validate_framebuffer_model(model)
            write_status(directory, "starting", "Starting the local timed image display.")
            start_fpp_image_effect(settings["model"], duration, composite)
            remote_error = None
            if settings.get("remoteEnabled", False):
                write_status(directory, "sending", "The local display is running; sending the photo to the configured receivers.", verdict)
                try:
                    send_remote_image(settings, composite, duration)
                    logging.info("Delivered the composed image to the configured receivers.")
                except PluginError as error:
                    remote_error = str(error)
                    logging.error("Remote photo delivery failed: %s", error)
            write_status(directory, "displaying", "The timed FPP overlay is running.", verdict)
            logging.info("Started %s image overlay on model %s for %s seconds.", verdict or "photo", settings["model"], duration)
            time.sleep(duration + 0.5)
            restore_error = None
            if live_view_was_active:
                write_status(directory, "restoring", "The photo display ended; restoring HDMI live view.", verdict)
                try:
                    restore_live_view(settings)
                except PluginError as error:
                    restore_error = str(error)
                    logging.error("Could not restore HDMI live view after photo display: %s", error)
            if remote_error or restore_error:
                details = []
                if remote_error:
                    details.append(f"remote delivery failed: {remote_error}")
                if restore_error:
                    details.append(f"HDMI live view could not be restored: {restore_error}")
                write_status(
                    directory,
                    "partial",
                    "The local photo was displayed locally, but " + "; ".join(details) + ".",
                    verdict,
                )
                return 1
            complete_message = "The overlay interval ended; FPP returned the model to its disabled state."
            if settings.get("remoteEnabled", False):
                complete_message += " The configured receivers also received the photo."
            if live_view_was_active:
                complete_message += " HDMI live view is being restored."
            write_status(directory, "complete", complete_message, verdict)
            return 0
        except (PluginError, OSError, ValueError, json.JSONDecodeError, URLError, subprocess.SubprocessError) as error:
            logging.error("Naughty or Nice operation failed: %s", error)
            try:
                write_status(directory, "failed", str(error))
            except OSError:
                logging.error("Could not save the operation failure status.")
            return 1
        except Exception as error:
            logging.exception("Unexpected error during the Naughty or Nice operation.")
            try:
                write_status(
                    directory,
                    "failed",
                    f"Unexpected {type(error).__name__}; check the plugin log for details.",
                )
            except OSError:
                logging.exception("Could not save the unexpected operation failure status.")
            return 1
        finally:
            for path in photos:
                try:
                    path.unlink(missing_ok=True)
                except OSError as error:
                    logging.error("Could not remove a temporary image: %s", error)
            try:
                job.unlink(missing_ok=True)
            except OSError as error:
                logging.error("Could not remove the temporary job request: %s", error)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("job_file")
    parser.add_argument("log_file")
    parser.add_argument("data_directory")
    arguments = parser.parse_args(argv)
    try:
        return run_job(arguments.job_file, arguments.log_file, arguments.data_directory)
    except (PluginError, OSError) as error:
        print(str(error), file=sys.stderr)
        try:
            directory = Path(arguments.data_directory)
            if directory.is_dir():
                write_status(directory, "failed", str(error))
        except (OSError, ValueError) as status_error:
            print(f"Could not save failure status: {status_error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
