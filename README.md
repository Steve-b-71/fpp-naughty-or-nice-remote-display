# FPP Naughty or Nice

A two-player FPP plugin for a Raspberry Pi camera station and a projector display. The camera station captures a USB camera photo on demand or from an optional GPIO button, keeps the operator-started local HDMI preview, composes the Naughty-or-Nice frame, and displays it locally. When enabled, it also sends the final composed image to a second FPP, which shows it on a dedicated HDMI Frame Buffer (FB) model for the configured duration. Both players use FPP's timed Image overlay effect; neither player stops or restarts its playlist. Temporary images are deleted after display.

## Compatibility and installation

The initial release targets FPP 10.5 and later within the same major version. Dependencies (`fswebcam`, `python3-pil`, `fonts-dejavu-core`, and `python3-gpiozero`) are declared in `pluginInfo.json` for FPP to install; `python3-opencv` (live view only) is installed best-effort by the install script.

The FPP Plugin Manager's catalog is maintained separately in [FalconChristmas/fpp-data/pluginList.json](https://github.com/FalconChristmas/fpp-data/blob/master/pluginList.json): creating a repository does not automatically add a plugin to that list. The players must have access to this repository to install it from its Git URL; to list the plugin in the Plugin Manager, submit it to the FPP data maintainers. On FPP 10.5, the UI level had to be set to **Developer** to expose the Git URL installation option. Installing through the FPP Plugin Manager handles the dependencies declared in `pluginInfo.json`; if you clone the repository manually instead, install its Debian packages (`fswebcam`, `python3-pil`, `fonts-dejavu-core`, `python3-gpiozero`, and `python3-opencv`) yourself.

## FPP setup

1. Install this same plugin repository on both FPP players.
2. On each player, create and test a **Frame Buffer Model (FB)** in FPP's **Pixel Overlay Models**, sized for that HDMI output. Keep it disabled and dedicated to this plugin; the plugin does not rewrite FPP's model or display configuration.
3. On the projector-connected FPP, choose **Display (Receiver)** as the plugin role, select its dedicated disabled FB model, enter a random shared secret between 32 and 128 characters using letters, numbers, hyphens, or underscores, and set its **Display duration** and **Receiver TCP port**. Save the settings. The port defaults to 8766; choose an available port that the FPP service user can bind.
4. On the camera FPP, connect a USB camera and confirm the FPP service user can access its `/dev/videoN` device. Choose **Camera (Sender)**, enter the same shared secret, configure its local camera and FB model, verdict, captions, frame and its own display duration, then save. The sender and receiver use their independently saved durations for their respective HDMI displays. Verdict options include **60% Nice / 40% Naughty** and **No Verdict**, which displays the photo without a verdict or caption while retaining the selected frame. Frame choices include **Holly & berries** and **Snowflakes**, alongside classic gold, candy cane, minimal and no frame. Set **Start live view when FPP powers on** to **Enabled** if you want the HDMI camera view to start automatically at boot; it is disabled by default.
5. On the camera FPP, enable **Send photos to Display (Receiver)** and enter one or more receiver HTTP addresses separated by commas, each with its configured port (for example `http://192.168.1.20:8766, http://192.168.1.21:9000`), then save. If a port is omitted, the sender uses 8766. Configure the same shared secret on every receiver. To use Raspberry Pi buttons, choose separate BCM GPIO pins in **GPIO photo trigger** and/or **GPIO live-view toggle** and save.

The sender signs each PNG and its local display duration with HMAC-SHA256 using the shared secret; the secret itself is never sent. Each receiver authenticates the request and uses its own saved display duration. Receiver requests expire after 60 seconds, each signature can be used once, uploads are limited to 20 MiB and 2,000,000 pixels, and only valid PNGs are accepted. Use only on a trusted local network and restrict each receiver's configured inbound TCP port to the sender and trusted LAN. Each receiver checks that its dedicated model is disabled before displaying a photo. If a receiver is unavailable, the sender still attempts the others, displays the photo locally, and reports the failed address in the plugin status.

