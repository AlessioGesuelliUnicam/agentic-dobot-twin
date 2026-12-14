"""The bridge to the arm: the packets of the Dobot Communication Protocol V1.1.5 and the second check of the
commands against the firmware limits (ALARM Description V1.0.1, p. 7, Table 3.4)."""
import struct

import pytest

import dobot_protocol as P
import dobot_bridge as BR


class FakeSerial:
    """A serial port that gives back the bytes prepared by the test and records what is written."""

    def __init__(self, data=b""):
        self.data, self.written = bytearray(data), []

    def read(self, n=1):
        out, self.data = bytes(self.data[:n]), self.data[n:]
        return out

    def write(self, b):
        self.written.append(bytes(b))

    def reset_input_buffer(self):
        pass


def answer(cmd_id, params=b""):
    """What the arm sends back: same packet shape, the parameters of the answer."""
    return P.packet(cmd_id, params)


# ---------------------------------------------------------------- packets

def test_get_pose_packet_is_the_one_of_the_protocol():
    assert P.packet(P.ID_GET_POSE) == bytes.fromhex("AAAA020A00F6")     # p. 2: checksum 0xF6


@pytest.mark.parametrize("cmd_id, params, rw, queued", [
    (P.ID_HOME, struct.pack("<I", 0), 1, 1),
    (P.ID_PTP_COMMON, struct.pack("<2f", 20, 20), 1, 0),
    (P.ID_PTP, struct.pack("<B4f", P.MOVJ_ANGLE, 0, 45, 45, 0), 1, 1),
    (P.ID_QUEUE_FORCE_STOP, b"", 1, 0),
])
def test_packets_have_header_length_ctrl_and_checksum(cmd_id, params, rw, queued):
    pk = P.packet(cmd_id, params, rw=rw, queued=queued)
    assert pk[:2] == b"\xaa\xaa"
    assert pk[2] == 2 + len(params)
    payload = pk[3:-1]
    assert payload[0] == cmd_id and payload[1] == (rw | queued << 1)
    assert (sum(payload) + pk[-1]) % 256 == 0


def test_command_ids_of_the_protocol():
    assert (P.ID_HOME, P.ID_PTP_COMMON, P.ID_PTP, P.MOVJ_ANGLE) == (31, 83, 84, 4)
    assert (P.ID_QUEUE_START, P.ID_QUEUE_FORCE_STOP, P.ID_QUEUE_CLEAR) == (240, 242, 245)


# ---------------------------------------------------------------- reading the answers

POSE = (200.0, 0.0, 50.0, 0.0, 0.0, 45.0, 45.0, 0.0)


def test_get_pose_reads_the_eight_values():
    ser = FakeSerial(answer(P.ID_GET_POSE, struct.pack("<8f", *POSE)))
    assert P.get_pose(ser) == dict(zip(P.POSE_KEYS, POSE))
    assert ser.written == [P.packet(P.ID_GET_POSE)]


def test_a_damaged_packet_is_skipped():
    bad = bytearray(answer(P.ID_GET_POSE, struct.pack("<8f", *POSE)))
    bad[-1] ^= 0xFF                                                     # wrong checksum
    ser = FakeSerial(b"\x00\x13" + bytes(bad) + answer(P.ID_GET_POSE, struct.pack("<8f", *POSE)))
    assert P.get_pose(ser) == dict(zip(P.POSE_KEYS, POSE))


def test_an_answer_to_another_command_is_skipped():
    ser = FakeSerial(answer(P.ID_HOME, b"\x01" * 8) + answer(P.ID_GET_POSE, struct.pack("<8f", *POSE)))
    assert P.get_pose(ser)["j2"] == 45.0


def test_no_answer_gives_none():
    assert P.get_pose(FakeSerial()) is None


def test_version_of_3_bytes_as_in_table_12():
    assert P.get_version(FakeSerial(answer(P.ID_DEVICE_VERSION, bytes([3, 7, 0])))) == "3.7.0"


def test_version_of_14_bytes_of_the_real_arm():
    """1 Dec 2026: the arm of the laboratory answers with 14 bytes; the first 3 are those of Table 12."""
    raw = bytes.fromhex("0307000100000000000003070000")
    assert P.get_version(FakeSerial(answer(P.ID_DEVICE_VERSION, raw))) == "3.7.0"


# ---------------------------------------------------------------- the commands of the chat in the bridge

@pytest.fixture
def arm(monkeypatch):
    moves = []
    monkeypatch.setattr(BR.P, "get_pose", lambda a: {"j1": 10.0, "j2": 45.0, "j3": 45.0, "j4": 0.0})
    monkeypatch.setattr(BR.P, "move_joints", lambda a, *t, speed: moves.append((t, speed)) or True)
    monkeypatch.setattr(BR.P, "stop", lambda a: moves.append("stop") or True)
    monkeypatch.setattr(BR.P, "home", lambda a: moves.append("home") or True)
    monkeypatch.setattr(BR.P, "set_gripper", lambda a, pump, closed: moves.append(("gripper", pump, closed)) or True)
    return moves


def test_one_joint_moves_and_the_others_stay(arm):
    out = BR.handle_command(None, "move_joint", {"joint": "j2", "angle": 60})
    assert out["ok"] and arm == [((10.0, 60.0, 45.0, 0.0), BR.SPEED)]


@pytest.mark.parametrize("joint, angle", [("j1", 91), ("j2", -1), ("j2", 86), ("j3", -11), ("j4", 151), ("j4", -151)])
def test_angles_outside_the_firmware_limits_never_reach_the_arm(arm, joint, angle):
    out = BR.handle_command(None, "move_joint", {"joint": joint, "angle": angle})
    assert not out["ok"] and "firmware limits" in out["message"]
    assert arm == []


def test_firmware_limits_table_3_4_for_j1_j3_and_measured_for_j4():
    """J1-J3: ALARM Description V1.0.1, p. 7, Table 3.4; J4: measured on the real arm on 1 Dec 2026 (firmware 3.7.0)."""
    assert BR.FIRMWARE_LIMITS == {"j1": (-90, 90), "j2": (0, 85), "j3": (-10, 90), "j4": (-150, 150)}


def test_j4_at_100_reaches_the_arm(arm):
    """1 Dec 2026: J4 at 100 deg was refused by the old limit of Table 3.4; the real arm accepts it."""
    out = BR.handle_command(None, "move_joint", {"joint": "j4", "angle": 100})
    assert out["ok"] and arm == [((10.0, 45.0, 45.0, 100.0), BR.SPEED)]


@pytest.mark.parametrize("params", [{"joint": "j5", "angle": 10}, {"joint": "j2"}, {"joint": "j2", "angle": "60"},
                                    {"joint": "j2", "angle": True}])
def test_bad_parameters_are_refused(arm, params):
    assert not BR.handle_command(None, "move_joint", params)["ok"] and arm == []


def test_stop_home_and_unknown(arm):
    out = BR.handle_command(None, "stop", {})
    assert out["ok"] and "air pump off" in out["message"]
    assert BR.handle_command(None, "home", {})["ok"]
    assert not BR.handle_command(None, "off", {})["ok"]
    assert arm == ["stop", ("gripper", False, False), "home"]          # 1 Dec: the stop also switches the pump off
