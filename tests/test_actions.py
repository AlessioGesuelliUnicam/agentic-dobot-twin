"""The actions of the chat (chat/actions.py): a joint moves only if the DT has its limits and alarm thresholds, only
inside the limits (in the alarm zone with a warning, 1 Dec 2026) and only if the arm is sending data; the check is
repeated at the click; only stop runs without a click."""
import time

import pytest

import actions as Z
from conftest import FakeTB

J2 = {"j2_min": 0, "j2_max": 85, "j2_alarm_min": 10, "j2_alarm_max": 75}


def now_ms(ago_s=0):
    return int((time.time() - ago_s) * 1000)


@pytest.fixture
def tb(monkeypatch, tmp_path):
    fake = FakeTB(attrs=dict(J2), pose={j: (now_ms(), v) for j, v in zip(Z.JOINTS, (0.0, 45.0, 45.0, 0.0))})
    monkeypatch.setattr(Z, "_client", lambda: fake)
    monkeypatch.setattr(Z, "LOG", str(tmp_path / "actions.jsonl"))
    Z._pending.clear()
    Z._news.clear()
    return fake


def rpcs(fake):
    return [body["method"] for path, body in fake.posts if path.startswith("/api/rpc/twoway/")]


# ---------------------------------------------------------------- check_move

def test_a_move_inside_the_alarm_thresholds_is_accepted(tb):
    (lo, hi), pose, warning = Z.check_move("arm", "j2", 60)
    assert (lo, hi) == (10, 75) and warning is None


# 1 Dec 2026, decision of the author: between a threshold and its limit (limits included) the move is allowed
# with a warning; beyond the limits of the DT it is refused.
@pytest.mark.parametrize("angle, alarm, distance", [(75, "j2 near maximum", "10°"), (80, "j2 near maximum", "5°"),
                                                    (85, "j2 near maximum", "0°"), (10, "j2 near minimum", "10°"),
                                                    (5, "j2 near minimum", "5°"), (0, "j2 near minimum", "0°")])
def test_a_move_in_the_alarm_zone_is_allowed_with_a_warning(tb, angle, alarm, distance):
    _, _, warning = Z.check_move("arm", "j2", angle)
    assert f"«{alarm}» will open" in warning and f"{distance} from the limit" in warning


@pytest.mark.parametrize("angle", [85.5, 90, -0.5, -20])
def test_a_move_beyond_the_limits_of_the_dt_is_refused(tb, angle):
    with pytest.raises(ValueError, match="outside the limits of j2 in the DT"):
        Z.check_move("arm", "j2", angle)


def test_the_warning_is_on_the_proposal_and_the_move_runs_after_the_click(tb):
    act = Z.propose_arm("arm", "move_joint", "j2", 80)
    assert act["data"]["warning"] and "WARNING" in act["description"]
    assert rpcs(tb) == []
    ok, _ = Z.confirm(act["id"], True)
    assert ok and rpcs(tb) == ["move_joint"]


def test_a_proposal_without_warning_is_refused_if_the_dt_changed_into_the_alarm_zone(tb):
    act = Z.propose_arm("arm", "move_joint", "j2", 60)
    tb.attrs = dict(J2, j2_alarm_max=55)          # the thresholds changed after the proposal
    ok, msg = Z.confirm(act["id"], True)
    assert not ok and "alarm zone" in msg and rpcs(tb) == []


def test_a_joint_without_limits_in_the_dt_does_not_move(tb):
    with pytest.raises(ValueError, match="has no limits for j4"):
        Z.check_move("arm", "j4", 30)


def test_without_alarm_thresholds_the_joint_does_not_move(tb):
    tb.attrs = {"j2_min": 0, "j2_max": 85}          # 26 Nov: no silent fallback on the bare limits
    with pytest.raises(ValueError, match="alarm thresholds"):
        Z.check_move("arm", "j2", 60)


def test_an_old_pose_means_the_arm_is_not_connected(tb):
    tb.pose = {"j2": (now_ms(Z.FRESH_S + 10), 45.0)}
    with pytest.raises(ValueError, match="is not sending data"):
        Z.check_move("arm", "j2", 60)