The optional GPIO buttons use Raspberry Pi **BCM GPIO numbering** and internal pull-ups. Wire each momentary button between its selected GPIO pin and ground; never connect a GPIO pin to 5V. Use different pins for the photo and live-view buttons, and avoid pins already used by other hardware. The plugin installs a systemd monitor service that watches the saved pin selections. Each live-view button press starts or stops the view using the saved camera, resolution and Frame Buffer model. Both buttons are disabled by default and work only on the camera station; manual controls remain available. Wait until a photo display finishes before using the live-view button.

Use **Start HDMI live view** to send camera frames directly to the configured FPP Frame Buffer model. It does not show a browser video preview. The optional **Start live view when FPP powers on** setting starts the stream automatically on boot; the service retries briefly while FPP finishes starting. It is disabled by default. The model stays enabled until **Stop HDMI live view** is pressed; stopping disables it and restores normal FPP output. A manual or GPIO photo request stops live view before accessing the camera, then restores it after the timed photo display if it was active before the request. If live view was not active, the timed photo effect ends and FPP returns to the normal show. Live frames are not saved.

FPP commands **Naughty or Nice - Take Photo**, **Naughty or Nice - Start Live View**, and **Naughty or Nice - Stop Live View** can also be used from FPP command presets, events, or schedules. They use the saved camera-station settings; save the settings before running them. Capture and live-view commands are queued asynchronously. The capture result appears in the plugin status; live-view command failures are logged in `plugin-fpp-naughty-or-nice-live-view.log`. Start and photo commands require the Camera (Sender) role. Restart FPP if the commands do not appear after installation or an update.

The image is sent to each FPP's documented `Overlay Model Effect` command as an `Image` effect with a bounded duration. FPP clears and disables each model when that interval ends, returning the display to the current show. Temporary files are held under `plugindata/fpp-naughty-or-nice/` with private permissions; use **Clear temporary files** on the camera station to remove leftovers from an interrupted capture. The receiver removes its copy after the timed effect and recovers/removes an interrupted receiver image when its service restarts.

### Camera privacy

Photos are captured only by the **Take photo and display** button, an explicitly configured GPIO button press, or an FPP command. Photos and composites remain on the camera station through the timed display interval, then are removed. If remote delivery is enabled, the composed PNG is sent to each configured FPP receiver and retained there only through its display interval. Live-view frames go only to the configured camera-station HDMI output while enabled (including when auto-start is opted into) and are not saved. If a camera can see a public area, the operator is responsible for applicable notices, consent and local camera laws.

The local live view uses FPP's [`PUT /api/overlays/model/{model}/data` image API](https://github.com/FalconChristmas/fpp/blob/10.5/docs/PixelOverlayBulkData.md) to send JPEG frames to the Frame Buffer model. The service records the active model so it can disable the model if the live-view process is interrupted and restarted. Remote photo delivery is a separate authenticated endpoint on the receiver; it never exposes an unauthenticated arbitrary-image upload.

## Display/camera behavior and validation

The implementation was checked against the FPP 10.5 source contracts:

- [`POST /api/command/{command}` accepts a JSON array](https://github.com/FalconChristmas/fpp/blob/10.5/src/commands/Commands.cpp#L1014-L1025), and FPP's [Image effect](https://github.com/FalconChristmas/fpp/blob/10.5/src/overlays/PixelOverlayEffects.cpp#L1623-L1785) accepts an absolute image path and a duration; it clears the image and disables a model that the effect auto-enabled.
- [Frame Buffer (FB) Pixel Overlay models](https://github.com/FalconChristmas/fpp/blob/10.5/www/help/pixeloverlaymodels.php) are intended for video/image output and are separate from channel-range models.

Initial user testing on FPP 10.5 confirmed that the plugin installs, captures a photo from a USB camera, and displays the composed image. Remote receiver networking and dual-player playback still require validation on the target Raspberry Pi/FPP hardware. Verify both Frame Buffer mappings, the receiver TCP port/firewall, the shared secret, and return to each running show before public use. If capture fails, check that `fswebcam` is installed, the selected `/dev/videoN` exists, and the FPP service user can read/write the camera.

## Development checks

Run the focused Python tests with:

```sh
python3 -m unittest discover -s tests
```

`pluginInfo.json` is strict JSON. The official plugin format and review guidance are in the [FPP plugin template](https://github.com/FalconChristmas/fpp-plugin-Template), and the [FPP plugin development guide](https://github.com/FalconChristmas/fpp/blob/master/docs/Plugin_Development.md) describes plugin install and removal.
