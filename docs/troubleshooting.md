# Troubleshooting

Start with the logs:

```sh
systemctl status irfaced
journalctl -u irfaced -b                  # daemon: one line per authentication
journalctl -b /usr/bin/gnome-shell | grep -i irface   # extension errors
gnome-extensions info irface@cicciovillari.github.io
```

## The daemon does not start

- `journalctl -u irfaced -b` shows the Python error.
- **Models missing:** run `./scripts/download-models.sh`, then `sudo ./install.sh`
  again. The models must be in `/usr/local/share/irface/models`.
- **Missing Python packages:** install the packages listed in the README
  (`python3-onnxruntime`, `python3-opencv`, `python3-numpy`, `python3-yaml`,
  `python3-pam`).
- **YAML error after editing the config:**
  `python3 -c "import yaml; yaml.safe_load(open('/etc/irface/config.yaml'))"`.

## "IR camera not found"

- Check `v4l2-ctl --list-devices` and see [hardware.md](hardware.md).
- With `camera.device: auto`, `camera.name_match` must be part of the node name
  (`cat /sys/class/video4linux/video*/name`) and the node must offer
  `camera.pixel_format`. You can also set an explicit path.

## The image is dark / no face is found

- Run `irface snap /tmp/irface-snap.png` and look at the image.
- If the face is not lit by the IR emitter, the emitter control is wrong for your
  camera. Find the right `emitter.unit`, `selector` and `value` with
  [hardware.md](hardware.md).
- If roughly every other frame is dark and the metadata node is missing, irface
  cannot tell lit frames from dark ones in daylight. Check
  `v4l2-ctl -d /dev/videoN --list-formats-meta` for `UVCM`.
- Sit at a normal distance (40-70 cm) and look at the screen. Very large or very
  small faces are rejected (`auth.min_face_px`, `app.enroll.max_face_ratio`).

## "Camera shutter is closed"

Open the privacy shutter. With the shutter closed the camera sends zero frames, so
irface skips the face. To ignore the privacy control, set
`camera.respect_privacy_switch: false` (not recommended).

## The face is not recognized often enough

- Run `sudo irface test` and look at the scores.
- Add samples in the conditions that fail (glasses, different light, hat):
  `sudo irface add` or "Add samples" in the app.
- Enroll again in good conditions: `sudo irface enroll`.
- Use the app's Test page: it suggests a threshold based on your recent scores.
  Lowering the threshold makes unlock more tolerant but less secure.

## `sudo` still asks for the password at once

- Is the PAM profile enabled? `grep irface-pam /etc/pam.d/common-auth`. If not:
  `sudo pam-auth-update --enable irface`.
- Is the service listed in `auth.services`? `sudo -i` uses the PAM service
  `sudo-i` on recent Ubuntu.
- Over ssh the face is never used (`auth.skip_remote`).
- If no face is seen within `auth.no_face_timeout_s`, the password prompt comes
  right away. That is by design.

## Lock screen: the face does not start

- The extension must be enabled: `gnome-extensions enable irface@cicciovillari.github.io`
  (after logging out and back in once after installation).
- Right after locking with Super+L there is a short grace time
  (`ui.popup.lock_grace_ms`) without automatic scans. Move the mouse after it.
- Only one automatic scan runs per wake-up. After a failure, press **Retry** under
  the clock.
- A key press opens the password prompt. With `ui.lock.face_while_typing: true`
  the face keeps scanning while you type.
- The first login after boot always needs the password (GNOME keyring).

## Lock screen: keys do not open the password prompt

This was a bug in early versions: the hidden authentication prompt took keyboard
focus, so keys went into an invisible field. It is fixed in 0.1.0 (focus goes back
to the unlock dialog while the clock is shown). If you still see it:

- check that you run the extension from this repository
  (`gnome-extensions info irface@cicciovillari.github.io`);
- set `ui.lock.trace: true`, restart the session, reproduce, and look for
  `irface-trace` lines in `journalctl -b /usr/bin/gnome-shell`. The trace logs focus
  changes and text lengths only, never the text. Please attach it to an issue
  (check it first) and set `trace` back to `false`.

## The app says "Camera busy"

Only one program can use the camera at a time. The app releases the camera when
its window is not focused, so that unlock and `sudo` always work. Wait a moment or
focus the app window again.

## Undo everything quickly

```sh
sudo pam-auth-update --disable irface     # face off for sudo/polkit/login
gnome-extensions disable irface@cicciovillari.github.io   # lock screen back to stock
sudo systemctl stop irfaced
```

Your password works in every case, even when the daemon is stopped.
