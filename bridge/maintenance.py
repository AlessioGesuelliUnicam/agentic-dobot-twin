"""Grips of the gripper since the last maintenance (laboratory: the maintenance scenario of the use case).

The bridge counts every closing of the gripper that it sees in the state it reads from the arm (open -> closed), whatever
closed it (the station, a sequence, the Close button), and keeps the count in bridge/maintenance_<device>.json, so that it
survives a restart of the bridge. The DT receives it as the telemetry key gripper_grips (and maintenance_last, the time
of the last maintenance), only when it changes. The operator records a maintenance from the chat (with confirmation):
the count goes back to 0.
"""
import json
import os
import re
import threading
import time

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "maintenance.json")


def file_for(device):
    """One file per device: two arms do not share the count of the grips."""
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(device or "")).strip("_").lower() or "device"
    return os.path.join(os.path.dirname(FILE), f"maintenance_{slug}.json")


class Counter:
    def __init__(self, path=FILE):
        """Load the counter of the grips from its file, or start from zero if the file does not exist or
        is not valid.

        self.closed is the last state of the gripper seen; it starts unknown, so the first reading is
        only remembered and counts no grip. self.changed says that the values must be sent to
        ThingsBoard.
        """
        self.path, self.lock = path, threading.Lock()
        try:
            d = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        self.grips = int(d.get("grips") or 0)
        self.last_maintenance = d.get("last_maintenance")
        self.closed = None            # the last state seen: the first reading counts nothing
        self.changed = True           # sent once at the start of the bridge

    def _save(self):
        """Write the counter to its file safely: first to a temporary file, then replace the old one in a
        single step (os.replace), so that a crash in the middle never leaves a half-written file.
        """
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"grips": self.grips, "last_maintenance": self.last_maintenance}, f)
        os.replace(tmp, self.path)

    def seen(self, closed):
        """The state of the gripper read now: a passage open -> closed is one grip."""
        with self.lock:
            if closed and self.closed is False:
                self.grips += 1
                self.changed = True
                self._save()
            self.closed = bool(closed)

    def reset(self):
        """Record a maintenance: the grips go back to 0 and the time of the maintenance is saved. Returns
        how many grips there were before.
        """
        with self.lock:
            before = self.grips
            self.grips, self.last_maintenance, self.changed = 0, time.strftime("%Y-%m-%d %H:%M:%S"), True
            self._save()
            return before

    def telemetry(self):
        """The values to send to ThingsBoard, only when they changed since the last time:
        {"gripper_grips": n, "maintenance_last": time}. Returns an empty dict when nothing changed, so
        the bridge does not send the same values every second.
        """
        with self.lock:
            if not self.changed:
                return {}
            self.changed = False
            out = {"gripper_grips": self.grips}
            if self.last_maintenance:
                out["maintenance_last"] = self.last_maintenance
            return out
