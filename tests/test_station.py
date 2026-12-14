"""The pick-and-place station of the use case (bridge/station.py, 1 Dec 2026): the cycle A-B with the gripper,
the stop that ends it at once without new steps, the points checked against the limits of the bridge."""
import json
import threading

import pytest

import dobot_bridge as BR
import station as S

PTS = {"A_up": [10, 20, 20, 0], "A_down": [10, 30, 40, 0], "B_up": [-10, 20, 20, 0], "B_down": [-10, 30, 40, 0]}


def write_points(path, pts=PTS):
    path.write_text(json.dumps({"points": {n: dict(zip(S.JOINTS, v), x=0, y=0, z=0, when="t")
                                          for n, v in pts.items()}}))
    return str(path)


class FakeArm:
    """move_joints reaches the target at once (or never, with reach=False); records moves and gripper commands."""

    def __init__(self, monkeypatch, reach=True):
        self.log, self.pose, self.reach = [], {j: 0.0 for j in S.JOINTS}, reach
        monkeypatch.setattr(S.P, "move_joints", self.move)
        monkeypatch.setattr(S.P, "get_pose", lambda a: dict(self.pose))
        monkeypatch.setattr(S.P, "set_gripper", self.grip)
        monkeypatch.setattr(S.P, "stop", lambda a: self.log.append("stop") or True)

    def move(self, arm, *t, speed):
        self.log.append(("move", tuple(t)))
        if self.reach:
            self.pose = dict(zip(S.JOINTS, t))
        return True

    def grip(self, arm, pump, closed):
        self.log.append(("grip", pump, closed))
        return True


def station(tmp_path, clock=None):
    kw = {"sleep": lambda s: None}
    if clock:
        kw["clock"] = clock
    return S.Station({"arm": None}, threading.Lock(), BR.FIRMWARE_LIMITS, 20, path=write_points(tmp_path / "s.json"), **kw)


def test_two_cycles_a_to_b_then_the_pump_is_switched_off(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch)
    st = station(tmp_path)
    assert st.start(2)["ok"]
    st.thread.join(5)
    moves = [x[1] for x in arm.log if x[0] == "move"]
    there = [tuple(PTS[n]) for n in ("A_up", "A_down", "A_up", "B_up", "B_down", "B_up")]
    back = [tuple(PTS[n]) for n in ("B_up", "B_down", "B_up", "A_up", "A_down", "A_up")]
    assert moves == there + back                       # 1 Dec: alternating, one object goes back and forth
    grips = [x[1:] for x in arm.log if x[0] == "grip"]
    opening = [(True, False), (False, False)]            # 1 Dec: open, then the pump is switched off
    assert grips == opening + ([(True, True)] + opening) * 2
    assert st.cycles == 2 and not st.running and st.telemetry()["cycle_count"] == 2


def test_the_gripper_closes_only_at_a_down_and_opens_only_at_b_down(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch)
    st = station(tmp_path)
    st.start(1)
    st.thread.join(5)
    seq = [x for x in arm.log if x[0] in ("move", "grip")]
    close = seq.index(("grip", True, True))
    open_ = seq.index(("grip", True, False), close)
    assert seq[close - 1] == ("move", tuple(PTS["A_down"])) and seq[open_ - 1] == ("move", tuple(PTS["B_down"]))


def test_stop_ends_the_cycle_with_no_new_step(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch, reach=False)          # the arm never arrives: the cycle waits at the first point
    st = station(tmp_path)
    st.start(5)
    while not any(x[0] == "move" for x in arm.log if isinstance(x, tuple)):
        pass
    out = BR.handle_command(None, "stop", {}, st)
    st.thread.join(5)
    assert out["ok"] and "station/sequence stopped" in out["message"] and not st.running
    assert [x for x in arm.log if isinstance(x, tuple) and x[0] == "move"] == [("move", tuple(PTS["A_up"]))]
    after = arm.log[arm.log.index("stop") + 1:]
    # 1 Dec: the stop switches the pump off; no other gripper command after it
    assert [x for x in after if isinstance(x, tuple) and x[0] == "grip"] == [("grip", False, False)]


def test_a_point_not_reached_stops_the_cycle_with_the_reason(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch, reach=False)
    t = iter(range(0, 1000, 5))
    st = station(tmp_path, clock=lambda: next(t))
    st.start(1)
    st.thread.join(5)
    assert not st.running and "did not reach A_up" in st.error and "stop" in arm.log


def test_points_outside_the_limits_of_the_bridge_are_refused(tmp_path, monkeypatch):
    FakeArm(monkeypatch)
    bad = dict(PTS, B_down=[-10, 95, 40, 0])          # j2 85 at most
    st = S.Station({"arm": None}, threading.Lock(), BR.FIRMWARE_LIMITS, 20,
                   path=write_points(tmp_path / "s.json", bad), sleep=lambda s: None)
    out = st.start(1)
    assert not out["ok"] and "B_down: j2 = 95° is outside" in out["message"] and st.thread is None


