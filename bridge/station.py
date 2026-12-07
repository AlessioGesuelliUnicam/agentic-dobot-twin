"""The pick-and-place station and the sequences of the use case (1 Dec 2026): the real arm runs, like a small
industrial machine, while the DT and the chat watch it.

Two kinds of job, run one at a time in their own thread, sharing the serial port with the pose loop through the lock
of the bridge:
  - the station: an object goes from a named point to another and back, alternating, `cycles` transfers. A point has
    two poses (joint angles): "up", above it, and "down", where the gripper takes or leaves the object. One transfer:
    src up, src down, close the gripper, src up, dst up, dst down, open the gripper, dst up. The points come from the
    DT (attribute station_points, sent by the chat with the command) or, for the first tries, from bridge/station.json;
  - a sequence: steps asked in one message of the chat and confirmed once (no limit on their number): a pose, one joint to an
    angle, the gripper, a wait, the homing.
A move is a joint move (SetPTPCmd MOVJ_ANGLE) at the speed of the job (at most the speed of the bridge); the next step
starts only when the arm has reached the target (all joints within ARRIVED degrees), otherwise the job stops with the
reason after TIMEOUT_S. The pump is on only while the gripper holds something: opening blows for OPEN_S, then the
pump is switched off. Stop (the button of the chat) stops the movement and the job at once and switches the air pump
off (1 Dec, decision of the author: everything stopped and without energy; an object held may fall). Telemetry: station_running, cycle_count, cycle_time_s, sequence_running,
sequence_step.
"""
import json
import os
import threading
import time

import dobot_protocol as P

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "station.json")
POINTS = ("A_up", "A_down", "B_up", "B_down")
JOINTS = ("j1", "j2", "j3", "j4")
ARRIVED = 0.6            # degrees: a joint has arrived when it is this close to its target
TIMEOUT_S = 30           # seconds to reach a target
HOME_TIMEOUT_S = 60      # the homing first reaches a limit switch
MAX_CYCLES = 100
MAX_WAIT_S = 30
OPEN_S = 0.8             # to open, the pump blows for this long, then it is switched off (the gripper stays open)
GRIPPER = {"open", "close", "off"}


def steps(src, dst, gripper=True):
    """One transfer of the object from src to dst (point names). 2 Dec: gripper=False, only the movements (the gripper
    and the air pump are not used: the same cycle without the noise of the pump)."""
    if not gripper:
        return (("move", f"{src}_up"), ("move", f"{src}_down"), ("move", f"{src}_up"),
                ("move", f"{dst}_up"), ("move", f"{dst}_down"), ("move", f"{dst}_up"))
    return (("move", f"{src}_up"), ("move", f"{src}_down"), ("grip", True), ("wait", 0.8), ("move", f"{src}_up"),
            ("move", f"{dst}_up"), ("move", f"{dst}_down"), ("grip", False), ("move", f"{dst}_up"))


STEPS = steps("A", "B")


def transfer_labels(src, dst, gripper=True):
    out = []
    for kind, what in steps(src, dst, gripper):
        if kind == "move":
            n, w = what.rsplit("_", 1)
            out.append(f"go to {n} ({w})")
        elif kind == "grip":
            out.append("close the gripper" if what else "open the gripper (then the pump switches off)")
        else:
            out.append(f"wait {what:g} s")
    return out


def sequence_labels(seq):
    out = []
    for s in seq:
        if s["type"] == "pose":
            out.append(f"go to {s['name'] or 'pose'}")
        elif s["type"] == "joint":
            out.append(f"{s['joint'].upper()} to {s['angle']:g}°")
        elif s["type"] == "gripper":
            out.append({"close": "close the gripper", "open": "open the gripper (then the pump switches off)",
                        "off": "switch off the pump"}[s["action"]])
        elif s["type"] == "wait":
            out.append(f"wait {s['seconds']:g} s")
        else:
            out.append("homing")
    return out


def _number(v):
    return not isinstance(v, bool) and isinstance(v, (int, float))


def _pose(p):
    """{j1..j4: float} from a dict with the four joints, or None."""
    if not isinstance(p, dict) or not all(_number(p.get(j)) for j in JOINTS):
        return None
    return {j: float(p[j]) for j in JOINTS}


