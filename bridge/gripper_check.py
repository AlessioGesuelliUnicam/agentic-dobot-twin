"""Laboratory test, 1 Dec 2026: the pneumatic gripper through the protocol, without DobotLab.

SetEndEffectorGripper (ID 63, Communication Protocol V1.1.5 p. 19, Table 63): isCtrlEnable (1 = air pump on),
isGripped (1 = close, 0 = open). GetEndEffectorGripper (same ID, read) gives the state. Close DobotLink and the
bridge first (one program at a time on the serial port).

    python bridge/gripper_check.py close       # pump on, gripper closed
    python bridge/gripper_check.py open        # pump on, gripper open
    python bridge/gripper_check.py off         # pump off (control disabled)
    python bridge/gripper_check.py state
"""
import argparse
import glob
import sys

import serial

import dobot_protocol as P

ID_GRIPPER = 63
SET = {"close": (1, 1), "open": (1, 0), "off": (0, 0)}


def state(ser):
    ser.reset_input_buffer()
    ser.write(P.packet(ID_GRIPPER))
    b = P.read_packet(ser, ID_GRIPPER)
    return None if b is None or len(b) < 2 else {"pump": bool(b[0]), "closed": bool(b[1])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["close", "open", "off", "state"])
    ap.add_argument("--port")
    a = ap.parse_args()
    port = a.port or (sorted(glob.glob("/dev/cu.usbserial*")) or [None])[0]
    if not port:
        sys.exit("arm not found: ls /dev/cu.*")
    ser = serial.Serial(port, 115200, bytesize=8, parity="N", stopbits=1, timeout=1, exclusive=True)
    print(f"Before: {state(ser)}")
    if a.action in SET:
        ok = P.command(ser, ID_GRIPPER, bytes(SET[a.action]))
        print(f"SetEndEffectorGripper {SET[a.action]}: answer from the arm: {ok}")
    print(f"After: {state(ser)}")
    ser.close()


if __name__ == "__main__":
    main()
