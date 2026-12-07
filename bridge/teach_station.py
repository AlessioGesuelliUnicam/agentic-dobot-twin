"""Teaches the points of the pick-and-place station (1 Dec 2026): reads the pose of the arm and saves it by name
in bridge/station.json. Move the arm by hand (keep the unlock button on the forearm pressed, move, release), then
save the point. Close DobotLink and the bridge first (one program at a time on the serial port).

    python bridge/teach_station.py A_down     # gripper open around the object at A
    python bridge/teach_station.py A_up       # above A, high enough to carry the object
    python bridge/teach_station.py B_down     # where the object is left
    python bridge/teach_station.py B_up       # above B
    python bridge/teach_station.py --show   # prints the saved points
"""
import argparse
import glob
import json
import os
import sys
import time

import serial

import dobot_protocol as P

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "station.json")
NAMES = ("A_up", "A_down", "B_up", "B_down")


def load():
    try:
        with open(FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"points": {}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("name", nargs="?", choices=NAMES)
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--port")
    a = ap.parse_args()
    st = load()
    if a.show or not a.name:
        for n in NAMES:
            p = st["points"].get(n)
            print(f"{n:7s}", "not taught" if p is None else
                  f"j1={p['j1']} j2={p['j2']} j3={p['j3']} j4={p['j4']}  (x={p['x']} y={p['y']} z={p['z']})  {p['when']}")
        return
    port = a.port or (sorted(glob.glob("/dev/cu.usbserial*")) or [None])[0]
    if not port:
        sys.exit("arm not found: ls /dev/cu.*")
    ser = serial.Serial(port, 115200, bytesize=8, parity="N", stopbits=1, timeout=1, exclusive=True)
    pose = P.get_pose(ser)
    ser.close()
    if pose is None:
        sys.exit("no pose from the arm")
    pose["when"] = time.strftime("%Y-%m-%d %H:%M:%S")
    st["points"][a.name] = pose
    with open(FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2, ensure_ascii=False)
    print(f"Saved {a.name}: j1={pose['j1']} j2={pose['j2']} j3={pose['j3']} j4={pose['j4']} "
          f"(x={pose['x']} y={pose['y']} z={pose['z']})")


if __name__ == "__main__":
    main()
