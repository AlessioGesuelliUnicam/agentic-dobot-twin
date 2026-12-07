"""A fake Dobot Magician on a virtual serial port, to test dobot_bridge.py without the arm.

It answers GetDeviceVersion and GetPose as the protocol describes (dobot_protocol.py), with a pose
that moves slowly. Since 24 Nov it also obeys the commands the bridge sends with --commands (SetHOMECmd, SetPTPCmd in
MOVJ_ANGLE, SetQueuedCmdForceStopExec...; since 1 Dec also SetEndEffectorGripper): after the first command it stops the automatic movement and moves the
joints to the target at a speed that depends on SetPTPCommonParams (100% = 90 °/s), then stays there. Every 4 minutes it also goes near two limits, so that the alarms of the DT open and
close during a demo: j1 down to about -85 degrees (threshold -80) for about 20 s, then j2 up to about
80 degrees (threshold 75) for about 25 s. It prints the name of the port to give to the bridge:

    python bridge/emulated_dobot.py                   # then, in another terminal:
    python bridge/dobot_bridge.py --emulated --test     # --emulated: the port of the fake, found by itself
    python bridge/emulated_dobot.py --no-alarms   # only the slow movement, never near the limits
    python bridge/emulated_dobot.py --slow           # commanded moves 10 times slower, to try the Stop button
    python bridge/emulated_dobot.py --keep-alarm   # J1 at -85° until a command: the alarm stays active

Ctrl+C to stop it.
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import argparse
import math
import os
import struct
import time
import tty

import dobot_protocol as P


PORT_FILE = _os.path.join(_ROOT, ".emulated_port")   # where the bridge (--emulated) finds the port
CYCLE = 240                                   # seconds between two demo episodes


def episode(t, start, hold, ramp=10):
    """Weight 0..1: 0 outside the episode; rises in `ramp` s from `start`, stays 1 for `hold` s, falls in `ramp` s."""
    ph = t % CYCLE - start
    if ph < 0 or ph >= 2 * ramp + hold:
        return 0.0
    if ph < ramp:
        return math.sin(math.pi / 2 * ph / ramp) ** 2
    if ph < ramp + hold:
        return 1.0
    return math.cos(math.pi / 2 * (ph - ramp - hold) / ramp) ** 2


def towards(v, target, w):
    return v + (target - v) * w


def pose(t, demo=True, hold_alarm=False):
    j1 = -85.0 if hold_alarm else 30 * math.sin(t / 20)
    j2 = 45 + 20 * math.sin(t / 30)
    if demo and not hold_alarm:
        j1 = towards(j1, -85, episode(t, 40, 20))     # below -80 for about 20 s
        j2 = towards(j2, 80, episode(t, 150, 25))     # above 75 for about 25 s
    j3 = 30 + 10 * math.sin(t / 25)
    j4 = 15 * math.sin(t / 40)
    return [200 + j2, 2 * j1, 40 - j3 / 3, j1 + j4, j1, j2, j3, j4]


def to_pose(j1, j2, j3, j4):
    """The (fake) Cartesian pose of four joint angles, the same formula as pose()."""
    return [200 + j2, 2 * j1, 40 - j3 / 3, j1 + j4, j1, j2, j3, j4]


class Arm:
    """State of the fake arm: automatic movement until the first command, then commanded joints."""

    def __init__(self, demo, slow=False, hold_alarm=False):
        self.demo, self.t0, self.factor, self.hold = demo, time.time(), 0.1 if slow else 1.0, hold_alarm
        self.commanded, self.joints, self.target, self.speed, self.last = False, None, None, 20.0, time.time()
        # joints, target: lists of 4 angles once commanded
        self.index = 0
        self.gripper = [0, 0]        # 1 Dec: pump, closed (SetEndEffectorGripper, ID 63)

    def now(self):
        if not self.commanded:
            return pose(time.time() - self.t0, self.demo, self.hold)
        t = time.time()
        step = 90 * self.factor * self.speed / 100 * (t - self.last)   # degrees this time
        self.last = t
        self.joints = [j + max(-step, min(step, g - j)) for j, g in zip(self.joints, self.target)]
        return to_pose(*self.joints)

    def take_command(self, target=None):
        if not self.commanded:
            self.joints = pose(time.time() - self.t0, self.demo, self.hold)[4:]
            self.commanded, self.last = True, time.time()
        else:
            self.now()
        self.target = list(target) if target is not None else list(self.joints)   # None = stop where it is

    def queued_index(self):
        self.index += 1
        return struct.pack("<Q", self.index)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-alarms", action="store_true", help="never near the limits")
    ap.add_argument("--slow", action="store_true", help="commanded moves 10 times slower, to try the Stop button")
    ap.add_argument("--keep-alarm", action="store_true",
                    help="J1 stays at -85° (alarm 'j1 near minimum' active) until the first command")
    args = ap.parse_args()
    demo = not args.no_alarms
    master, slave = os.openpty()
    tty.setraw(slave)
    print(f"Emulated arm ready on the port: {os.ttyname(slave)}", flush=True)
    with open(PORT_FILE, "w") as f:           # the bridge with --emulated reads it from here
        f.write(os.ttyname(slave))
    if demo:
        print(f"Every {CYCLE // 60} minutes: j1 towards -85° (after 40 s) and j2 towards 80° (after 150 s), to open the "
              "alarms. --no-alarms to turn it off.", flush=True)
    arm, buf = Arm(demo, args.slow, args.keep_alarm), b""
    if args.keep_alarm:
        print("J1 still at -85° (beyond the threshold of -80°) until a command arrives: the alarm stays active.", flush=True)
    if args.slow:
        print("Slow commanded movements (1.8 °/s at 20%): there is time to try the Stop.", flush=True)
    while True:
        buf += os.read(master, 256)
        while True:
            i = buf.find(P.HEADER)
            if i < 0 or len(buf) < i + 3:
                break
            ln = buf[i + 2]
            end = i + 3 + ln + 1
            if len(buf) < end:
                break
            payload, chk, buf = buf[i + 3:i + 3 + ln], buf[end - 1], buf[end:]
            if (sum(payload) + chk) % 256 != 0:
                continue
            cmd, args = payload[0], payload[2:]
            if cmd == P.ID_GET_POSE:
                params = struct.pack("<8f", *arm.now())
            elif cmd == P.ID_DEVICE_VERSION:
                params = bytes([3, 7, 0])
            elif cmd == P.ID_HOME:
                arm.take_command(P.HOME_POSE)
                params = arm.queued_index()
                print("command: home", flush=True)
            elif cmd == P.ID_PTP and len(args) == 17 and args[0] == P.MOVJ_ANGLE:
                arm.take_command(struct.unpack("<4f", args[1:]))
                params = arm.queued_index()
                print("command: joints to", [round(x, 1) for x in struct.unpack("<4f", args[1:])], flush=True)
            elif cmd == P.ID_PTP_COMMON and len(args) == 8:
                arm.speed = max(1.0, min(100.0, struct.unpack("<2f", args)[0]))
                params = b""
            elif cmd == P.ID_QUEUE_FORCE_STOP:
                arm.take_command(None)
                params = b""
                print("command: stop", flush=True)
            elif cmd in (P.ID_QUEUE_START, P.ID_QUEUE_STOP, P.ID_QUEUE_CLEAR):
                params = b""
            elif cmd == P.ID_GRIPPER:          # 1 Dec: the pneumatic gripper
                if payload[1] & 1 and len(args) >= 2:
                    arm.gripper = [args[0] & 1, args[1] & 1]
                    params = b""
                    print("command: gripper", "pump" if arm.gripper[0] else "pump off",
                          "closed" if arm.gripper[1] else "open", flush=True)
                else:
                    params = bytes(arm.gripper)
            else:
                continue                       # anything else: no answer, as an unknown command
            os.write(master, P.packet(cmd, params, rw=payload[1] & 1, queued=(payload[1] >> 1) & 1))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