def test_a_station_without_all_its_points_does_not_start(tmp_path, monkeypatch):
    FakeArm(monkeypatch)
    st = S.Station({"arm": None}, threading.Lock(), BR.FIRMWARE_LIMITS, 20,
                   path=write_points(tmp_path / "s.json", {"A_up": PTS["A_up"]}), sleep=lambda s: None)
    out = st.start(1)
    assert not out["ok"] and "points not taught" in out["message"]


@pytest.mark.parametrize("cycles", [0, 101, "3", True, None, 2.5])
def test_the_number_of_cycles_is_checked(tmp_path, monkeypatch, cycles):
    FakeArm(monkeypatch)
    assert not station(tmp_path).start(cycles)["ok"]


# ---------------------------------------------------------------- the commands of the chat in the bridge

def test_gripper_commands(monkeypatch):
    seen = []
    monkeypatch.setattr(BR.P, "set_gripper", lambda a, pump, closed: seen.append((pump, closed)) or True)
    monkeypatch.setattr(BR.time, "sleep", lambda s: None)
    for what in ("close", "open", "off"):
        assert BR.handle_command(None, "gripper", {"action": what})["ok"]
    # 1 Dec: "open" blows to open, then switches the pump off
    assert seen == [(True, True), (True, False), (False, False), (False, False)]
    assert not BR.handle_command(None, "gripper", {"action": "throw"})["ok"]


def test_no_other_command_while_the_station_runs(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch, reach=False)
    st = station(tmp_path)
    st.start(3)
    for method, params in (("home", {}), ("move_joint", {"joint": "j1", "angle": 10}),
                           ("gripper", {"action": "open"}), ("start_station", {"cycles": 1})):
        out = BR.handle_command(None, method, params, st)
        assert not out["ok"] and "is running" in out["message"]
    BR.handle_command(None, "stop", {}, st)
    st.thread.join(5)


def test_starting_from_b_the_object_goes_to_a_first(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch)
    st = station(tmp_path)
    assert st.start(1, "B")["ok"]
    st.thread.join(5)
    seq = [x for x in arm.log if x[0] in ("move", "grip")]
    close = seq.index(("grip", True, True))
    assert seq[close - 1] == ("move", tuple(PTS["B_down"]))            # it takes the object in B
    assert [x[1] for x in seq if x[0] == "move"][-1] == tuple(PTS["A_up"])
    assert not st.start(1, "C")["ok"]


# ---------------------------------------------------------------- points of the DT, speed, sequences

DT_POINTS = {n: {"up": dict(zip(S.JOINTS, PTS[f"{n}_up"])), "down": dict(zip(S.JOINTS, PTS[f"{n}_down"]))}
             for n in ("A", "B")}
DT_POINTS["C"] = {"up": dict(zip(S.JOINTS, [40, 20, 20, 0])), "down": dict(zip(S.JOINTS, [40, 30, 40, 0]))}


def test_one_transfer_between_points_of_the_dt_at_a_lower_speed(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch)
    speeds = []
    monkeypatch.setattr(S.P, "move_joints", lambda a, *t, speed: speeds.append(speed) or arm.move(a, *t, speed=speed))
    st = station(tmp_path)
    out = st.start(1, "A", points=DT_POINTS, dest="C", speed=10)
    assert out["ok"] and "from A to C" in out["message"]
    st.thread.join(5)
    moves = [x[1] for x in arm.log if x[0] == "move"]
    assert moves[-1] == (40.0, 20.0, 20.0, 0.0) and set(speeds) == {10.0} and st.cycles == 1


@pytest.mark.parametrize("kw, text", [({"speed": 30}, "speed"), ({"speed": 0}, "speed"),
                                      ({"dest": "A"}, "two different points"), ({"dest": "D"}, "no 'up' pose")])
def test_wrong_requests_for_the_station(tmp_path, monkeypatch, kw, text):
    FakeArm(monkeypatch)
    args = dict({"points": DT_POINTS, "dest": "C"}, **kw)
    out = station(tmp_path).start(1, "A", **args)
    assert not out["ok"] and text in out["message"]


