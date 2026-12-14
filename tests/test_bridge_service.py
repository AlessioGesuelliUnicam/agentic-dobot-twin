"""The service that starts the bridge from the chat (bridge/bridge_service.py, 1 Dec 2026): it runs dobot_bridge.py
--commands on the device asked, one bridge at a time, and every request except GET / needs the token."""
import json
import signal
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import bridge_service as AB


class FakeProc:
    def __init__(self, cmd, **kw):
        self.cmd, self.kw, self.signals, self.code, self.pid, self.stdout = cmd, kw, [], None, 4242, None

    def poll(self):
        return self.code

    def send_signal(self, sig):
        self.signals.append(sig)
        if sig == signal.SIGINT:
            self.code = 0

    def wait(self, timeout=None):
        return self.code


@pytest.fixture
def bridge():
    made = []

    def popen(cmd, **kw):
        made.append(FakeProc(cmd, **kw))
        return made[-1]
    b = AB.Bridge(popen=popen)
    b.made = made
    return b


def test_the_bridge_starts_with_the_commands_on_the_device_asked(bridge):
    code, out = bridge.start("Dobot Magician (real arm)")
    cmd = bridge.made[0].cmd
    assert code == 200 and out["ok"]
    assert cmd[-3:] == ["--device", "Dobot Magician (real arm)", "--commands"] and cmd[2].endswith("dobot_bridge.py")
    assert bridge.status()["on"] and bridge.status()["device"] == "Dobot Magician (real arm)"


@pytest.mark.parametrize("name", ["", "   ", None, 12, "a\nb", "x" * 201])
def test_an_invalid_device_name_starts_nothing(bridge, name):
    code, _ = bridge.start(name)
    assert code == 400 and bridge.made == []


def test_one_bridge_at_a_time(bridge):
    bridge.start("A")
    assert bridge.start("A")[0] == 200 and len(bridge.made) == 1          # the same device: already on
    code, out = bridge.start("B")
    assert code == 409 and "stop it first" in out["message"] and len(bridge.made) == 1


def test_stop_sends_ctrl_c_first(bridge):
    bridge.start("A")
    assert bridge.stop()[0] == 200
    assert bridge.made[0].signals[0] == signal.SIGINT and not bridge.status()["on"]
    assert bridge.stop()[1]["message"] == "the bridge was already off"


@pytest.fixture
def server(bridge):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), AB.make_handler(bridge, "secret"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", bridge
    srv.shutdown()
    srv.server_close()


def call(base, path, body=None, token=None):
    req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST")
    if token:
        req.add_header("X-Token", token)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_without_the_token_nothing_starts(server):
    base, bridge = server
    assert call(base, "/")[0] == 200                                       # only "it is on"
    assert call(base, "/status")[0] == 403
    assert call(base, "/start", {"device": "A"})[0] == 403
    assert call(base, "/start", {"device": "A"}, token="wrong")[0] == 403
    assert bridge.made == []


def test_with_the_token_it_starts_and_stops(server):
    base, bridge = server
    code, out = call(base, "/start", {"device": "A"}, token="secret")
    assert code == 200 and bridge.made and call(base, "/status", token="secret")[1]["on"]
    assert call(base, "/stop", {}, token="secret")[0] == 200
    assert not call(base, "/status", token="secret")[1]["on"]



def test_the_status_says_when_the_bridge_runs_old_code(bridge, monkeypatch):
    bridge.start("A")
    monkeypatch.setattr(AB.os.path, "getmtime", lambda p: bridge.started_at + 10)
    assert bridge.status()["needs_restart"]
    monkeypatch.setattr(AB.os.path, "getmtime", lambda p: bridge.started_at - 10)
    assert not bridge.status()["needs_restart"]
