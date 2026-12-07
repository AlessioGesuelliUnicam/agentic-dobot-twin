"""Service on the Mac that starts and stops the bridge for the chat (1 Dec 2026).

The chat runs in Docker, and on macOS Docker does not see the USB ports: the bridge must run on the Mac. This small
HTTP service, started by start.sh, runs the bridge as a child process when the chat asks:
    python bridge/dobot_bridge.py --device "<active DT of the chat>" --commands

It listens only on 127.0.0.1:8766 (the chat in Docker reaches it at host.docker.internal). Every request except
GET / needs the header X-Token with the content of .bridge_token, a random token written here at start-up: a web
page open in the browser cannot read it, so it cannot start the bridge.

    GET  /          {"service": "bridge_service"}               (no token: only to see that it is on)
    GET  /status    {"on", "device", "started", "pid", "exit_code", "lines", "needs_restart"}
    POST /start     {"device": "<name>"}  starts the bridge with the commands of the chat
    POST /stop      stops the bridge (Ctrl+C, then terminate); it does not stop a movement: that is Stop
"""
import collections
import hmac
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN_FILE = os.path.join(ROOT, ".bridge_token")
LOG = os.path.join(ROOT, "results", "bridge_log.txt")
PORT = int(os.environ.get("BRIDGE_SERVICE_PORT", "8766"))


class Bridge:
    """The bridge as a child process; one at a time (the serial port is one)."""

    def __init__(self, popen=subprocess.Popen):
        self.popen = popen
        self.proc = None
        self.device = None
        self.started = None
        self.started_at = None
        self.lines = collections.deque(maxlen=40)
        self.lock = threading.Lock()

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def command(self, device):
        return [sys.executable, "-u", os.path.join(ROOT, "bridge", "dobot_bridge.py"), "--device", device, "--commands"]

    def start(self, device):
        device = device if isinstance(device, str) else ""
        device = device.strip()
        if not device or len(device) > 200 or any(c in device for c in "\r\n\0"):
            return 400, {"ok": False, "message": "invalid device name"}
        with self.lock:
            if self.running():
                if self.device == device:
                    return 200, {"ok": True, "message": f"the bridge is already on for «{device}»"}
                return 409, {"ok": False, "message": f"the bridge is on for «{self.device}»: stop it first"}
            self.lines.clear()
            self.proc = self.popen(self.command(device), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, bufsize=1, start_new_session=True)
            self.device, self.started = device, time.strftime("%Y-%m-%dT%H:%M:%S")
            self.started_at = time.time()
            threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        return 200, {"ok": True, "message": f"bridge started for «{device}» (with the commands of the chat)"}

    def _read(self, proc):
        out = getattr(proc, "stdout", None)
        if out is None:
            return
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            for line in out:
                line = line.rstrip()
                self.lines.append(line)
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
                f.flush()

    def stop(self):
        with self.lock:
            if not self.running():
                return 200, {"ok": True, "message": "the bridge was already off"}
            p = self.proc
            p.send_signal(signal.SIGINT)        # the bridge closes the port and prints the poses sent
            for sig, wait in ((None, 5), (signal.SIGTERM, 3), (signal.SIGKILL, 3)):
                if sig is not None:
                    p.send_signal(sig)
                try:
                    p.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
        return 200, {"ok": True, "message": "bridge stopped"}

    def status(self):
        on = self.running()
        code = None if self.proc is None or on else self.proc.poll()
        return {"on": on, "device": self.device, "started": self.started,
                "pid": self.proc.pid if self.proc is not None else None, "exit_code": code,
                "lines": list(self.lines)[-8:], "needs_restart": on and self.code_changed()}

    def code_changed(self):
        """1 Dec: True if a file of the bridge changed after the bridge started (it still runs the old code)."""
        if not self.started_at:
            return False
        try:
            newest = max(os.path.getmtime(os.path.join(ROOT, "bridge", f))
                         for f in ("dobot_bridge.py", "station.py", "dobot_protocol.py"))
        except OSError:
            return False
        return newest > self.started_at


def make_handler(bridge, token):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorised(self):
            if hmac.compare_digest(self.headers.get("X-Token", ""), token):
                return True
            self._send(403, {"ok": False, "message": "missing or wrong token"})
            return False

        def do_GET(self):
            if self.path == "/":
                return self._send(200, {"service": "bridge_service"})
            if not self._authorised():
                return None
            if self.path == "/status":
                return self._send(200, bridge.status())
            return self._send(404, {"ok": False, "message": "not found"})

        def do_POST(self):
            if not self._authorised():
                return None
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            except ValueError:
                return self._send(400, {"ok": False, "message": "invalid JSON"})
            if self.path == "/start":
                return self._send(*bridge.start(body.get("device") if isinstance(body, dict) else None))
            if self.path == "/stop":
                return self._send(*bridge.stop())
            return self._send(404, {"ok": False, "message": "not found"})

        def log_message(self, fmt, *args):  # one line per request on the terminal of start.sh, not the default
            print(f"{time.strftime('%H:%M:%S')} {self.command} {self.path} {args[1] if len(args) > 1 else ''}", flush=True)
    return Handler


def write_token():
    token = secrets.token_hex(24)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return token


def main():
    bridge = Bridge()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(bridge, write_token()))
    print(f"avvia_bridge on http://127.0.0.1:{PORT} (token in {TOKEN_FILE}); bridge output in {LOG}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        bridge.stop()
        server.server_close()


if __name__ == "__main__":
    main()
