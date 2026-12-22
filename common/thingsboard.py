"""Shared helpers: login to ThingsBoard and the access token of a device."""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import os
import sys

import httpx

TB_URL = os.environ.get("TB_URL", "http://localhost:8080")
USER = os.environ.get("TB_USER", "tenant@thingsboard.org")
PASS = os.environ.get("TB_PASS", "tenant")


def client():
    """Log in to ThingsBoard with the user of .env and return an HTTP client that sends the login token with
    every request. Stops with a clear message if ThingsBoard is off or the login fails.
    """
    c = httpx.Client(base_url=TB_URL, timeout=20, trust_env=False)
    try:
        r = c.post("/api/auth/login", json={"username": USER, "password": PASS})
    except httpx.ConnectError:
        sys.exit(f"ThingsBoard does not answer on {TB_URL}: is it on? Open Docker Desktop and, in kit_dobot, "
                 "run `docker compose start`; wait 1-2 minutes for the login page to open.")
    if r.status_code != 200:
        sys.exit(f"Login failed ({r.status_code}): {r.text[:300]}\n"
                 "Is ThingsBoard on? Were the demo data loaded (LOAD_DEMO=true)?")
    c.headers["X-Authorization"] = f"Bearer {r.json()['token']}"
    return c


def check(r, what):
    """Check the answer of a request: stop with the error if the status is 300 or more, otherwise return the
    JSON body (or None if the body is empty). what says in the message which operation failed.
    """
    if r.status_code >= 300:
        sys.exit(f"{what}: error {r.status_code}\n{r.text[:2000]}")
    return r.json() if r.text else None


def access_token(c, dev_id):
    """Return the access token of a device: the 'password' with which the bridge sends telemetry over MQTT as
    that device.
    """
    return check(c.get(f"/api/device/{dev_id}/credentials"), "Credentials of the device")["credentialsId"]
