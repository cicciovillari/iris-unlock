# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/).

## 0.1.0 - 2026-12-06

Initial public release.

### Added

- `irfaced` daemon (systemd, root) that keeps the InsightFace SCRFD detector and
  ArcFace R50 recognizer in memory and answers on a Unix socket with per-command
  permissions.
- Raw V4L2 `mmap` IR camera reader (first frame in about 0.2 s).
- IR emitter control through the UVC extension unit (alternating mode), set at
  every camera open.
- Selection of illuminated frames from the Microsoft `FrameIllumination` UVC
  metadata, matched to video frames by V4L2 sequence number, with a parser that
  does not trust the `bytesused` value reported by uvcvideo.
- Inference pinned to the CPU performance cores on hybrid Intel CPUs.
- PAM integration: `pam-auth-update` profile for `sudo`, `su`, polkit and console
  login, and a separate `gdm-irface` service for the GNOME lock screen.
- GNOME Shell 50 extension: face authentication in parallel with the password on
  the lock screen, lock screen badge with a Retry button, animated popup under the
  camera, staggered re-enabling of extensions after unlock.
- `irface` CLI: `enroll`, `add`, `test`, `remove`, `list`, `snap`.
- "Face Unlock" GTK4 / libadwaita app: guided head-pose enrollment, live test with
  adjustable and suggested threshold, face deletion. Saving, deleting and changing
  the threshold require the account password.
- Password required at the first login after boot (GNOME keyring), no face for
  remote logins, privacy shutter detection.
- `scripts/download-models.sh` with pinned SHA-256 checksums.

### Fixed

- On the lock screen, the hidden authentication prompt prepared for the face scan
  stole keyboard focus, so typed keys went into an invisible field. Focus now goes
  back to the unlock dialog while the clock is shown, and the first key press opens
  the password prompt as in stock GNOME.

