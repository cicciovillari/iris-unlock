# Security policy

irface is an authentication component: it runs as root and is part of your PAM
stack. Please read this page before you rely on it.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private
vulnerability reporting instead: open the **Security** tab of this repository and
choose **Report a vulnerability**. Include the steps to reproduce, your hardware and
the irface version. You will get an answer as soon as possible; this is a personal
project, so please allow some time.

## What irface is, and what it is not

irface is a **convenience feature**. It saves you from typing your password many
times a day on your own laptop. It is **not** a certified biometric system and it
has not been tested by an independent lab. Do not use it to protect high-value
secrets, or where an attacker may have time and physical access to your laptop.

## Threat model

irface tries to resist:

- **Casual attempts by other people** who sit at your laptop. Strangers score far
  below the threshold on the tested hardware (0.04-0.11 versus 0.60).
- **Photos and videos on phone, tablet or laptop screens.** Screens emit almost no
  near-infrared light, so they look black to the IR camera. Faces that are too dark
  or have too little contrast in IR are rejected (`liveness.min_face_brightness`,
  `liveness.min_face_contrast`).
- **Remote attackers.** The face is never accepted when PAM reports a remote host
  (`auth.skip_remote`), so ssh always needs the password. The daemon cannot open
  network sockets (systemd `RestrictAddressFamilies=AF_UNIX`).
- **Local users without your password** who want to change your face data. The
  socket checks the caller's UID for every command: only root may run `auth`, and
  a normal user can only act on their own account. Saving or deleting a face and
  changing the threshold require the **account password**, checked through a
  password-only PAM service (`irface-enroll`). A face can never enroll a face.

irface does **not** protect against:

- **Good 3D masks, IR-printed photos or other targeted spoofing.** The IR liveness
  check is basic: it only checks brightness and contrast of the face in IR. There is
  no depth sensing and no certified presentation attack detection.
- **Twins and close relatives.** Face recognition models can confuse people who
  look very similar.
- **Someone forcing you to look at the laptop**, or using it while you sleep.
  Unlike a password, your face is always "available".
- **Root compromise.** Root can read the enrolled embeddings and replace the
  daemon. Nothing in irface helps once root is lost.

## Safety of the login path

- **The password always works.** On the lock screen, face authentication runs as a
  separate PAM service (`gdm-irface`) in parallel with `gdm-password`; the password
  conversation never waits for the face. For `sudo`, `su`, polkit and console login,
  the PAM profile uses `[success=end default=ignore]`, so any face failure,
  timeout, missing camera or daemon error falls through to the normal password
  prompt.
- **First login after boot needs the password** (`auth.password_on_first_login`),
  because the GNOME keyring can only be unlocked with it.
- **Privacy shutter.** With the shutter closed the camera sends no frames; irface
  detects this and skips straight to the password.
- **Remote sessions.** `auth.skip_remote` skips the face when PAM reports a remote
  host (`PAM_RHOST`). `sudo` run inside an SSH session usually has no
  `PAM_RHOST`, so it can still be accepted by the face of whoever sits in front
  of the camera. If you use `sudo` over SSH on this machine, keep that in mind
  or disable the `irface` profile for `sudo`.
- When you install or change PAM files, keep a root shell open until you have
  verified that `sudo` and the lock screen still work.

## Data stored

- **Face embeddings only, no images.** Each enrolled sample is a 512-number vector
  in `/var/lib/irface/faces/<user>.npz` (directory mode 0700, file mode 0600, root
  only). Embeddings are biometric data: treat them as sensitive.
- **Score log.** `/var/log/irface/scores.log` (root only) records time, user,
  service, result, best score and timing for each attempt, to help tune the
  threshold. Set `paths.score_log: ""` to disable it.
- **No network.** irface never sends anything anywhere. The models are downloaded
  once by `scripts/download-models.sh`, with pinned SHA-256 checksums.
- **The camera** is open only during a scan or while the app's enrollment / test
  page is active.

## Supported versions

Only the latest release receives fixes.
