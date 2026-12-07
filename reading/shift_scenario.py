"""The simulated work shift of the questions (phase 2): 30 minutes of SYNTHETIC poses of the Dobot, the same every time.

The shift goes from 10:00:00 to 10:30:00 of a given day, one pose every 5 seconds (361 poses). It is
built so that the DT built by the LLM in phase 1 (limits from the User Guide p. 23, alarms at 10 degrees
from the limits) has something to say:
  - j1 dips to about -85 degrees around 10:08 (alarm "j1 near minimum", threshold -80, then clears);
  - j2 peaks at 82 degrees at 10:15 (alarm "j2 near maximum", threshold 75, then clears);
  - j2 rises again in the last minutes and ends at about 78 degrees (the same alarm is active at the end);
  - j3 stays between 20 and 50 degrees (no alarm);
  - j4 swings between -60 and 60 degrees (no documented limit: the documents disagree).
x, y, z, r are placeholders that move with the joints, NOT the kinematics of the Dobot.

The answers to the questions are computed from these same values, so they do not depend on what an LLM says.
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Rome")
KEYS = ["x", "y", "z", "r", "j1", "j2", "j3", "j4"]
STEP_S = 5
DURATION_S = 30 * 60


def pose(t):
    """Pose at second t of the shift (0-1800)."""
    j1 = 30 * math.sin(2 * math.pi * t / 900) - 78.75 * math.exp(-((t - 480) / 45) ** 2)
    j2 = 45 + 37 * math.exp(-((t - 900) / 40) ** 2) + 33 / (1 + math.exp(-(t - 1650) / 30))
    j3 = 35 + 15 * math.sin(2 * math.pi * t / 700)
    j4 = 60 * math.sin(2 * math.pi * t / 500)
    reach = 200 + 60 * math.sin(math.radians(j2))
    x = reach * math.cos(math.radians(j1))
    y = reach * math.sin(math.radians(j1))
    z = 40 - 1.2 * (j3 - 30)
    r = j1 + j4
    return {k: round(v, 2) + 0.0 for k, v in zip(KEYS, (x, y, z, r, j1, j2, j3, j4))}


def start_of_shift(day):
    """10:00:00 Italian time of `day` (a date)."""
    return datetime(day.year, day.month, day.day, 10, 0, 0, tzinfo=TZ)


def shift(day):
    """[(ts_ms, pose)] for the whole shift of `day`."""
    t0 = start_of_shift(day)
    out = []
    for t in range(0, DURATION_S + 1, STEP_S):
        ts = int((t0 + timedelta(seconds=t)).timestamp() * 1000)
        out.append((ts, pose(t)))
    return out
