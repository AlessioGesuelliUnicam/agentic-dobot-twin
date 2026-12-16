"""Shared setup of the tests: the folders of kit_dobot on the path, the five Dobot documents, a fake ThingsBoard.

The tests check only the deterministic code, the part that decides what is accepted: no LLM, no ThingsBoard, no arm.
Run from kit_dobot:   python -m pytest tests -q
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]

import documents as D  # noqa: E402


@pytest.fixture(scope="session")
def pages():
    """The pages of the five manufacturer documents used in phase 1 (manuals/*.json). The documents are not in the
    repository (they are the manufacturer's): without them the tests that read real pages are skipped."""
    docs = D.load_documents(os.path.join(ROOT, "manuals"))
    if not docs:
        pytest.skip("the Dobot documents are not in manuals/: put the PDFs there and run common/prepare_manuals.py")
    return docs


class FakeResponse:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data
        self.text = "" if data is None else "x"

    def json(self):
        return self._data


class FakeTB:
    """The few ThingsBoard calls of chat/actions.py, answered from a dict: attributes, last pose, alarms."""

    def __init__(self, attrs=None, pose=None, alarms=None):
        self.attrs, self.pose, self.alarms, self.posts = attrs or {}, pose or {}, alarms or [], []

    def get(self, path, params=None):
        if path == "/api/tenant/devices":
            return FakeResponse(200, {"id": {"id": "dev1"}, "name": params["deviceName"]})
        if path.endswith("/values/attributes/SERVER_SCOPE"):
            return FakeResponse(200, [{"key": k, "value": v} for k, v in self.attrs.items()])
        if path.endswith("/values/timeseries"):
            return FakeResponse(200, {k: [{"ts": ts, "value": None if v is None else str(v)}] for k, (ts, v) in self.pose.items()})
        if path.startswith("/api/alarm/DEVICE/"):
            return FakeResponse(200, {"data": self.alarms})
        return FakeResponse(404)

    def post(self, path, json=None, timeout=None):
        self.posts.append((path, json))
        if path.startswith("/api/rpc/twoway/"):
            return FakeResponse(200, {"ok": True, "message": "done"})
        return FakeResponse(200, {})
