"""Client for the irfaced socket: one JSON line per request."""
import json
import socket


class DaemonError(Exception):
    pass


class Client:
    def __init__(self, cfg):
        self.path = cfg["paths"]["socket"]
        self.timeout = cfg["app"]["daemon"]["timeout_s"]
        self.pw_timeout = cfg["app"]["daemon"]["password_timeout_s"]

    def _call(self, req, timeout):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(self.path)
                s.sendall((json.dumps(req) + "\n").encode())
                with s.makefile("rb") as f:
                    line = f.readline()
        except OSError as e:
            raise DaemonError("the irfaced service is not responding") from e
        if not line:
            raise DaemonError("the irfaced service closed the connection")
        try:
            return json.loads(line)
        except ValueError as e:
            raise DaemonError("invalid reply from the service") from e

    def status(self):
        return self._call({"cmd": "status"}, self.timeout)

    def embeddings(self):
        return self._call({"cmd": "get"}, self.timeout).get("embeddings", [])

    def save(self, password, embeddings, append):
        return self._call({"cmd": "save", "password": password,
                           "embeddings": [list(map(float, e)) for e in embeddings],
                           "append": bool(append)}, self.pw_timeout)

    def set_threshold(self, password, value):
        return self._call({"cmd": "set_threshold", "password": password, "value": float(value)},
                          self.pw_timeout)

    def remove(self, password):
        return self._call({"cmd": "remove", "password": password}, self.pw_timeout)
