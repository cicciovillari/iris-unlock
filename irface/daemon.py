"""Daemon: keeps the models in memory and answers on a Unix socket.

Commands (one JSON line per request):
  auth    root only (PAM module): face scan; replies with {"event": ...} lines
          in real time and finally {"ok": bool, "reason": str}
  status  state of your own face enrollment
  get     your own samples (for the test page in the app)
  save    save your own samples: requires the PASSWORD (never the face)
  remove  delete your own face: requires the password
  set_threshold  change the recognition threshold ("value"): requires the
          password; applied at once and saved in the config file
  watch   keep listening: receives {"config": ui.popup} and then the scan
          events of your own user (for the GNOME Shell animation)
A non-root user can only act on their own account; root on any account.
"""
import json
import os
import pwd
import re
import select
import socket
import socketserver
import sys
import threading

import numpy as np

from .core import CONFIG_PATH, Authenticator, Store, load_config
from .engine import Engine

PEERCRED_UID_SLICE = slice(4, 8)   # struct ucred { pid; uid; gid }
PEERCRED_SIZE = 12
# reply reason for a wrong password (the app checks for this exact string)
WRONG_PASSWORD = "wrong password"


def log(msg):
    print(msg, flush=True)


def check_password(service, user, password):
    """Check the password with a PAM stack that only contains pam_unix."""
    import PAM

    def conv(_auth, queries, _data):
        out = []
        for _q, kind in queries:
            out.append((password, 0) if kind == PAM.PAM_PROMPT_ECHO_OFF else ("", 0))
        return out

    p = PAM.pam()
    p.start(service)
    p.set_item(PAM.PAM_USER, user)
    p.set_item(PAM.PAM_CONV, conv)
    try:
        p.authenticate()
        p.acct_mgmt()
        return True
    except PAM.error:
        return False