def load_points(path=FILE):
    """The points A and B of the file {A_up, A_down, B_up, B_down: {j1..j4}} (the first tries, before the DT)."""
    try:
        with open(path, encoding="utf-8") as f:
            pts = json.load(f).get("points", {})
    except (OSError, ValueError):
        raise ValueError("the station has no points: save them in the Points section of the chat")
    missing = [n for n in POINTS if n not in pts]
    if missing:
        raise ValueError(f"points not taught: {', '.join(missing)}")
    return {n: _pose(pts[n]) for n in POINTS}


def points_from_dt(points, names):
    """{"A": {"up": {...}, "down": {...}}, ...} as sent by the chat -> {A_up, A_down, ...} for the names asked."""
    out = {}
    for n in names:
        p = points.get(n) if isinstance(points, dict) else None
        for which in ("up", "down"):
            pose = _pose(p.get(which)) if isinstance(p, dict) else None
            if pose is None:
                raise ValueError(f"the point {n} has no '{which}' pose")
            out[f"{n}_{which}"] = pose
    return out


def check_points(points, limits):
    """The poses must be inside the limits of the bridge; returns the list of problems (empty = fine)."""
    out = []
    for n, p in points.items():
        for j in JOINTS:
            lo, hi = limits[j]
            if not lo <= p[j] <= hi:
                out.append(f"{n}: {j} = {p[j]:g}° is outside the limits of the bridge ({lo}/{hi}°)")
    return out


def check_sequence(seq, limits):
    """The steps of a sequence in the format of the bridge, checked; (list of steps, None) or (None, problem)."""
    if not isinstance(seq, list) or not seq:
        return None, "a sequence has at least one step"
    out = []
    for i, s in enumerate(seq, 1):
        kind = s.get("type") if isinstance(s, dict) else None
        if kind == "pose":
            pose = _pose(s.get("joints"))
            if pose is None:
                return None, f"step {i}: a pose needs j1..j4"
            bad = check_points({s.get("name") or f"step {i}": pose}, limits)
            if bad:
                return None, f"step {i}: " + "; ".join(bad)
            out.append({"type": "pose", "name": str(s.get("name") or ""), "joints": pose})
        elif kind == "joint":
            j, a = str(s.get("joint", "")).lower(), s.get("angle")
            if j not in limits or not _number(a):
                return None, f"step {i}: joint (j1-j4) and angle (number) are needed"
            lo, hi = limits[j]
            if not lo <= a <= hi:
                return None, f"step {i}: {a}° is outside the limits of the bridge for {j} ({lo}/{hi}°)"
            out.append({"type": "joint", "joint": j, "angle": float(a)})
        elif kind == "gripper":
            if s.get("action") not in GRIPPER:
                return None, f"step {i}: the gripper action must be open, close or off"
            out.append({"type": "gripper", "action": s["action"]})
        elif kind == "wait":
            sec = s.get("seconds")
            if not _number(sec) or not 0 < sec <= MAX_WAIT_S:
                return None, f"step {i}: a wait is from 0 to {MAX_WAIT_S} s"
            out.append({"type": "wait", "seconds": float(sec)})
        elif kind == "home":
            out.append({"type": "home"})
        else:
            return None, f"step {i}: unknown kind of step"
    return out, None


