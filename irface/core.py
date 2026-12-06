"""Config, face store and authentication logic."""
import json
import os
import re
import subprocess
import time

import numpy as np
import yaml

from .camera import Camera, find_device, privacy_closed
from .engine import face_stats, match

CONFIG_PATH = os.environ.get("IRFACE_CONFIG", "/etc/irface/config.yaml")
USER_RE = re.compile(r"^[a-z_][a-z0-9_.-]*\$?$")


def load_config(path=CONFIG_PATH):
    with open(path) as f:
        return yaml.safe_load(f)


class Store:
    def __init__(self, cfg):
        self.dir = cfg["paths"]["faces_dir"]

    def _path(self, user):
        if not USER_RE.match(user):
            raise ValueError(f"invalid user name: {user!r}")
        return os.path.join(self.dir, user + ".npz")

    def load(self, user):
        try:
            return np.load(self._path(user))["embeddings"]
        except (FileNotFoundError, ValueError):
            return None

    def save(self, user, embeddings):
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        tmp = self._path(user) + ".tmp.npz"
        np.savez(tmp, embeddings=embeddings.astype(np.float32))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self._path(user))

    def remove(self, user):
        try:
            os.remove(self._path(user))
            return True
        except FileNotFoundError:
            return False

    def users(self):
        if not os.path.isdir(self.dir):
            return []
        return sorted(f[:-4] for f in os.listdir(self.dir) if f.endswith(".npz"))


def _loginctl(*args):
    out = subprocess.run(["loginctl", *args], capture_output=True, text=True).stdout
    return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)


def has_graphical_session(user):
    """True if the user already has a graphical session (=> this is a screen
    unlock, not the first login)."""
    try:
        sessions = _loginctl("show-user", user, "-p", "Sessions").get("Sessions", "")
        for sid in sessions.split():
            p = _loginctl("show-session", sid, "-p", "Type", "-p", "Class")
            if p.get("Class") == "user" and p.get("Type") in ("wayland", "x11"):
                return True
    except OSError:
        pass
    return False


class Authenticator:
    def __init__(self, cfg, engine):
        self.cfg = cfg
        self.eng = engine
        self.store = Store(cfg)
        self.dev = None

    def device(self):
        if self.dev is None or not os.path.exists(self.dev):
            self.dev = find_device(self.cfg["camera"])
        return self.dev

    def log_score(self, rec):
        p = self.cfg["paths"]["score_log"]
        if not p:
            return
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a") as f:
            f.write(json.dumps(rec) + "\n")

    def precheck(self, user, service, rhost):
        """(code, reason) to skip face authentication, or None. The code is
        sent to the GNOME Shell extension (texts in ui.lock.texts.skip)."""
        a = self.cfg["auth"]
        if service not in a["services"]:
            return "service", "service not enabled"
        if a["skip_remote"] and rhost:
            return "remote", "remote login"
        if self.store.load(user) is None:
            return "noenroll", "no face enrolled"
        if (a["password_on_first_login"] and service in a["first_login_services"]
                and not has_graphical_session(user)):
            return "firstlogin", "first login: password required"
        dev = self.device()
        if dev is None:
            return "nocamera", "IR camera not found"
        if self.cfg["camera"]["respect_privacy_switch"] and privacy_closed(dev):
            return "privacy", "camera shutter closed"
        return None

    def timeouts(self, service):
        """(max scan time, wait for the first face) for the service [s]."""
        a = self.cfg["auth"]
        return ((a.get("service_timeout_s") or {}).get(service, a["timeout_s"]),
                (a.get("service_no_face_timeout_s") or {}).get(service, a["no_face_timeout_s"]))

    def authenticate(self, user, service="", rhost="", notify=None, cancelled=None):
        """Face scan. notify(event) receives, in real time:
        skip, start, face, ok, fail:noface, fail:nomatch, fail:camera.
        cancelled() true = the client went away (e.g. unlocked with the
        password): the camera is turned off at once."""
        notify = notify or (lambda ev, **kw: None)
        cancelled = cancelled or (lambda: False)
        t0 = time.monotonic()
        skip = self.precheck(user, service, rhost)
        if skip:
            notify("skip", reason=skip[0])
            return False, skip[1]
        a, lv = self.cfg["auth"], self.cfg["liveness"]
        emb = self.store.load(user)
        hits, best, frames, seen = 0, -1.0, 0, False
        result, reason, code = False, "timed out", "nomatch"
        timeout, no_face_timeout = self.timeouts(service)
        notify("start")
        with Camera(self.cfg["camera"], self.dev, self.cfg["emitter"]) as cam:
            while time.monotonic() - t0 < timeout:
                if cancelled():
                    reason, code = "cancelled", "cancel"
                    break
                img = cam.read()
                if img is None:
                    reason, code = "camera read failed", "camera"
                    break
                frames += 1
                faces = self.eng.det.detect(img)
                h, w = img.shape[:2]
                if not faces:
                    notify("frame", face=None, progress=hits / a["frames_required"])
                    if not seen and time.monotonic() - t0 > no_face_timeout:
                        reason, code = "no face", "noface"
                        break
                    continue
                f = faces[0]
                if not seen:
                    seen = True
                    notify("face")
                if f.size < a["min_face_px"] or f.score < a["min_det_score"]:
                    continue
                bright, contrast = face_stats(img, f)
                if bright < lv["min_face_brightness"] or contrast < lv["min_face_contrast"]:
                    continue
                s = match(emb, self.eng.rec.embed(img, f), a["top_k"])
                best = max(best, s)
                if s >= a["match_threshold"]:
                    hits += 1
                norm = [w, h] * 2
                notify("frame", face={"box": (f.box / norm).round(4).tolist(),
                                      "kps": (f.kps / [w, h]).round(4).tolist()},
                       score=round(s, 3), progress=hits / a["frames_required"])
                if s >= a["match_threshold"]:
                    if hits >= a["frames_required"]:
                        result, reason = True, "recognized"
                        break
        if not seen and code == "nomatch":
            code = "noface"
        notify("ok" if result else ("cancel" if code == "cancel" else f"fail:{code}"))
        dt = time.monotonic() - t0
        self.log_score({"t": time.time(), "user": user, "service": service, "ok": result,
                        "best": round(best, 4), "frames": frames, "dt": round(dt, 3),
                        "reason": reason})
        return result, f"{reason} (best score {best:.3f}, {frames} frames, {dt:.2f}s)"
