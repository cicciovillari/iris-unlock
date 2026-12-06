# Contributing

Thanks for your interest in irface. Contributions are welcome, especially reports
from new hardware.

## Reporting hardware

If irface works (or does not work) on your laptop, please open an issue with:

- laptop model, CPU, distribution and GNOME version;
- the output of `v4l2-ctl --list-devices` and `v4l2-ctl -d /dev/videoN --list-formats-ext`
  for the IR node;
- the camera USB ID (`lsusb`) and the extension unit descriptors
  (`lsusb -v -d VENDOR:PRODUCT`);
- the emitter `unit`, `selector` and `value` that work for you.

Do **not** attach IR images of your face, score logs or enrolled face files.

## Pull requests

- Keep changes small and focused, and explain why they are needed.
- **No hardcoded tunables.** Thresholds, timeouts, sizes, colors and similar
  values go in `config.yaml` with a comment, and the code reads them from there.
  Only interface codes (V4L2, UVC, PAM), unit conversions and pure math constants
  belong in the code, as named constants.
- Code comments and user-facing strings in English.
- Before you submit, run:

  ```sh
  for f in install.sh uninstall.sh scripts/*.sh; do bash -n "$f"; done
  python3 -m py_compile irface/*.py app/faceunlock/*.py bin/irface bin/irface-pam app/irface-app
  python3 -c "import yaml; yaml.safe_load(open('config.yaml'))"
  ```

- Changes to PAM files or to the GNOME Shell extension must keep the password
  path working in every case. Test them with a root shell open.

## Security issues

Please do not open public issues for security problems. See [SECURITY.md](SECURITY.md).
