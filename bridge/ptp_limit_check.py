"""Diagnostic (used in the laboratory on 1 Dec 2026): does the firmware accept a point-to-point move (SetPTPCmd, MOVJ_ANGLE) of J4
beyond the planning limits of the ALARM Description V1.0.1 (p. 7, Table 3.4: J4 -90/90)?

Jogging J4 from DobotLab reached -150/150 with no alarm. The bridge refuses PTP moves of J4 beyond +-90 because of
Table 3.4; this script sends the PTP directly (without that check), only for J4, at 20% speed, and prints the
pose and the alarms (GetAlarmsState, ID 20; alarm indices of the ALARM Description) while it moves. At the end it
brings J4 back to the starting angle. Close DobotLink and the bridge first.

    python bridge/ptp_limit_check.py --angle 100
    python bridge/ptp_limit_check.py --angle -100
"""
import argparse
import glob
import sys
import time

import serial

import dobot_protocol as P

ID_ALARMS, ID_CLEAR_ALARMS = 20, 21
NAMES = {0x00: "reset", 0x12: "planning: inverse resolve limitation (target out of the limits)",
         0x22: "motion: inverse resolve limitation", 0x46: "J4 positive limitation", 0x47: "J4 negative limitation"}


def alarms(ser):
    ser.reset_input_buffer()
    ser.write(P.packet(ID_ALARMS))
    b = P.read_packet(ser, ID_ALARMS)
    if b is None:
        return None
    return [k * 8 + i for k, byte in enumerate(b) for i in range(8) if byte >> i & 1]


def show(idx):
    return ", ".join(f"0x{i:02x} {NAMES.get(i, '(see ALARM Description)')}" for i in idx) or "none"


def watch(ser, seconds):
    end, last = time.time() + seconds, None
    while time.time() < end:
        p, a = P.get_pose(ser), alarms(ser)
        line = f"  j4={p['j4'] if p else '?'}  alarms: {show(a) if a is not None else '?'}"
        if line != last:
            print(time.strftime("%H:%M:%S"), line, flush=True)
            last = line
        time.sleep(0.3)
    return P.get_pose(ser), alarms(ser)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--angle", type=float, required=True, help="target angle of J4 in degrees (|angle| <= 150)")
    ap.add_argument("--port", help="serial port (default: /dev/cu.usbserial*)")
    a = ap.parse_args()
    if abs(a.angle) > 150:
        sys.exit("J4 measured today: -150/150 when jogging. Not beyond.")
    port = a.port or (sorted(glob.glob("/dev/cu.usbserial*")) or [None])[0]
    if not port:
        sys.exit("arm not found: ls /dev/cu.*")
    ser = serial.Serial(port, 115200, bytesize=8, parity="N", stopbits=1, timeout=1, exclusive=True)
    print(f"Arm on {port}, firmware {P.get_version(ser)}.")
    P.command(ser, ID_CLEAR_ALARMS)
    start = P.get_pose(ser)
    if start is None:
        sys.exit("no pose from the arm")
    print(f"Start: j1={start['j1']} j2={start['j2']} j3={start['j3']} j4={start['j4']}; alarms: {show(alarms(ser) or [])}")
    print(f"PTP MOVJ_ANGLE: J4 -> {a.angle} (other joints where they are), 20% speed")
    ok = P.move_joints(ser, start["j1"], start["j2"], start["j3"], a.angle, speed=20)
    print(f"Command accepted by the arm: {ok}")
    end, al = watch(ser, 8)
    print(f"Result: j4={end['j4'] if end else '?'}; alarms: {show(al or [])}")
    P.stop(ser)
    P.command(ser, ID_CLEAR_ALARMS)
    if end and abs(end["j4"] - start["j4"]) > 0.5:
        print(f"Back to j4={start['j4']}...")
        P.move_joints(ser, start["j1"], start["j2"], start["j3"], start["j4"], speed=20)
        back, al = watch(ser, 8)
        print(f"Back: j4={back['j4'] if back else '?'}; alarms: {show(al or [])}")
    ser.close()


if __name__ == "__main__":
    main()
