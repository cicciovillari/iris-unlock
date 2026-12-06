# Architecture

irface has five parts: a root daemon, a tiny PAM client, PAM configuration, a
GNOME Shell extension and a GTK4 app. They talk over one Unix socket with one JSON
line per message.

```mermaid
flowchart LR
    subgraph Kernel["Kernel / hardware"]
        CAM["IR camera (UVC)<br/>video node GREY 640x360"]
        META["UVC metadata node<br/>(UVCM: FrameIllumination)"]
        XU["UVC extension unit<br/>(IR emitter control)"]
    end

    subgraph Daemon["irfaced (root, systemd)"]
        V4L2["V4L2 mmap reader<br/>camera.py"]
        ENG["SCRFD detector + ArcFace<br/>engine.py (ONNX Runtime, P-cores)"]
        AUTH["Authenticator<br/>core.py"]
        SOCK["Unix socket server<br/>daemon.py"]
        STORE[("/var/lib/irface/faces<br/>embeddings only")]
    end

    subgraph PAM["PAM"]
        SUDO["sudo / su / polkit-1 / login<br/>(pam-auth-update profile)"]
        GDMI["gdm-irface<br/>(lock screen, parallel)"]
        GDMP["gdm-password<br/>(unchanged)"]
        ENR["irface-enroll<br/>(password only)"]
        CLI_PAM["irface-pam<br/>(pam_exec client)"]
    end

    subgraph Desktop["User session"]
        EXT["GNOME Shell extension<br/>popup, lock screen badge, Retry"]
        APP["Face Unlock app (GTK4)<br/>enroll, test, threshold"]
        CLI["irface CLI"]
    end

    XU -- "SET_CUR at every open" --> CAM
    CAM --> V4L2
    META --> V4L2
    V4L2 --> AUTH
    AUTH --> ENG
    AUTH <--> STORE
    SOCK --> AUTH

    SUDO --> CLI_PAM
    GDMI --> CLI_PAM
    CLI_PAM -- "auth (root only)" --> SOCK
    SOCK -- "events + result" --> CLI_PAM

    EXT -- "watch" --> SOCK
    SOCK -- "scan events, landmarks" --> EXT
    EXT -- "starts gdm-irface next to gdm-password" --> GDMI
    EXT -.-> GDMP

    APP -- "status / get / save / remove / set_threshold" --> SOCK
    SOCK -- "password check" --> ENR
    CLI --> ENG
```

## Components

### `irfaced` (daemon)

- Files: `irface/daemon.py`, `irface/core.py`, `irface/engine.py`,
  `irface/camera.py`, started by `bin/irfaced` and `systemd/irfaced.service`.
- Runs as root under systemd with a restricted sandbox: `ProtectSystem=strict`,
  `ProtectHome=yes`, `PrivateTmp=yes`, `NoNewPrivileges=yes`,
  `RestrictAddressFamilies=AF_UNIX`, and only video4linux devices allowed.
  `/etc/irface` is writable so the app can save the threshold.
- Loads both models once at startup and runs one warm-up inference, so the first
  real scan is fast.
- Pins itself to the CPU performance cores (`models.cpu_affinity: performance`,
  read from `/sys/devices/cpu_core/cpus`). On the tested Meteor Lake CPU, inference
  on E-cores / LP E-cores is 2-3 times slower.
- Serializes camera access with a lock: only one scan at a time.

### Socket protocol

Socket: `/run/irface/irface.sock` (mode 0666; permissions are checked per command
from the peer credentials, `SO_PEERCRED`).

