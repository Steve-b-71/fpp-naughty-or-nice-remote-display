# FPP Naughty or Nice

A local-only FPP plugin that captures a USB camera photo on demand or from an optional Raspberry Pi GPIO button, provides an operator-started live camera view on the FPP HDMI output, composes a Naughty-or-Nice frame, and shows it through a configured Frame Buffer (FB) Pixel Overlay model. The default display time is 10 seconds. It uses FPP's timed Image overlay effect; it does not stop or restart the playlist. Camera photos and composites are deleted after FPP loads the image.

## Compatibility and installation

The initial release targets FPP 10.5 and later within the same major version. Dependencies (`fswebcam`, `python3-pil`, `fonts-dejavu-core`, `python3-gpiozero`, and `python3-opencv`) are declared in `pluginInfo.json` for FPP to install.

This repository is public, so an FPP player can clone it without a private GitHub token. The FPP Plugin Manager's catalog is maintained separately in [FalconChristmas/fpp-data/pluginList.json](https://github.com/FalconChristmas/fpp-data/blob/master/pluginList.json): creating a public GitHub repository does not automatically add a plugin to that list. To make this plugin appear in the Plugin Manager, submit it to the FPP data maintainers and have its repository added to the catalog. Until it is listed, install it from its Git URL in the Plugin Manager. On FPP 10.5, the UI level had to be set to **Developer** to expose the Git URL installation option. Installing through the FPP Plugin Manager handles the dependencies declared in `pluginInfo.json`; if you clone the repository manually instead, install its Debian packages (`fswebcam`, `python3-pil`, `fonts-dejavu-core`, `python3-gpiozero`, and `python3-opencv`) yourself.

## FPP setup

1. Connect a USB camera and confirm FPP can access its `/dev/videoN` device as the FPP service user. The plugin does not change device permissions or install a camera service.
2. In FPP's **Pixel Overlay Models**, add and test a **Frame Buffer Model (FB)** sized for the intended display and configured for the correct HDMI/frame-buffer output. The plugin only uses an existing FB model; it does not rewrite FPP's model or display configuration.
3. Keep that model **disabled** when not in use and dedicate it to this plugin. The plugin refuses active models so it does not take over another overlay.
4. Open **Naughty or Nice** in the plugin's FPP menu, select the camera and FB model, configure the verdict, captions, frame and duration, then save and trigger a capture. To use a Raspberry Pi button, choose a BCM GPIO pin in **GPIO photo trigger** and save.

The optional GPIO trigger uses Raspberry Pi **BCM GPIO numbering**, an internal pull-up, and triggers when the selected pin is connected to ground. Wire a momentary button between the selected GPIO pin and a ground pin; never connect a GPIO pin to 5V. Avoid pins already used by other hardware. The plugin installs a systemd monitor service; it watches the saved pin selection and is inactive when **Disabled** is selected. Manual capture remains available regardless of GPIO configuration.

Use **Start HDMI live view** to show the camera continuously on the HDMI/frame-buffer output mapped to the selected FB model. It takes over that dedicated model until you press **Stop HDMI live view**; FPP disables the model afterward so the normal output resumes. A manual or GPIO photo request stops live view before accessing the camera. Frames are sent directly to FPP's Pixel Overlay API and are not saved.

The image is sent to FPP's documented `Overlay Model Effect` command as an `Image` effect with a bounded duration. FPP clears and disables the model when that interval ends, returning the display to the current show. Temporary files are held under `plugindata/fpp-naughty-or-nice/` with private permissions; use **Clear temporary files** to remove leftovers from an interrupted process.

### Camera privacy

Photos are captured only by the **Take photo and display** button or an explicitly configured GPIO button press. Photos and composites remain on the player through the timed display interval, then are removed. Live-view frames are sent to the connected HDMI display only while live view is enabled and are not saved. If a camera can see a public area, the operator is responsible for applicable notices, consent and local camera laws.

## Display/camera behavior and validation

The implementation was checked against the FPP 10.5 source contracts:

- [`POST /api/command/{command}` accepts a JSON array](https://github.com/FalconChristmas/fpp/blob/10.5/src/commands/Commands.cpp#L1014-L1025), and FPP's [Image effect](https://github.com/FalconChristmas/fpp/blob/10.5/src/overlays/PixelOverlayEffects.cpp#L1623-L1785) accepts an absolute image path and a duration; it clears the image and disables a model that the effect auto-enabled.
- The [Pixel Overlay bulk-data API](https://github.com/FalconChristmas/fpp/blob/10.5/docs/PixelOverlayBulkData.md) accepts encoded image frames with `PUT /api/overlays/model/{model}/data`. Live view sends frames to the selected FB model and disables it when stopped.
- [Frame Buffer (FB) Pixel Overlay models](https://github.com/FalconChristmas/fpp/blob/10.5/www/help/pixeloverlaymodels.php) are intended for video/image output and are separate from channel-range models.

Initial user testing on FPP 10.5 confirmed that the plugin installs, captures a photo from a USB camera, and displays the composed image. Hardware configurations vary, so verify the selected camera, frame-buffer mapping and return to the running show on the target player before public use. If capture fails, check that `fswebcam` is installed, the selected `/dev/videoN` exists, and the FPP service user can read/write the camera.

## Development checks

Run the focused Python tests with:

```sh
python3 -m unittest discover -s tests
```

`pluginInfo.json` is strict JSON. The official plugin format and review guidance are in the [FPP plugin template](https://github.com/FalconChristmas/fpp-plugin-Template), and the [FPP plugin development guide](https://github.com/FalconChristmas/fpp/blob/master/docs/Plugin_Development.md) describes plugin install and removal.
