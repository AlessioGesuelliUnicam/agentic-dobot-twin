"""Reads the alarms of the arm (GetAlarmsState, ID 20) and, with --reset, clears them (ClearAllAlarmsState, ID 21).
Indices and names: Dobot Magician ALARM Description V1.0.1. Stop the bridge first (the port is exclusive).

    python bridge/read_alarms.py
    python bridge/read_alarms.py --reset
"""
import argparse
import glob
import sys

import serial

import dobot_protocol as P

NAMES = {0x00: "reset", 0x11: "planning: inverse resolve singularity", 0x12: "planning: inverse resolve limitation",
         0x20: "motion: inverse resolve singularity", 0x21: "motion: inverse resolve calculation",
         0x22: "motion: inverse resolve limitation",
         0x40: "J1 positive limitation", 0x41: "J1 negative limitation", 0x42: "J2 positive limitation",
         0x43: "J2 negative limitation", 0x44: "J3 positive limitation", 0x45: "J3 negative limitation",
         0x46: "J4 positive limitation", 0x47: "J4 negative limitation",
         0x48: "parallelogram positive limitation", 0x49: "parallelogram negative limitation",
         0x50: "J1 lost step", 0x51: "J2 lost step", 0x52: "J3 lost step", 0x53: "J4 lost step"}


def alarms(ser):
    ser.reset_input_buffer()
    ser.write(P.packet(20))
    b = P.read_packet(ser, 20)
    return None if b is None else [k * 8 + i for k, byte in enumerate(b) for i in range(8) if byte >> i & 1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="clears the alarms after reading them")
    ap.add_argument("--port")
    a = ap.parse_args()
    port = a.port or (sorted(glob.glob("/dev/cu.usbserial*")) or [None])[0]
    if not port:
        sys.exit("arm not found: ls /dev/cu.*")
    ser = serial.Serial(port, 115200, bytesize=8, parity="N", stopbits=1, timeout=1, exclusive=True)
    print("Pose:", P.get_pose(ser))
    idx = alarms(ser)
    print("Alarms:", "none" if not idx else ", ".join(f"0x{i:02x} {NAMES.get(i, '(see ALARM Description)')}" for i in idx))
    if a.reset:
        print("Cleared:", P.command(ser, 21), "· alarms now:", alarms(ser) or "none")
    ser.close()


if __name__ == "__main__":
    main()