class Station:
    def __init__(self, holder, lock, limits, speed, path=FILE, sleep=time.sleep, clock=time.time):
        self.holder, self.lock, self.limits, self.speed, self.path = holder, lock, limits, speed, path
        self.sleep, self.clock = sleep, clock
        self.thread, self.halt = None, threading.Event()
        self.running, self.cycles, self.cycle_time, self.step, self.error = False, 0, None, None, None
        self.kind, self.seq_step, self.job_speed = None, 0, speed
        self.job = None          # 1 Dec: what the job is doing, for the Steps section of the chat (telemetry "job")
        # 2 Dec: cycle_count and cycle_time_s are sent once, when they change (a cycle ends, a station starts), not with
        # every pose: the history then holds one value per cycle (a mean is the mean of the cycles)
        self._events = {}

    def _job(self, **kw):
        if self.job is None:
            self.job = {}
        self.job.update(kw)
        self.job["updated"] = time.strftime("%H:%M:%S")

    def telemetry(self):
        out = {"job": json.dumps(self.job, ensure_ascii=False)} if self.job is not None else {}
        out.update({"station_running": 1 if self.running and self.kind == "station" else 0,
               "sequence_running": 1 if self.running and self.kind == "sequence" else 0,
               "sequence_step": self.seq_step})
        ev, self._events = self._events, {}
        out.update(ev)
        return out

    def _speed(self, speed):
        if speed is None:
            return self.speed, None
        if not _number(speed) or not 1 <= speed <= self.speed:
            return None, f"the speed must be from 1 to {self.speed}%"
        return float(speed), None

    def _launch(self, kind, target, args, speed, labels, **extra):
        self.job = None
        # 3 Dec 2026: the keys of the job in English (it is telemetry of the DT, read by the models; it was Italian)
        self._job(type=kind, steps=labels, step=0, state="running", error=None, speed=speed,
                  started=time.strftime("%H:%M:%S"), ended=None, **extra)
        self.halt.clear()
        self.running, self.kind, self.error, self.step, self.job_speed = True, kind, None, None, speed
        self.thread = threading.Thread(target=target, args=args, daemon=True)
        self.thread.start()

    def start(self, cycles, start="A", points=None, dest=None, speed=None, gripper=True):
        """`cycles` transfers, alternating: from `start` to `dest`, then back, and so on (with one object, the same
        direction again and again would find nothing to take from the second cycle). `points`: the points of the DT
        sent by the chat; without them, A and B of bridge/station.json."""
        if self.running:
            return {"ok": False, "message": "the station or a sequence is already running"}
        if isinstance(cycles, bool) or not isinstance(cycles, int) or not 1 <= cycles <= MAX_CYCLES:
            return {"ok": False, "message": f"cycles must be an integer from 1 to {MAX_CYCLES}"}
        speed, bad_speed = self._speed(speed)
        if bad_speed:
            return {"ok": False, "message": bad_speed}
        try:
            if points is None:
                if start not in ("A", "B"):
                    return {"ok": False, "message": "start must be A or B (where the object is now)"}
                dest = "B" if start == "A" else "A"
                pts = load_points(self.path)
            else:
                if not start or not dest or start == dest:
                    return {"ok": False, "message": "two different points are needed"}
                pts = points_from_dt(points, (start, dest))
        except ValueError as e:
            return {"ok": False, "message": str(e)}
        bad = check_points(pts, self.limits)
        if bad:
            return {"ok": False, "message": "; ".join(bad)}
        gripper = gripper is not False
        self.cycles = 0                      # 2 Dec: cycles of this station (it was: since the bridge started)
        self._events["cycle_count"] = 0
        self._launch("station", self._run, (pts, cycles, start, dest, gripper), speed, transfer_labels(start, dest, gripper),
                     **{"cycle": 1, "cycles": cycles, "from": start, "to": dest,
                        "with_gripper": gripper})   # 3 Dec: "gripper" was read by a model as the state of the gripper
        what = f"from {start} to {dest}" + (" and back, alternating" if cycles > 1 else "")
        return {"ok": True, "message": f"station started: {cycles} cycle{'s' if cycles > 1 else ''} {what}, "
                                        f"at {speed:g}% of the speed" + ("" if gripper else ", movements only (no gripper)")}

    def start_sequence(self, seq, speed=None):
        if self.running:
            return {"ok": False, "message": "the station or a sequence is already running"}
        speed, bad_speed = self._speed(speed)
        if bad_speed:
            return {"ok": False, "message": bad_speed}
        checked, bad = check_sequence(seq, self.limits)
        if bad:
            return {"ok": False, "message": bad}
        self.seq_step = 0
        self._launch("sequence", self._run_sequence, (checked,), speed, sequence_labels(checked))
        return {"ok": True, "message": f"sequence started: {len(checked)} steps at {speed:g}% of the speed"}

    def stop(self):
        """Called by the stop of the bridge, which also stops the movement: the job ends at the next check."""
        was = self.running
        self.halt.set()
        return was

    def _arm(self):
        return self.holder["arm"]

    def _wait_for(self, target, timeout):
        end = self.clock() + timeout
        while not self.halt.is_set():
            with self.lock:
                pose = P.get_pose(self._arm())
            if pose and all(abs(pose[j] - target[j]) <= ARRIVED for j in JOINTS):
                return
            if self.clock() > end:
                raise RuntimeError(f"the arm did not reach {self.step} in {timeout} s")
            self.sleep(0.2)

    def _move(self, target):
        with self.lock:
            if self.halt.is_set():           # a stop may have come while this thread waited for the port
                return
            if not P.move_joints(self._arm(), *(target[j] for j in JOINTS), speed=self.job_speed):
                raise RuntimeError("the arm did not accept the move")
        self._wait_for(target, TIMEOUT_S)

    def _grip(self):
        with self.lock:
            if self.halt.is_set():
                return
            if not P.set_gripper(self._arm(), pump=True, closed=True):
                raise RuntimeError("the arm did not accept the gripper command")

    def _release(self):
        """Open the gripper: the pump blows for OPEN_S, then it is switched off. The wait is outside the lock: a stop
        does not wait for it."""
        with self.lock:
            if self.halt.is_set():
                return
            if not P.set_gripper(self._arm(), pump=True, closed=False):
                raise RuntimeError("the arm did not accept the gripper command")
        self.sleep(OPEN_S)
        with self.lock:
            P.set_gripper(self._arm(), pump=False, closed=False)

    def _home(self):
        with self.lock:
            if self.halt.is_set():
                return
            if not P.home(self._arm()):
                raise RuntimeError("the arm did not accept the homing")
        self.sleep(1.5)
        end, last, still = self.clock() + HOME_TIMEOUT_S, None, 0
        while not self.halt.is_set():      # the home pose is stored in the arm: arrived when the pose stops changing
            with self.lock:
                pose = P.get_pose(self._arm())
            if pose and last and all(abs(pose[j] - last[j]) < 0.05 for j in JOINTS):
                still += 1
                if still >= 5:
                    return
            else:
                still = 0
            last = pose
            if self.clock() > end:
                raise RuntimeError(f"the homing did not end in {HOME_TIMEOUT_S} s")
            self.sleep(0.2)

    def _end(self):
        """The state of the job when it ends: done, stopped (Stop) or error."""
        if self.job is not None and self.job.get("state") == "running":
            self._job(state="stopped" if self.halt.is_set() else "done", ended=time.strftime("%H:%M:%S"))
        self.running, self.step, self.kind = False, None, None

    def _fail(self, e):
        self._job(state="error", error=str(e), ended=time.strftime("%H:%M:%S"))
        self.error = str(e)
        with self.lock:
            try:
                P.stop(self._arm())
            except Exception:  # noqa: BLE001
                pass

    def _run(self, points, cycles, start="A", dest="B", gripper=True):
        src, dst = start, dest
        try:
            if gripper:
                self._release()                                        # gripper open, then pump off
            for c in range(cycles):
                t0 = self.clock()
                self._job(**{"cycle": c + 1, "from": src, "to": dst, "steps": transfer_labels(src, dst, gripper), "step": 0})
                for n, (kind, what) in enumerate(steps(src, dst, gripper), 1):
                    if self.halt.is_set():
                        return
                    self._job(step=n)
                    if kind == "move":
                        self.step = what
                        self._move(points[what])
                    elif kind == "grip" and what:
                        self.step = "close"
                        self._grip()
                    elif kind == "grip":
                        self.step = "open"
                        self._release()
                    else:
                        self.sleep(what)
                if self.halt.is_set():
                    return
                self.cycles += 1
                self.cycle_time = self.clock() - t0
                self._events.update(cycle_count=self.cycles, cycle_time_s=round(self.cycle_time, 2))
                src, dst = dst, src                                    # the object is now in dst: back next time
        except Exception as e:  # noqa: BLE001  (port lost, arm not answering: the job stops and says why)
            self._fail(e)
        finally:
            self._end()

    def _run_sequence(self, seq):
        try:
            for i, s in enumerate(seq, 1):
                if self.halt.is_set():
                    return
                self.seq_step = i
                self.step = f"step {i}"
                self._job(step=i)
                if s["type"] == "pose":
                    self._move(s["joints"])
                elif s["type"] == "joint":
                    with self.lock:
                        now = P.get_pose(self._arm())
                    if now is None:
                        raise RuntimeError("I cannot read the current pose")
                    target = {j: now[j] for j in JOINTS}
                    target[s["joint"]] = s["angle"]
                    self._move(target)
                elif s["type"] == "gripper":
                    if s["action"] == "close":
                        self._grip()
                    elif s["action"] == "open":
                        self._release()
                    else:
                        with self.lock:
                            if not self.halt.is_set():
                                P.set_gripper(self._arm(), pump=False, closed=False)
                elif s["type"] == "wait":
                    end = self.clock() + s["seconds"]
                    while not self.halt.is_set() and self.clock() < end:
                        self.sleep(min(0.2, max(0.0, end - self.clock())))
                elif s["type"] == "home":
                    self._home()
        except Exception as e:  # noqa: BLE001
            self._fail(e)
        finally:
            self._end()
