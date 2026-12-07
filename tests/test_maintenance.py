"""2 Dec 2026: grips of the gripper since the last maintenance, kept by the bridge (the maintenance scenario)."""
import maintenance as M
import dobot_bridge as BR


def test_a_grip_is_a_passage_from_open_to_closed_and_survives_a_restart(tmp_path):
    path = str(tmp_path / "m.json")
    c = M.Counter(path)
    assert c.telemetry() == {"gripper_grips": 0} and c.telemetry() == {}      # sent once at the start
    for closed in (True, True, False, True, True, False, False, True):          # the first reading counts nothing
        c.seen(closed)
    assert c.grips == 2 and c.telemetry() == {"gripper_grips": 2}
    c2 = M.Counter(path)                                                         # a restart of the bridge
    assert c2.grips == 2


def test_the_maintenance_puts_the_count_back_to_zero(tmp_path):
    c = M.Counter(str(tmp_path / "m.json"))
    c.seen(False); c.seen(True); c.telemetry()
    r = BR.handle_command(None, "maintenance_done", {}, None, c)
    assert r["ok"] and "they were 1" in r["message"] and c.grips == 0
    t = c.telemetry()
    assert t["gripper_grips"] == 0 and t["maintenance_last"]
    assert not BR.handle_command(None, "maintenance_done", {}, None, None)["ok"]


def test_one_file_per_device():
    assert M.file_for("Dobot Magician (real arm)") != M.file_for("Dobot Magician (emulated arm)")
    assert M.file_for("Dobot Magician (real arm)").endswith("maintenance_dobot_magician_real_arm.json")
