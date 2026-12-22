"""Service on the Mac that starts and stops the bridge for the chat.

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
        """Prepare an empty service: no bridge process yet.

        popen is the function that starts a process (subprocess.Popen); the tests pass a fake one.
        self.lines keeps the last 40 lines printed by the bridge, and self.lock makes sure that two
        requests do not start or stop the bridge at the same time.
        """
        self.popen = popen
        self.proc = None
        self.device = None
        self.started = None
        self.started_at = None
        self.lines = collections.deque(maxlen=40)
        self.lock = threading.Lock()

    def running(self):
        """True while the bridge process exists and has not ended (poll() returns None while a process is
        still running).
        """
        return self.proc is not None and self.proc.poll() is None

    def command(self, device):
        """The command line that starts the bridge for one device, with the commands of the chat enabled.

        sys.executable is the Python of the current .venv, and -u makes the output unbuffered, so that
        every line printed by the bridge arrives here at once.
        """
        return [sys.executable, "-u", os.path.join(ROOT, "bridge", "dobot_bridge.py"), "--device", device, "--commands"]

    def start(self, device):
        """Start the bridge for a device, if it is not already running. Returns (HTTP code, JSON body).

        Steps: check the device name (not empty, not too long, no line breaks); if the bridge is
        already on for the same device, do nothing; if it is on for another device, refuse (409);
        otherwise start the process, remember the device and the time, and start a thread that reads
        what the bridge prints.
        """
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
        """Read the output of the bridge line by line, in a separate thread, until the process ends.

        Every line is kept in self.lines (shown by /status) and appended, with the time, to
        results/bridge_log.txt.
        """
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
        """Stop the bridge, gently first and then by force. Returns (HTTP code, JSON body).

        First Ctrl+C (SIGINT), so that the bridge can close the serial port; then it waits 5 s; if the
        process is still alive it sends SIGTERM and waits 3 s, and as a last resort SIGKILL. Stopping
        the bridge does not stop a movement already sent to the arm: that is the Stop of the chat.
        """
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
        """The state of the bridge for GET /status: on or off, device, start time, process id, exit code
        when it has ended, the last 8 lines printed, and whether it should be restarted because its
        code changed.
        """
        on = self.running()
        code = None if self.proc is None or on else self.proc.poll()
        return {"on": on, "device": self.device, "started": self.started,
                "pid": self.proc.pid if self.proc is not None else None, "exit_code": code,
                "lines": list(self.lines)[-8:], "needs_restart": on and self.code_changed()}

    def code_changed(self):
        """True if a file of the bridge changed after the bridge started (it still runs the old code)."""
        if not self.started_at:
            return False
        try:
            newest = max(os.path.getmtime(os.path.join(ROOT, "bridge", f))
                         for f in ("dobot_bridge.py", "station.py", "dobot_protocol.py"))
        except OSError:
            return False
        return newest > self.started_at


def make_handler(bridge, token):
    """Build the class that answers the HTTP requests, bound to one Bridge and one token.

    The class is defined inside the function so that its methods can use bridge and token without global
    variables.
    """
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body):
            """Send an HTTP answer: status code, JSON headers and the body converted to JSON bytes."""
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorised(self):
            """True if the request carries the right token in the X-Token header; otherwise answer
            403 and return False.

            hmac.compare_digest compares the two strings in constant time, so the time taken does
            not reveal how much of a wrong token was right.
            """
            if hmac.compare_digest(self.headers.get("X-Token", ""), token):
                return True
            self._send(403, {"ok": False, "message": "missing or wrong token"})
            return False

        def do_GET(self):
            """Answer GET requests: / without token (only to see that the service is on), /status
            with the token, anything else 404.
            """
            if self.path == "/":
                return self._send(200, {"service": "bridge_service"})
            if not self._authorised():
                return None
            if self.path == "/status":
                return self._send(200, bridge.status())
            return self._send(404, {"ok": False, "message": "not found"})

        def do_POST(self):
            """Answer POST requests, all with the token: /start with {"device": ...} starts the
            bridge, /stop stops it, anything else 404. The body is read as JSON; invalid JSON is
            refused with 400.
            """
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
            """Print one short line per request (time, method, path, status) instead of the default
            log of the HTTP server.
            """
            print(f"{time.strftime('%H:%M:%S')} {self.command} {self.path} {args[1] if len(args) > 1 else ''}", flush=True)
    return Handler


def write_token():
    """Create a new random token and write it to .bridge_token, readable only by the user (permissions 600).
    Returns the token.

    The chat reads this file to call the service; a web page open in the browser cannot read it.
    """
    token = secrets.token_hex(24)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return token


def main():
    """Start the service on 127.0.0.1 (only reachable from this computer) and serve requests until Ctrl+C; at
    the end, stop the bridge if it is still running.
    """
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