def test_a_sequence_runs_its_steps_in_order(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch)
    monkeypatch.setattr(S.P, "home", lambda a: arm.log.append("home") or True)
    st = station(tmp_path)
    seq = [{"type": "gripper", "action": "close"}, {"type": "wait", "seconds": 0.01},
           {"type": "joint", "joint": "j1", "angle": 20}, {"type": "pose", "name": "C up", "joints": DT_POINTS["C"]["up"]},
           {"type": "gripper", "action": "open"}, {"type": "home"}]
    assert st.start_sequence(seq)["ok"]
    st.thread.join(5)
    log = [x for x in arm.log if x != "stop"]
    assert log[0] == ("grip", True, True)
    assert log[1] == ("move", (20.0, 0.0, 0.0, 0.0))                       # only j1, the others where they were
    assert log[2] == ("move", (40.0, 20.0, 20.0, 0.0))
    assert log[3:5] == [("grip", True, False), ("grip", False, False)] and log[5] == "home"
    assert st.seq_step == 6 and not st.running and st.error is None


@pytest.mark.parametrize("seq, text", [
    ([], "at least one step"),
    ([{"type": "wait", "seconds": 31}], "a wait"), ([{"type": "joint", "joint": "j2", "angle": 90}], "outside the limits"),
    ([{"type": "gripper", "action": "throw"}], "gripper action"), ([{"type": "vola"}], "unknown kind"),
    ([{"type": "pose", "joints": {"j1": 0}}], "needs j1..j4")])
def test_a_wrong_sequence_does_not_start(tmp_path, monkeypatch, seq, text):
    arm = FakeArm(monkeypatch)
    out = station(tmp_path).start_sequence(seq)
    assert not out["ok"] and text in out["message"] and arm.log == []


def test_stop_ends_a_sequence(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch, reach=False)
    st = station(tmp_path)
    st.start_sequence([{"type": "joint", "joint": "j1", "angle": 20}, {"type": "gripper", "action": "close"}])
    while not any(isinstance(x, tuple) and x[0] == "move" for x in arm.log):
        pass
    out = BR.handle_command(None, "stop", {}, st)
    st.thread.join(5)
    assert "sequence stopped" in out["message"] and "air pump off" in out["message"]
    assert ("grip", True, True) not in arm.log and arm.log[-1] == ("grip", False, False)


def test_a_long_sequence_has_no_limit_and_the_job_tells_the_steps(tmp_path, monkeypatch):
    FakeArm(monkeypatch)
    st = station(tmp_path)
    seq = [{"type": "wait", "seconds": 0.001}] * 30 + [{"type": "gripper", "action": "close"}]
    assert st.start_sequence(seq)["ok"]
    st.thread.join(5)
    job = json.loads(st.telemetry()["job"])
    assert job["type"] == "sequence" and len(job["steps"]) == 31 and job["step"] == 31 and job["state"] == "done"
    assert job["steps"][-1] == "close the gripper"


def test_the_job_of_the_station_tells_cycle_and_steps(tmp_path, monkeypatch):
    FakeArm(monkeypatch)
    st = station(tmp_path)
    st.start(2, "A", points=DT_POINTS, dest="C")
    st.thread.join(5)
    job = json.loads(st.telemetry()["job"])
    assert (job["type"], job["cycle"], job["cycles"], job["from"], job["to"], job["state"]) == ("station", 2, 2, "C", "A", "done")
    assert job["with_gripper"] is True and "updated" in job and "kind" not in job
    assert job["steps"][0] == "go to C (up)" and job["step"] == 9


def test_a_stopped_job_says_stopped(tmp_path, monkeypatch):
    arm = FakeArm(monkeypatch, reach=False)
    st = station(tmp_path)
    st.start_sequence([{"type": "joint", "joint": "j1", "angle": 20}])
    while not any(isinstance(x, tuple) and x[0] == "move" for x in arm.log):
        pass
    BR.handle_command(None, "stop", {}, st)
    st.thread.join(5)
    assert json.loads(st.telemetry()["job"])["state"] == "stopped"


# 2 Dec: the station with the movements only (no gripper, no pump: the noise of the pump in the office)
def test_steps_without_the_gripper_are_only_movements():
    import station as S
    st = S.steps("A", "B", gripper=False)
    assert [k for k, _ in st] == ["move"] * 6 and [w for _, w in st] == ["A_up", "A_down", "A_up", "B_up", "B_down", "B_up"]
    assert not any("gripper" in x for x in S.transfer_labels("A", "B", False))
    assert len(S.steps("A", "B")) == 9


# 2 Dec: cycle_count counts the cycles of this station, and the cycle values are sent once, when a cycle ends
def test_cycle_values_are_sent_once_and_the_count_starts_again(tmp_path, monkeypatch):
    FakeArm(monkeypatch)
    st = station(tmp_path)
    assert st.start(2)["ok"]
    st.thread.join(5)
    first = st.telemetry()
    assert first["cycle_count"] == 2 and "cycle_time_s" in first
    again = st.telemetry()
    assert "cycle_count" not in again and "cycle_time_s" not in again and again["station_running"] == 0
    assert st.start(1)["ok"]
    st.thread.join(5)
    assert st.telemetry()["cycle_count"] == 1