def test_no_pose_at_all(tb):
    tb.pose = {}
    with pytest.raises(ValueError, match="is not sending data"):
        Z.check_move("arm", "j2", 60)


def test_a_new_twin_that_never_received_data(tb):
    """16 Dec 2026, test of the public repository: for a key never received ThingsBoard answers "value": null."""
    tb.pose = {j: (now_ms(), None) for j in Z.JOINTS}
    with pytest.raises(ValueError, match="is not sending data"):
        Z.check_move("arm", "j2", 60)
    with pytest.raises(ValueError, match="is not sending data"):
        Z.check_connected("arm")


def test_an_unknown_joint(tb):
    with pytest.raises(ValueError, match="j1, j2, j3 or j4"):
        Z.check_move("arm", "j5", 10)


# ---------------------------------------------------------------- proposal, click, execution

def test_a_proposal_does_nothing_until_the_click(tb):
    act = Z.propose_arm("arm", "move_joint", "j2", 60)
    assert rpcs(tb) == []
    ok, _ = Z.confirm(act["id"], True)
    assert ok and rpcs(tb) == ["move_joint"]


def test_the_english_names_of_the_model_are_accepted(tb):
    """30 Nov: the model calls move_joint and acknowledge; the bridge has the same method name."""
    act = Z.propose_arm("arm", "move_joint", "j2", 60)
    ok, _ = Z.confirm(act["id"], True)
    assert ok and rpcs(tb) == ["move_joint"]


def test_a_refused_move_is_not_even_proposed(tb):
    with pytest.raises(ValueError):
        Z.propose_arm("arm", "move_joint", "j2", 90)
    assert Z._pending == {}


def test_the_check_is_repeated_at_the_click(tb):
    act = Z.propose_arm("arm", "move_joint", "j2", 60)
    tb.pose = {"j2": (now_ms(Z.FRESH_S + 10), 45.0)}      # the bridge stopped after the proposal
    ok, msg = Z.confirm(act["id"], True)
    assert not ok and "is not sending data" in msg
    assert rpcs(tb) == []


def test_cancel_executes_nothing_and_the_model_is_told(tb):
    act = Z.propose_arm("arm", "home")
    assert Z.confirm(act["id"], False) == (True, "cancelled")
    assert rpcs(tb) == []
    assert any("CANCELLED" in n for n in Z.news())


def test_a_proposal_is_executed_only_once(tb):
    act = Z.propose_arm("arm", "home")
    assert Z.confirm(act["id"], True)[0]
    assert Z.confirm(act["id"], True)[0] is False
    assert rpcs(tb) == ["home"]


def test_only_stop_runs_without_a_click(tb):
    with pytest.raises(ValueError):
        Z.execute_now("arm", "home")
    assert Z.execute_now("arm", "stop", origin="button")[0]
    assert rpcs(tb) == ["stop"]
    assert any("Stop" in n for n in Z.news())


def test_stop_is_not_a_proposal(tb):
    with pytest.raises(ValueError):
        Z.propose_arm("arm", "stop")


def test_an_alarm_action_needs_an_active_alarm_with_that_name(tb):
    tb.alarms = [{"id": {"id": "al1"}, "name": "j1 near minimum", "severity": "MAJOR", "acknowledged": False}]
    with pytest.raises(ValueError, match="no active alarm"):
        Z.propose_alarm("arm", "j2 near maximum", "acknowledge")
    act = Z.propose_alarm("arm", "j1 near minimum", "acknowledge")
    assert Z.confirm(act["id"], True)[0]
    assert ("/api/alarm/al1/ack", None) in tb.posts


def test_an_alarm_already_acknowledged(tb):
    tb.alarms = [{"id": {"id": "al1"}, "name": "j1 near minimum", "severity": "MAJOR", "acknowledged": True}]
    with pytest.raises(ValueError, match="already acknowledged"):
        Z.propose_alarm("arm", "j1 near minimum", "acknowledge")


def test_the_moved_joint_itself_must_be_fresh(tb):
    tb.pose = {"j1": (now_ms(), 0.0), "j2": (now_ms(Z.FRESH_S + 10), 45.0)}   # j1 fresh, j2 old
    with pytest.raises(ValueError, match="is not sending data"):
        Z.check_move("arm", "j2", 60)


