"""Tiny client for an Edge Impulse .eim model (no extra libraries needed).

A .eim file is a program: we start it with a socket path, then send it JSON
messages over that socket ("hello" once, then "classify" with the features).
"""

import json
import os
import socket
import subprocess
import tempfile
import threading
import time


class EimModel:
    def __init__(self, path):
        os.chmod(path, 0o755)
        self.sock_path = os.path.join(tempfile.mkdtemp(), "eim.sock")
        self.proc = subprocess.Popen([path, self.sock_path],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):  # wait up to 10 s for the socket to appear
            if os.path.exists(self.sock_path):
                break
            time.sleep(0.1)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.sock_path)
        self.sock.settimeout(5)
        self._id = 0
        self._lock = threading.Lock()  # one request at a time on the socket
        info = self._send({"hello": 1})
        params = info.get("model_parameters", {})
        self.labels = params.get("labels", [])
        self.n_features = params.get("input_features_count")
        self.info = info

    def _send(self, msg):
        with self._lock:
            return self._send_locked(msg)

    def _send_locked(self, msg):
        self._id += 1
        msg["id"] = self._id
        self.sock.sendall(json.dumps(msg).encode())
        buf = b""
        while True:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("model closed the connection")
            buf += chunk
            try:
                resp = json.loads(buf.rstrip(b"\x00").decode())
            except ValueError:
                continue
            if not resp.get("success", True):
                raise RuntimeError(resp.get("error", "model error"))
            return resp

    def classify(self, features):
        """Returns {label: probability}."""
        resp = self._send({"classify": [float(f) for f in features]})
        return resp["result"]["classification"]

    def close(self):
        try:
            self.sock.close()
        finally:
            self.proc.terminate()
