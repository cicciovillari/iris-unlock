# IRis Unlock: IR face unlock for Linux

**Windows Hello–style IR face unlock for Linux and GNOME.**

**IRis Unlock** (command: `irface`) is a face unlock and facial recognition login for Linux laptops that have
an infrared (IR) camera, the same hardware Windows Hello uses. It unlocks the GNOME
lock screen, `sudo`, `su` and polkit authorization dialogs with your face through
PAM. It works with GDM on Ubuntu, and it was built and tested on a Lenovo Yoga
Pro 7 with an Intel Meteor Lake (Core Ultra) CPU. You can think of it as a
Windows Hello alternative for Linux: it turns on the IR emitter, uses only
illuminated IR frames, runs InsightFace models on the CPU, and your password always
stays available as a fallback. The name is a play on **IR** and *iris*: it
recognizes your face, not your iris.

> ⚡ **Unlocks in about half a second.** Median **558 ms** from the
> authentication request to "unlocked", camera start included, 16 of 16
> attempts recognized on the first 2 frames. [See the benchmark](#speed).

![Lock screen while scanning](assets/screenshots/lock-screen-scan.png)

![Lock screen after a failed scan, with the Retry button](assets/screenshots/lock-screen-retry.png)

<img src="assets/screenshots/app-overview.png" alt="Face Unlock app, overview page" width="420">

*Lock screen screenshots taken in a headless GNOME Shell test session; the app
overview shows a drawn illustration. No real face or camera image is shown.*

---

## Contents

- [Features](#features)
- [Speed](#speed)
- [Problems this solves](#problems-this-solves)
- [Tested hardware](#tested-hardware)
- [Will it work on my laptop?](#will-it-work-on-my-laptop)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Daily use](#daily-use)
- [Configuration](#configuration)
- [How it works](#how-it-works)
- [Security and privacy](#security-and-privacy)
- [Uninstall](#uninstall)
- [FAQ](#faq)
- [Comparison with Howdy](#comparison-with-howdy)
- [Documentation](#documentation)
- [About me](#about-me)
- [Credits](#credits)
- [License](#license)

## Features

- **Fast unlock.** Usually 2 frames, about 0.55 s from start to unlock on the
  tested laptop. See [benchmarks](docs/benchmarks.md).
- **Real IR emitter control.** The IR LED is turned on through the UVC extension
  unit (the Microsoft camera extension), in the pulsed *alternating* mode that
  Windows Hello uses. Pulsed light is much stronger than "always on", so the face
  is lit by the emitter even in bright rooms.
- **Only illuminated frames, like Windows Hello.** The camera marks each frame as
  lit or dark in the Microsoft `FrameIllumination` metadata. irface reads it from
  the UVC metadata node and drops the dark frames. It does not guess from image
  brightness, which fails in daylight.
- **Low latency camera access.** A small raw V4L2 `mmap` reader instead of OpenCV:
  the first frame arrives in about 0.2 s.
- **Models stay in memory.** A root daemon (`irfaced`, systemd) keeps the SCRFD
  detector and the ArcFace recognizer loaded, and runs inference on the CPU
  performance cores only (hybrid Intel CPUs).
- **GNOME lock screen integration.** A GNOME Shell extension starts face
  authentication *in parallel* with the password (like a fingerprint reader). You
  can always type your password. A **Retry** button appears after a failure.
- **Animated popup.** A small "Dynamic Island" style popup appears under the camera
  for `sudo`, polkit and the lock screen, with the face landmarks the camera sees.
- **`sudo`, `su`, polkit and console login** through a standard
  `pam-auth-update` profile, easy to turn on and off.
- **GTK4 / libadwaita app** ("Face Unlock") for guided enrollment by head pose,
  live recognition test, threshold tuning and face deletion.
- **Safe by default.** Saving, deleting a face or changing the threshold requires
  your account password (never the face itself). Remote logins (ssh) never use the
  face. A closed privacy shutter skips straight to the password.
- **No hardcoded tuning.** Every threshold, timeout, size and animation value
  lives in one commented [`config.yaml`](config.yaml).

## Speed

Measured on the test laptop (Lenovo Yoga Pro 7, Intel Core Ultra 7 155H),
looking at the screen, office light. The time is taken by the daemon itself:
it starts when PAM asks for authentication and ends when the face is accepted,
so it includes opening the camera and turning on the IR emitter.

**Controlled run: 16 `sudo` authentications in a row, face only (no password)**

| | Time |
|---|---|
| **Median** | **558 ms** |
| Fastest | 532 ms |
| Slowest | 666 ms |
| Recognized | 16 of 16, always on the first 2 frames |
| Owner score | 0.73 - 0.79 (threshold 0.60) |

Where the half second goes:

| Step | Time |
|---|---|
| Open the IR camera, turn on the emitter, first frame | about 0.2 s |
| Two lit IR frames (the emitter lights every other frame, 7.5 lit frames/s) with detection and recognition | about 0.35 s |

Two lit frames are required on purpose (`auth.frames_required: 2`): one more
check against a lucky match, for about 0.15 s.

**Daily use: 153 real unlocks over three days (lock screen, sudo, polkit)**

| | Median | 90% of unlocks within | Fastest |
|---|---|---|---|
| `sudo` | 573 ms | 1.4 s | 455 ms |
| Lock screen | 828 ms | 2.3 s | 473 ms |
| All | 620 ms | 1.8 s | 455 ms |

The lock screen is slower in daily use because the scan starts as soon as the
screen wakes up, often before you are looking at it; the time also includes
the first days of development. 58% of all unlocks needed only the minimum 2
frames.

Measure your own laptop: `sudo scripts/benchmark-log.py` prints the same tables
from your score log (statistics only, no names). Full details in
[docs/benchmarks.md](docs/benchmarks.md).

## Problems this solves

- **How do I use my laptop's IR camera (Windows Hello camera) on Linux?**  
  irface turns on the IR emitter through the UVC extension unit and uses the IR camera for face unlock.
- **Is there a Windows Hello alternative for Ubuntu / GNOME?**  
  Yes: irface unlocks the GNOME lock screen, sudo and polkit with your face, in about half a second.
- **Howdy does not work on the GNOME lock screen, or it is slow / the IR emitter stays off.**  
  irface runs a daemon with the models always loaded, has its own GNOME Shell extension for the lock screen, and handles the emitter itself.
- **Face recognition login with PAM on Linux.**  
  irface ships a PAM profile (`pam-auth-update --enable irface`) and a GDM service that runs next to the password.
- **The IR emitter of my Lenovo / Dell / HP laptop does not turn on in Linux.**  
  docs/hardware.md explains how to find and set the emitter control (UVC extension unit and selector) on other models.

Not sure it fits your PC? See [Will it work on my laptop?](#will-it-work-on-my-laptop) or ask your AI assistant to read [AGENTS.md](AGENTS.md).

## Tested hardware

| Laptop | CPU | IR camera | OS | Desktop | Status |
|---|---|---|---|---|---|
| Lenovo Yoga Pro 7 14IMH9 (83E2) | Intel Core Ultra 7 155H (Meteor Lake) | Luxvisions `30c9:00c2`, IR node GREY 640x360, emitter on UVC unit 7 selector 6 | Ubuntu 26.04 | GNOME 50, Wayland, GDM | Works, daily use |

If you get it working on another laptop, please open an issue or a pull request
with your model, camera USB ID and emitter settings, so the table can grow.

## Will it work on my laptop?

- **Laptops like the tested one:** very likely. Other Lenovo Yoga / IdeaPad /
  ThinkPad models with the same or a similar Luxvisions IR module should work with
  the default config or small changes.
- **Other Windows Hello laptops with a UVC IR camera:** probably. Most Windows
  Hello cameras are USB Video Class devices that expose a grayscale IR stream and
  the Microsoft camera extension unit. You may need to change the camera name, the
  emitter unit/selector/value, and maybe the resolution. The guide
  [docs/hardware.md](docs/hardware.md) shows how to check your camera and find the
  emitter control.
- **Laptops without an IR camera (only a normal RGB webcam):** no. irface is built
  around IR. An RGB webcam is much easier to fool with a photo, and irface does not
  support it.
- **Other desktops (KDE, Xfce, ...):** the daemon, CLI and PAM parts are desktop
  independent, so `sudo` and polkit should work. The lock screen integration and the
  popup are GNOME Shell only (GNOME 50).
- **Other PCs and projects:** even if it does not run as is, the code can be an
  inspiration: the V4L2 reader, the UVC extension unit control, the
  `FrameIllumination` metadata parser and the GNOME Shell patches are small and
  self-contained.

## Requirements

- Linux with a UVC IR camera and IR emitter (see above).
- Ubuntu 26.04 or a similar recent distribution, `systemd`, PAM with
  `pam-auth-update` (Debian/Ubuntu family).
- GNOME Shell 50 with GDM for the lock screen part.
- Python 3 and these packages (Ubuntu names):

```sh
sudo apt install python3-numpy python3-opencv python3-onnxruntime python3-yaml \
    python3-pam v4l-utils python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 curl unzip
```

- The InsightFace `buffalo_l` models (downloaded by a script, see the note on the
  [model license](#license)).

## Quick start

> **Keep a root shell open while you set up PAM** (for example `sudo -i` in a
> second terminal), so you can undo changes if something goes wrong. The password
> always works as a fallback, but it is good practice with any PAM change.

```sh
git clone https://github.com/cicciovillari/iris-unlock.git
cd iris-unlock

# 1. Check that your IR camera is there (see docs/hardware.md)
v4l2-ctl --list-devices

# 2. Download the two models (InsightFace, non-commercial license)
./scripts/download-models.sh

# 3. Install the daemon, CLI, PAM files, GNOME Shell extension and app
sudo ./install.sh

# 4. Check the camera and the emitter: the image should show your face lit in IR
irface snap /tmp/irface-snap.png

# 5. Enroll your face (or use the "Face Unlock" app)
sudo irface enroll

# 6. Check the scores live (Ctrl+C to quit)
sudo irface test

# 7. Turn on face authentication for sudo, polkit, su and login
sudo pam-auth-update --enable irface

# 8. Log out and back in, then enable the GNOME Shell extension
gnome-extensions enable irface@cicciovillari.github.io
```

Then lock the screen (Super+L), wait a moment and move the mouse: the scan starts
and the screen unlocks when your face is recognized.

## Daily use

| Where | What happens |
|---|---|
| Lock screen | The scan starts on mouse movement or on resume from suspend. Any key or click opens the normal password prompt; the face can keep scanning while you type. After a failure, press **Retry** under the clock. |
| `sudo`, `su` | The popup appears and the face is checked for up to 3 s; if it fails, you get the normal password prompt. |
| Authorization dialogs (polkit) | Same as `sudo`. |
| First login after boot | The password is required, because it unlocks the GNOME keyring. |
| ssh / remote | Never uses the face. |

CLI commands:

```text
sudo irface enroll [user]   enroll your face (replaces the old one)
sudo irface add [user]      add samples (e.g. with and without glasses)
sudo irface test [user]     live scores, to tune the threshold
sudo irface remove [user]   delete the enrolled face
sudo irface list            enrolled users
irface snap [file.png]      save an IR image with the detected faces
```

The **Face Unlock** app (`irface-app`) does the same with a guided enrollment
(a ring that fills as you turn your head), a live test with a draggable threshold
and a suggested value. Saving or deleting asks for your password.

## Configuration

Everything is in `/etc/irface/config.yaml` (installed from
[`config.yaml`](config.yaml), which is fully commented). Restart the daemon after a
change:

```sh
sudo systemctl restart irfaced
```

The most useful keys:

| Key | Default | Meaning |
|---|---|---|
| `camera.device` | `auto` | IR video node, or `auto` (match `name_match` + `pixel_format`) |
| `camera.width`, `height`, `fps` | 640, 360, 15 | IR stream format |
| `emitter.unit`, `selector`, `value` | 7, 6, `010302...` | UVC control that turns on the IR LED (alternating mode) |
| `auth.match_threshold` | 0.60 | Minimum cosine similarity to accept a face |
| `auth.frames_required` | 2 | Frames above threshold needed to unlock |
| `auth.timeout_s` | 3.0 | Maximum scan time for `sudo`/polkit |
| `auth.services` | `gdm-irface, sudo, sudo-i, polkit-1, su, login` | PAM services where the face is accepted |
| `auth.password_on_first_login` | true | Ask the password at the first login (keyring) |
| `liveness.min_face_brightness`, `min_face_contrast` | 25, 8 | Reject faces that are too dark in IR (screens) |
| `models.cpu_affinity` | `performance` | Run inference on P-cores only |
| `paths.score_log` | `/var/log/irface/scores.log` | Score history for tuning; `""` to disable |
| `ui.popup.*`, `ui.lock.*`, `app.*` | | Look and behavior of the popup, lock screen badge and app |

The threshold can also be changed from the app (password required). It is
written back to the config file.

## How it works

```text
PAM (sudo, polkit, su, login, gdm-irface)
  -> pam_exec -> irface-pam  (small client, no numpy)
  -> Unix socket /run/irface/irface.sock
  -> irfaced (root, systemd): models in memory
       -> UVC control: IR emitter on (alternating)
       -> V4L2 mmap: IR frames + UVC metadata (lit / dark)
       -> SCRFD face detection -> alignment -> ArcFace embedding
       -> cosine similarity with your enrolled samples
  -> events to the GNOME Shell extension (popup, lock screen badge)
```

On the lock screen, the GNOME Shell extension starts the separate PAM service
`gdm-irface` in the background next to `gdm-password`, the same way GNOME runs the
fingerprint service. The password conversation is never blocked by the face.

Full details, with a diagram: [docs/architecture.md](docs/architecture.md).

## Security and privacy

Please read [SECURITY.md](SECURITY.md) before you rely on it. In short:

- **This is a convenience feature, not a certified biometric system.** The IR
  liveness check is basic: it rejects faces that look too dark or flat in IR
  (phone and laptop screens look black in IR), but it is not a certified
  anti-spoofing system. A good 3D mask or a determined attacker may fool it.
  A close relative or twin may be accepted.
- **Your password always works**, on the lock screen, for `sudo` and for polkit.
- The face is **never used for remote logins**, and never to save or delete a face
  or to change the threshold (those need the password).
- **Everything stays on your computer.** No network access: the daemon is limited
  to Unix sockets by systemd (`RestrictAddressFamilies=AF_UNIX`).
- **No images are stored.** Only face embeddings (512 numbers per sample) are
  saved, in `/var/lib/irface/faces` (root only, mode 0700). Scores are logged
  to `/var/log/irface/scores.log` (root only) unless you disable it.
- The camera is open only while a scan is running. The IR emitter is turned off by
  the camera when the stream stops.

## Uninstall

```sh
sudo pam-auth-update --disable irface   # turn off face authentication only
sudo ./uninstall.sh                     # remove everything except config and faces
sudo rm -rf /etc/irface /var/lib/irface /var/log/irface   # optional: remove all data
```

## FAQ

**Does it work in the dark?**
Yes. The IR emitter lights your face; ambient light is not needed.

**Does it work with glasses?**
Usually yes. If it fails more often with glasses, run `sudo irface add` (or
"Add samples" in the app) while wearing them.

**Can a photo or a phone screen unlock it?**
Phone and laptop screens look black to an IR camera, and dark faces are rejected.
A printed photo in IR is a different matter: it is not a tested or certified
protection. See [SECURITY.md](SECURITY.md).

**Why does it ask for the password after a reboot?**
On purpose: the first login unlocks the GNOME keyring, which needs the password.
Change `auth.password_on_first_login` if you really want otherwise.

**The lock screen shows "Camera shutter is closed".**
Open the privacy shutter. With the shutter closed the camera delivers no frames,
so irface skips straight to the password.

**Is it slow on battery?**
Inference runs only during a scan, on the performance cores, and takes about
85 ms per frame on the tested laptop.

**Where are the logs?**
`journalctl -u irfaced` for the daemon, `journalctl -b /usr/bin/gnome-shell` for
the extension. See [docs/troubleshooting.md](docs/troubleshooting.md).

**Can I use it commercially?**
The code is MIT. The InsightFace models are **not**: they are licensed for
non-commercial research use only. For commercial use you need other models or a
license from InsightFace.

## Comparison with Howdy

[Howdy](https://github.com/boltgolt/howdy) is the best known face authentication
project for Linux and an inspiration for this kind of work. irface takes a
different approach in a few places. Both are valid, and Howdy supports far more
hardware and distributions.

| | Howdy | irface |
|---|---|---|
| Focus | General purpose, many cameras and distributions | Windows Hello–style IR laptops, GNOME |
| Models | dlib face recognition | InsightFace SCRFD + ArcFace (ONNX Runtime) |
| Process model | Loads per authentication | Root daemon keeps models in memory |
| IR emitter | Needs a separate tool on many laptops (e.g. linux-enable-ir-emitter) | Built in: sets the UVC extension control at every open |
| Lit / dark frames | Brightness based | Microsoft `FrameIllumination` metadata, like Windows Hello |
| GNOME lock screen | Through the PAM stack | Separate `gdm-irface` service in parallel with the password, Retry button, popup |
| Enrollment GUI | CLI (GUI in recent versions) | CLI and a GTK4 app with guided head-pose enrollment |
| Maturity | Many years, large user base | New, tested on one laptop model |

## Documentation

- [docs/architecture.md](docs/architecture.md): components, data flow, PAM and GNOME integration
- [docs/hardware.md](docs/hardware.md): check your IR camera and emitter, find the UVC unit and selector
- [docs/benchmarks.md](docs/benchmarks.md): timing and score measurements
- [docs/troubleshooting.md](docs/troubleshooting.md): common problems and fixes
- [models/README.md](models/README.md): the models and their license
- [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md), [CHANGELOG.md](CHANGELOG.md)

## About me

Hi, I'm [Francesco Villari](https://github.com/cicciovillari). I studied Automation
Engineering at the University of Bologna, where I focused on robotics and
computer vision, and I work as a control engineer in the construction
equipment industry.

On Windows my laptop unlocked with Windows Hello as soon as I looked at it.
On Ubuntu the same IR camera sat unused, and I kept typing my password many
times a day. I wanted the same experience on Linux: fast, local, and with the
password always there as a fallback. That is IRis Unlock.

I came up with the idea, set the direction, defined the benchmarks and the
guidelines for orchestrating the work. The implementation was done with
Claude Opus and Claude Sonnet (Anthropic), following my directions, and
every version was tested on my own laptop.

## Credits

Thanks to:

- [InsightFace](https://github.com/deepinsight/insightface) for the SCRFD and
  ArcFace models.
- [Howdy](https://github.com/boltgolt/howdy) and
  [linux-enable-ir-emitter](https://github.com/EmixamPP/linux-enable-ir-emitter)
  for showing that IR face unlock on Linux is possible.
- Microsoft's public documentation of the UVC camera extensions and frame metadata.

## License

- **Code:** MIT, see [LICENSE](LICENSE). The MIT license applies to the code in this
  repository only.
- **Models:** the InsightFace `buffalo_l` models (`det_10g.onnx`,
  `w600k_r50.onnx`) are **not included** and are **not MIT**. They are provided by
  InsightFace for **non-commercial research purposes only**. The script
  `scripts/download-models.sh` downloads them from the official InsightFace release.
  See [models/README.md](models/README.md).

---

Keywords: Linux face unlock, IR camera, infrared face recognition, Windows Hello
alternative for Linux, GNOME lock screen, GDM, PAM, sudo, polkit, Ubuntu, Lenovo
Yoga, Intel Meteor Lake, InsightFace, ArcFace, SCRFD, V4L2, UVC.