def test_a_joint_missing_from_the_pose(tb):
    tb.pose = {"j1": (now_ms(), 0.0)}
    with pytest.raises(ValueError, match="is not sending data"):
        Z.propose_arm("arm", "move_joint", "j2", 60)


# ---------------------------------------------------------------- 26 Nov: home also needs a connected arm; proposals expire

def test_home_needs_a_connected_arm(tb):
    tb.pose = {j: (now_ms(Z.FRESH_S + 10), 0.0) for j in Z.JOINTS}
    with pytest.raises(ValueError, match="is not sending data"):
        Z.propose_arm("arm", "home")


def test_home_is_checked_again_at_the_click(tb):
    act = Z.propose_arm("arm", "home")
    tb.pose = {j: (now_ms(Z.FRESH_S + 10), 0.0) for j in Z.JOINTS}
    ok, msg = Z.confirm(act["id"], True)
    assert not ok and "is not sending data" in msg and rpcs(tb) == []


def test_an_old_proposal_expires_only_if_a_time_limit_is_set(tb, monkeypatch):
    """1 Dec: no time limit by default (decision of the author); the expiry still works if a limit is set."""
    act = Z.propose_arm("arm", "move_joint", "j2", 60)
    Z._pending[act["id"]]["created"] -= 3600
    monkeypatch.setattr(Z, "PROPOSAL_TTL_S", 60)
    ok, msg = Z.confirm(act["id"], True)
    assert not ok and "expired" in msg and rpcs(tb) == []
    assert any("expired" in n for n in Z.news())


def test_without_a_time_limit_an_hour_old_proposal_runs_after_the_checks(tb):
    act = Z.propose_arm("arm", "move_joint", "j2", 60)
    Z._pending[act["id"]]["created"] -= 3600
    ok, _ = Z.confirm(act["id"], True)
    assert ok and rpcs(tb) == ["move_joint"]


def test_an_old_proposal_can_still_be_cancelled(tb):
    act = Z.propose_arm("arm", "home")
    Z._pending[act["id"]]["created"] -= 3600
    assert Z.confirm(act["id"], False) == (True, "cancelled")


# ---------------------------------------------------------------- 1 Dec 2026: gripper and pick-and-place station

ALL = {f"{j}_{k}": v for j in Z.JOINTS for k, v in (("min", -90), ("max", 90), ("alarm_min", -80), ("alarm_max", 80))}


def station_file(tmp_path, monkeypatch, pts):
    import json
    p = tmp_path / "station.json"
    p.write_text(json.dumps({"points": {n: dict(zip(Z.JOINTS, v)) for n, v in pts.items()}}))
    monkeypatch.setattr(Z, "STATION_FILE", str(p))


PTS = {"A_up": [10, 20, 20, 0], "A_down": [10, 30, 40, 0], "B_up": [-10, 20, 20, 0], "B_down": [-10, 30, 40, 0]}


def test_the_gripper_is_proposed_and_runs_only_after_the_click(tb):
    act = Z.propose_arm("arm", "gripper", action="close")
    assert act["data"] == {"method": "gripper", "params": {"action": "close"}} and rpcs(tb) == []
    assert Z.confirm(act["id"], True)[0] and rpcs(tb) == ["gripper"]
    with pytest.raises(ValueError, match="open, close or off"):
        Z.propose_arm("arm", "gripper", action="throw")


def dt_points(pts=PTS):
    out = {}
    for n in ("A", "B"):
        out[n] = {w: dict(zip(Z.JOINTS, pts[f"{n}_{w}"]), x=0, y=0, z=0, r=0) for w in ("up", "down")}
    return out