| Command | Who | What |
|---|---|---|
| `auth` | root only (PAM) | Runs a scan. Streams `{"event": ...}` lines and ends with `{"ok": bool, "reason": str}` |
| `status` | any user, own account | Enrolled or not, number of samples, threshold and its allowed range |
| `get` | any user, own account | Own embeddings (used by the app's live test) |
| `save` | own account + **password** | Store new samples (replace or append) |
| `remove` | own account + **password** | Delete the face |
| `set_threshold` | own account + **password** | Change `auth.match_threshold`, applied at once and written to the config |
| `watch` | any user, own account | Receive the popup config, then the scan events of your own user |

Passwords are checked with PyPAM against the `irface-enroll` service, which only
contains `pam_unix`. The face can never authorize a face change.

### Camera pipeline (`irface/camera.py`)

1. **Emitter on.** Before each stream start, a `UVC_SET_CUR` query is sent to the
   extension unit (`emitter.unit`, `emitter.selector`, `emitter.value`). This must
   be repeated at every open: when the stream stops, the camera turns the LED off
   even if the control still reads "on".
2. **Metadata first.** The UVC metadata node of the same USB device (found through
   sysfs, format `UVCM`) is opened and started *before* the video node, so the very
   first video frame already has its metadata.
3. **Video.** The video node is opened in non-blocking mode, the format and frame
   rate are set with `VIDIOC_S_FMT` / `VIDIOC_S_PARM`, and a small number of
   buffers is mapped with `mmap`. This raw reader delivers the first frame in about
   0.2 s, about a third of the time OpenCV needs.
4. **Lit frames only.** In alternating mode every other frame is dark. For each
   video frame, the reader looks up the metadata buffer with the same V4L2
   sequence number and parses the UVC payload header: it skips PTS and SCR
   according to `bmHeaderInfo`, then walks the Microsoft metadata items
   (`KSCAMERA_METADATA_ITEMHEADER`). Item id 6 is `FrameIllumination`; bit 0 of its
   flags means "illuminated". uvcvideo reports a wrong `bytesused` for these
   buffers (13 on the tested camera), so the parser does not trust it: it walks the
   headers and zeroes what it has read, because the buffers are reused.
5. **Fallback.** Without a metadata node, a frame is taken as dark if its mean
   brightness is below `camera.dark_frame_max_mean`. This only works in the dark.

### Recognition (`irface/engine.py`, `irface/core.py`)

1. SCRFD (`det_10g.onnx`) finds faces and 5 landmarks (eyes, nose, mouth corners).
   The largest face is used.
2. Quality gates: minimum face size and detection score, then the IR liveness
   check (minimum brightness and contrast of the face area).
3. The face is aligned to the standard 112x112 ArcFace template with a similarity
   transform, and ArcFace R50 (`w600k_r50.onnx`) produces a normalized
   512-dimensional embedding.
4. Score = mean cosine similarity of the `top_k` most similar enrolled samples.
5. Unlock when `frames_required` frames (not necessarily consecutive) are at or
   above `match_threshold`, within `timeout_s`. If no face at all is seen within
   `no_face_timeout_s`, the scan stops early so the password prompt appears quickly.

Before a scan, a pre-check skips the face (and tells the extension why) when: the
service is not enabled, the request is remote, no face is enrolled, it is the first
login after boot, the camera is missing, or the privacy shutter is closed.

### PAM integration

- **`pam/irface`** is a `pam-auth-update` profile (disabled by default):

  ```text
  [success=1 default=ignore]   pam_succeed_if.so service in gdm-password quiet
  [success=end default=ignore] pam_exec.so quiet stdout /usr/local/lib/irface/irface-pam
  ```

  `gdm-password` skips the face line, so the lock screen password stays pure
  password. For every other service, success ends the auth stack and any failure
  is ignored, so `pam_unix` asks for the password as usual.
- **`bin/irface-pam`** is run by `pam_exec`. It is small on purpose (no numpy or
  OpenCV), connects to the socket, forwards events as optional PAM messages and
  exits 0 only on success. It sets `PR_SET_PDEATHSIG`, so if GDM ends the
  conversation (you typed the password) it exits at once, the daemon sees the
  socket close and turns the camera off.
- **`pam/gdm-irface`** is a separate GDM service used only by the GNOME Shell
  extension on the lock screen.
- **`pam/irface-enroll`** is a password-only service used to authorize changes.

### GNOME Shell extension (`shell/irface@cicciovillari.github.io/extension.js`)

- **Watcher.** Connects to the socket with the `watch` command and receives scan
  events for the current user, including normalized face landmarks.
- **Popup.** A pill that grows from the top edge under the camera with a spring,
  shows a scanner with the live landmarks, and closes after the result. All sizes,
  colors and timings come from `ui.popup` in the config.
- **Lock screen.** The extension patches `ShellUserVerifier` so that `gdm-irface`
  runs as a *background service* next to `gdm-password`, the same way GNOME runs
  the fingerprint service. Messages and failures of `gdm-irface` are kept away from
  the password prompt. It also patches `UnlockDialog`:
  - the scan starts on mouse movement, on resume from suspend, or with the
    **Retry** button, never on a key press;
  - the first key press or click opens the password prompt exactly as in GNOME
    (optionally the face keeps scanning while you type, `ui.lock.face_while_typing`);
  - a badge under the clock shows the state (ready, scanning, failed + Retry,
    skipped with a reason such as "Camera shutter is closed").
- **Focus fix.** To run the background service, GNOME's auth prompt is created
  behind the clock. That hidden prompt used to take keyboard focus, so typed keys
  went into an invisible password field and the prompt never opened. The extension
  now gives focus back to the unlock dialog while the clock is shown, so the first
  key press opens the password prompt as in stock GNOME.
- **Smooth unlock.** On unlock, GNOME re-enables all extensions while the lock
  screen slides away, which froze the shell for about 1.5 s. With
  `ui.unlock.stagger_extensions`, the extension waits for the lock screen to go
  away and enables one extension per frame. On any error it falls back to the
  normal GNOME behavior.
- **Diagnostics.** `ui.lock.trace: true` logs verifier, prompt and focus events to
  the journal (lengths only, never the typed text). `ui.popup.debug_dbus: true`
  exports a test D-Bus interface used to take screenshots without a camera.

### Face Unlock app (`app/`)

GTK4 + libadwaita. A vision thread loads its own copy of the models and opens the
camera only while the window is active and a page needs it (it releases the camera
on focus loss, so it never blocks an unlock). Pages:

- **Overview:** state, sample count, threshold, where face unlock works.
- **Enrollment:** a ring of pose groups (center, left, up-left, ...) fills as you
  turn your head; head pose is estimated from the 5 landmarks. The most diverse
  samples are kept and sent to the daemon after a password prompt.
- **Test:** live score with a draggable threshold, a suggested threshold computed
  from a low percentile of your recent scores, and an Apply button (password).

## Files on the system

| Path | Content |
|---|---|
| `/usr/local/lib/irface/` | daemon package, `irfaced`, `irface-pam`, app |
| `/usr/local/bin/irface`, `irface-app`, `face-unlock` | CLI and app launchers |
| `/usr/local/share/irface/models/` | ONNX models |
| `/etc/irface/config.yaml` | configuration |
| `/var/lib/irface/faces/` | enrolled embeddings (root, 0700) |
| `/var/log/irface/scores.log` | score history (root, 0700 directory) |
| `/run/irface/irface.sock` | daemon socket |
| `/usr/share/pam-configs/irface`, `/etc/pam.d/gdm-irface`, `/etc/pam.d/irface-enroll` | PAM |
| `/usr/share/gnome-shell/extensions/irface@cicciovillari.github.io/` | GNOME Shell extension |
