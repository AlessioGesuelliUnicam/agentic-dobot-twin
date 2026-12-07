"""Shared helpers: login to ThingsBoard and find or create the device of the Dobot."""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import os
import sys

import httpx

TB_URL = os.environ.get("TB_URL", "http://localhost:8080")
USER = os.environ.get("TB_USER", "tenant@thingsboard.org")
PASS = os.environ.get("TB_PASS", "tenant")
DEVICE = "Dobot Magician"      # device name
PROFILE = "Dobot Magician"     # device profile (ThingsBoard creates it from the device type)

# fields read from the arm with GetPose (Dobot Communication Protocol V1.1.5, command 10):
# x, y, z, r in mm/degrees and the angles of the 4 joints in degrees
POSE_KEYS = ["x", "y", "z", "r", "j1", "j2", "j3", "j4"]


def client():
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
    if r.status_code >= 300:
        sys.exit(f"{what}: error {r.status_code}\n{r.text[:2000]}")
    return r.json() if r.text else None


def get_or_create_device(c):
    r = c.get("/api/tenant/devices", params={"deviceName": DEVICE})
    if r.status_code == 200 and r.text:
        return r.json()
    return check(c.post("/api/device", json={"name": DEVICE, "type": PROFILE,
                                             "label": "Dobot Magician, OMiLAB@UNICAM"}),
                 "Creation of the device")


def access_token(c, dev_id):
    return check(c.get(f"/api/device/{dev_id}/credentials"), "Credentials of the device")["credentialsId"]


def profile_id(c):
    page = check(c.get("/api/deviceProfileInfos", params={"pageSize": 100, "page": 0, "textSearch": PROFILE}),
                 "Search for the profile")
    for p in page["data"]:
        if p["name"] == PROFILE:
            return p["id"]["id"]
    sys.exit(f"Profile '{PROFILE}' not found: create the device first (bridge/dobot_bridge.py --create-from, or the building agent)")