class Handler(socketserver.StreamRequestHandler):
    def send(self, obj):
        self.wfile.write((json.dumps(obj) + "\n").encode())
        self.wfile.flush()

    def handle(self):
        creds = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEERCRED_SIZE)
        uid = int.from_bytes(creds[PEERCRED_UID_SLICE], sys.byteorder)
        try:
            req = json.loads(self.rfile.readline())
        except ValueError:
            return
        cmd = req.get("cmd", "auth")
        try:
            me = pwd.getpwuid(uid).pw_name
        except KeyError:
            return
        user = str(req.get("user", me)) if uid == 0 else me
        srv = self.server
        try:
            if cmd == "auth":
                if uid != 0:
                    return self.send({"ok": False, "reason": "root only"})
                self.auth(user, req)
            elif cmd == "status":
                e = srv.store.load(user)
                a = srv.cfg["auth"]
                self.send({"user": user, "enrolled": e is not None,
                           "samples": 0 if e is None else len(e),
                           "threshold": a["match_threshold"], "top_k": a["top_k"],
                           "threshold_min": a["threshold_min"],
                           "threshold_max": a["threshold_max"]})
            elif cmd == "get":
                e = srv.store.load(user)
                self.send({"embeddings": [] if e is None else e.tolist()})
            elif cmd == "set_threshold":
                self.set_threshold(user, uid, req)
            elif cmd in ("save", "remove"):
                self.modify(cmd, user, uid, req)
            elif cmd == "watch":
                self.watch(user)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def watch(self, user):
        srv = self.server
        self.send({"config": srv.cfg["ui"]["popup"]})
        w = (user, self)
        with srv.watch_lock:
            srv.watchers.append(w)
        try:
            while self.rfile.readline():   # until the client closes
                pass
        finally:
            with srv.watch_lock:
                srv.watchers.remove(w)

    def auth(self, user, req):
        srv = self.server
        service, rhost = str(req.get("service", "")), str(req.get("rhost", ""))
        popup = service in srv.cfg["ui"]["popup_services"]

        def notify(ev, **data):
            if popup:
                srv.broadcast(user, {"event": ev, "service": service, **data})
            if ev != "frame":   # send events to the PAM client, not frames
                self.send({"event": ev})

        def cancelled():
            # the PAM client closed (e.g. unlocked with the password)
            ready, _, _ = select.select([self.request], [], [], 0)
            return bool(ready) and self.request.recv(1, socket.MSG_PEEK) == b""

        with srv.cam_lock:
            if cancelled():
                return
            try:
                ok, why = srv.auth.authenticate(user, service, rhost, notify=notify,
                                                cancelled=cancelled)
            except BrokenPipeError:
                raise
            except Exception as e:  # the camera can disappear, etc.
                ok, why = False, f"error: {e}"
                self.send({"event": "fail:camera"})
        log(f"{user} [{service}]: {'OK' if ok else 'NO'} - {why}")
        self.send({"ok": ok, "reason": why})

    def password_ok(self, user, uid, req, what):
        if uid == 0:
            return True
        srv = self.server
        with srv.pw_lock:
            if check_password(srv.cfg["paths"]["enroll_pam_service"], user,
                              str(req.get("password", ""))):
                return True
        log(f"{user}: {what} refused, wrong password")
        self.send({"ok": False, "reason": WRONG_PASSWORD})
        return False

    def set_threshold(self, user, uid, req):
        srv = self.server
        a = srv.cfg["auth"]
        try:
            v = float(req["value"])
        except (KeyError, TypeError, ValueError):
            return self.send({"ok": False, "reason": "invalid value"})
        if not a["threshold_min"] <= v <= a["threshold_max"]:
            return self.send({"ok": False, "reason":
                              f"out of range {a['threshold_min']}-{a['threshold_max']}"})
        if not self.password_ok(user, uid, req, "threshold change"):
            return
        v = round(v, srv.cfg["auth"]["threshold_decimals"])
        path = srv.cfg_path
        text = open(path).read()
        new, n = re.subn(r"(?m)^(\s*match_threshold:\s*)[0-9.]+", rf"\g<1>{v}", text, count=1)
        if n != 1:
            return self.send({"ok": False, "reason": "match_threshold key not found"})
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write(new)
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
        os.replace(tmp, path)
        a["match_threshold"] = v
        log(f"{user}: threshold set to {v}")
        self.send({"ok": True, "threshold": v})

    def modify(self, cmd, user, uid, req):
        srv = self.server
        if not self.password_ok(user, uid, req, cmd):
            return
        if cmd == "remove":
            srv.store.remove(user)
            log(f"{user}: face deleted")
            return self.send({"ok": True})
        e = np.asarray(req.get("embeddings", []), dtype=np.float32)
        dim = srv.eng_dim
        if e.ndim != 2 or e.shape[1] != dim or not len(e) or not np.isfinite(e).all():
            return self.send({"ok": False, "reason": "invalid samples"})
        e /= np.linalg.norm(e, axis=1, keepdims=True)
        if req.get("append") and (old := srv.store.load(user)) is not None:
            e = np.vstack([old, e])
        e = e[-srv.cfg["enroll"]["max_samples"]:]
        srv.store.save(user, e)
        log(f"{user}: saved {len(e)} samples")
        self.send({"ok": True, "samples": len(e)})


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def broadcast(self, user, msg):
        with self.watch_lock:
            targets = [h for u, h in self.watchers if u == user]
        for h in targets:
            try:
                h.send(msg)
            except OSError:
                pass


def parse_cpus(text):
    cpus = set()
    for part in text.strip().split(","):
        a, _, b = part.partition("-")
        cpus.update(range(int(a), int(b or a) + 1))
    return cpus


def set_affinity(spec):
    if spec == "all":
        return
    if spec == "performance":
        try:
            spec = open("/sys/devices/cpu_core/cpus").read()
        except OSError:
            return  # not a hybrid CPU: nothing to do
    os.sched_setaffinity(0, parse_cpus(spec))


def main():
    cfg = load_config()
    set_affinity(cfg["models"]["cpu_affinity"])
    path = cfg["paths"]["socket"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        os.remove(path)
    eng = Engine(cfg)
    srv = Server(path, Handler)
    # anyone can connect: permissions are checked per command
    os.chmod(path, 0o666)
    srv.cfg = cfg
    srv.cfg_path = CONFIG_PATH
    srv.store = Store(cfg)
    srv.auth = Authenticator(cfg, eng)
    srv.eng_dim = eng.rec.dim
    srv.cam_lock = threading.Lock()
    srv.pw_lock = threading.Lock()
    srv.watch_lock = threading.Lock()
    srv.watchers = []
    log(f"irfaced ready on {path}, camera {srv.auth.device()}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