def test_the_station_starts_only_after_the_click(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    act = Z.propose_arm("arm", "start_cycle", cycles=3, start_from="A", to_point="B")
    pr = act["data"]["params"]
    assert (pr["cycles"], pr["from"], pr["to"]) == (3, "A", "B") and pr["points"]["B"]["down"]["j2"] == 30
    assert not act["data"]["warning"] and rpcs(tb) == []
    assert Z.confirm(act["id"], True)[0] and rpcs(tb) == ["start_station"]


def test_a_transfer_is_one_cycle_at_the_speed_asked(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    act = Z.propose_arm("arm", "transfer", start_from="B", to_point="A", speed=10)
    pr = act["data"]["params"]
    assert (pr["cycles"], pr["from"], pr["to"], pr["speed"]) == (1, "B", "A", 10.0) and "from B to A" in act["description"]
    with pytest.raises(ValueError, match="speed"):
        Z.propose_arm("arm", "transfer", start_from="B", to_point="A", speed=50)


def test_a_point_outside_the_limits_of_the_dt_is_refused(tb):
    tb.attrs = dict(ALL, station_points=dt_points(dict(PTS, B_down=[-10, 95, 40, 0])))
    with pytest.raises(ValueError, match="B down: j2 = 95° is outside the limits of the DT"):
        Z.propose_arm("arm", "transfer", start_from="A", to_point="B")
    assert Z._pending == {}


def test_a_point_in_an_alarm_zone_gives_a_warning(tb):
    tb.attrs = dict(ALL, station_points=dt_points(dict(PTS, A_down=[10, 85, 40, 0])))
    act = Z.propose_arm("arm", "transfer", start_from="A", to_point="B")
    assert "A down: j2 = 85° is in the alarm zone" in act["data"]["warning"] and "WARNING" in act["description"]


def test_an_unknown_point_is_refused_with_the_points_of_the_dt(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    with pytest.raises(ValueError, match="the point C is not in the DT.*Points of the DT: A, B"):
        Z.propose_arm("arm", "transfer", start_from="A", to_point="C")


def test_points_changed_after_the_proposal_are_refused_at_the_click(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    act = Z.propose_arm("arm", "transfer", start_from="A", to_point="B")
    tb.attrs = dict(ALL, station_points=dt_points(dict(PTS, B_down=[-10, 31, 40, 0])))
    ok, msg = Z.confirm(act["id"], True)
    assert not ok and "points changed" in msg and rpcs(tb) == []


@pytest.mark.parametrize("cycles", [None, 0, 101, 2.5, True, "3"])
def test_the_number_of_cycles_is_checked_in_the_chat(tb, cycles):
    tb.attrs = dict(ALL, station_points=dt_points())
    with pytest.raises(ValueError, match="cycles"):
        Z.propose_arm("arm", "start_cycle", cycles=cycles, start_from="A", to_point="B")


def test_saving_a_point_takes_the_last_pose_of_the_bridge(tb):
    tb.attrs = dict(ALL)
    tb.pose = {k: (now_ms(1), v) for k, v in zip(Z.POSE_KEYS, (200, 10, 50, 0, 5, 30, 20, 0))}
    pose = Z.point_save("arm", "C", "down")
    saved = [b for p, b in tb.posts if p.endswith("/attributes/SERVER_SCOPE")][-1]["station_points"]["C"]["down"]
    assert pose["state"] == "ok" and saved["j2"] == 30 and saved["z"] == 50


@pytest.mark.parametrize("name, which", [("", "up"), ("a b", "up"), ("x" * 21, "up"), ("C", "middle")])
def test_a_wrong_name_or_pose_is_not_saved(tb, name, which):
    with pytest.raises(ValueError):
        Z.point_save("arm", name, which)


def test_an_old_pose_is_not_saved_as_a_point(tb):
    tb.pose = {k: (now_ms(Z.TEACH_FRESH_S + 5), 1.0) for k in Z.POSE_KEYS}
    with pytest.raises(ValueError, match="not sending its pose"):
        Z.point_save("arm", "C", "up")


def test_a_sequence_is_one_proposal_with_its_steps_checked(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    steps = [{"action": "gripper", "gripper_action": "close"}, {"action": "wait", "seconds": 2},
             {"action": "move_joint", "joint": "j1", "angle": 20}, {"action": "go_to_point", "point": "B", "height": "up"},
             {"action": "go_to_point", "point": "B", "height": "down"},
             {"action": "gripper", "gripper_action": "open"}, {"action": "home"}]
    act = Z.propose_arm("arm", "sequence", steps=steps)
    steps = act["data"]["params"]["steps"]
    assert [p["type"] for p in steps] == ["gripper", "wait", "joint", "pose", "pose", "gripper", "home"]
    assert steps[4]["joints"]["j2"] == 30 and act["data"]["steps_text"][1] == "wait 2 s" and rpcs(tb) == []
    assert Z.confirm(act["id"], True)[0] and rpcs(tb) == ["sequence"]


@pytest.mark.parametrize("steps, text", [
    ([{"action": "move_joint", "joint": "j1", "angle": 95}], "outside the limits of the DT"),
    ([{"action": "go_to_point", "point": "Z"}], "not in the DT"),
    ([{"action": "wait", "seconds": 40}], "a wait"),
    ([{"action": "dance"}], "the action must be"),
    ([], "at least one step")])
def test_a_wrong_sequence_is_not_proposed(tb, steps, text):
    tb.attrs = dict(ALL, station_points=dt_points())
    with pytest.raises(ValueError, match=text):
        Z.propose_arm("arm", "sequence", steps=steps)
    assert Z._pending == {}


def test_a_sequence_step_in_an_alarm_zone_gives_a_warning(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    act = Z.propose_arm("arm", "sequence", steps=[{"action": "move_joint", "joint": "j2", "angle": 85}])
    assert "step 1: j2 = 85° is in the alarm zone" in act["data"]["warning"]


def test_a_point_can_be_typed(tb):
    tb.attrs = dict(ALL)
    pose = Z.point_set("arm", "C", "up", {"j1": "40", "j2": 20, "j3": 20, "j4": 0})
    saved = [b for p, b in tb.posts if p.endswith("/attributes/SERVER_SCOPE")][-1]["station_points"]["C"]["up"]
    assert pose["state"] == "ok" and saved["j1"] == 40 and saved["written"] is True and saved["z"] is None
    with pytest.raises(ValueError, match="j2 must be a number"):
        Z.point_set("arm", "C", "up", {"j1": 1, "j2": "x", "j3": 0, "j4": 0})



def test_the_gripper_at_an_up_pose_gives_a_warning(tb):
    """1 Dec: the model proposed "go to A (up); close the gripper; go to B (up); open the gripper": nothing taken."""
    tb.attrs = dict(ALL, station_points=dt_points())
    steps = [{"action": "go_to_point", "point": "A", "height": "up"}, {"action": "gripper", "gripper_action": "close"},
             {"action": "go_to_point", "point": "B", "height": "up"}, {"action": "gripper", "gripper_action": "open"}]
    with pytest.raises(ValueError, match="not plausible.*step 2: the gripper closes at the 'up' pose of A.*"
                                         "step 4: the gripper opens at the 'up' pose of B"):
        Z.propose_arm("arm", "sequence", steps=steps)
    assert Z._pending == {}



def seq_points(*names):
    out = []
    for n in names:
        if n in ("close", "open"):
            out.append({"action": "gripper", "gripper_action": n})
        else:
            p, h = n.split()
            out.append({"action": "go_to_point", "point": p, "height": h})
    return out


def test_the_round_trip_proposed_by_the_model_on_1_dec_is_sent_back_to_the_model(tb):
    """1 Dec: "take the object in A, move it to B and release it, then take it again and bring it back to A": the
    model went down to A without passing above it, and took the object again in A, where it was not."""
    tb.attrs = dict(ALL, station_points=dt_points())
    steps = seq_points("A down", "close", "A up", "B up", "B down", "open", "B up",
                       "A up", "A down", "close", "A up", "B up", "B down", "open")
    with pytest.raises(ValueError) as e:
        Z.propose_arm("arm", "sequence", steps=steps)
    assert "step 1: it goes down to A without passing above it first" in str(e.value)
    assert "step 10: the gripper closes at A, but the object was left at B in step 6" in str(e.value)
    assert "To take it again go to B (up), B (down), then close" in str(e.value)
    assert "call arm_command again" in str(e.value) and Z._pending == {}


def test_a_correct_round_trip_has_no_warning(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    steps = seq_points("A up", "A down", "close", "A up", "B up", "B down", "open", "B up",
                       "B down", "close", "B up", "A up", "A down", "open", "A up")
    assert not Z.propose_arm("arm", "sequence", steps=steps)["data"]["warning"]



# ---------------------------------------------------------------- 1 Dec: the Alarms section

def test_the_alarms_section_lists_the_thresholds(tb):
    tb.attrs = dict(J2, dt_j2={"unit": "°"})
    rows = Z.alarms_list("arm")
    assert rows == [{"quantity": "j2", "unit": "°", "min": 0, "max": 85, "threshold_min": 10, "threshold_max": 75,
                     "source_min": None, "source_max": None}]


def test_a_threshold_set_by_the_operator_is_written_with_its_source(tb):
    tb.attrs = dict(J2)
    out = Z.alarm_set("arm", "j2", "min", "5")
    body = [b for p, b in tb.posts if p.endswith("/attributes/SERVER_SCOPE")][-1]
    assert out["value"] == 5 and out["before"] == 10 and body["j2_alarm_min"] == 5
    assert body["j2_alarm_min_fonte"].startswith("operator, Alarms section")


@pytest.mark.parametrize("key, bound, value, text", [
    ("j2", "min", -1, "below the minimum limit"), ("j2", "max", 86, "above the maximum limit"),
    ("j2", "min", 75, "must stay below the other threshold"), ("j2", "max", "x", "must be a number"),
    ("j1", "min", 0, "has no 'min' alarm")])
def test_a_wrong_threshold_is_refused(tb, key, bound, value, text):
    tb.attrs = dict(J2)
    with pytest.raises(ValueError, match=text):
        Z.alarm_set("arm", key, bound, value)


# 2 Dec: the Go button of the Points tab: a sequence to confirm, "down" passes through "up"
def test_go_to_a_point_is_a_proposal_and_down_passes_above(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    act = Z.propose_go_point("arm", "B", "down")
    assert [p["name"] for p in act["data"]["params"]["steps"]] == ["B up", "B down"] and rpcs(tb) == []
    assert Z.confirm(act["id"], True)[0] and rpcs(tb) == ["sequence"]
    assert [p["name"] for p in Z.propose_go_point("arm", "A", "up")["data"]["params"]["steps"]] == ["A up"]


def test_go_to_a_missing_point_is_not_proposed(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    with pytest.raises(ValueError, match="not in the DT"):
        Z.propose_go_point("arm", "Z", "up")
    with pytest.raises(ValueError, match="up or down"):
        Z.propose_go_point("arm", "A", "middle")


def test_a_station_with_movements_only_tells_the_bridge(tb):
    tb.attrs = dict(ALL, station_points=dt_points())
    act = Z.propose_arm("arm", "start_cycle", cycles=4, start_from="A", to_point="B", use_gripper=False)
    assert act["data"]["params"]["gripper"] is False and "Movements only" in act["description"]
    assert not any("gripper" in x for x in act["data"]["steps_text"])
    act2 = Z.propose_arm("arm", "start_cycle", cycles=2, start_from="A", to_point="B")
    assert "gripper" not in act2["data"]["params"] and act2["data"]["steps_text"].count("go to B (up)") == 3   # not 4: the repeated "B up" is gone


def test_the_maintenance_is_a_proposal_that_moves_nothing(tb):
    act = Z.propose_arm("arm", "maintenance_done")
    assert act["data"]["method"] == "maintenance_done" and "does not move" in act["description"] and rpcs(tb) == []
    assert Z.confirm(act["id"], True)[0] and rpcs(tb) == ["maintenance_done"]


def test_use_gripper_given_as_a_string_is_read_as_a_boolean(tb):
    """4 Dec 2026: a model sent use_gripper as the string 'False': it means no gripper, not a true value."""
    tb.attrs = dict(ALL, station_points=dt_points())
    for value, grip in (("False", False), ("false", False), ("True", True), (False, False), (None, True)):
        act = Z.propose_arm("arm", "transfer", start_from="A", to_point="B", use_gripper=value)
        assert act["data"]["params"].get("gripper", True) is grip, value
        Z.confirm(act["id"], False)
