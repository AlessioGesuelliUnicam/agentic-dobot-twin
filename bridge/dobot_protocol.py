"""Dobot Magician communication protocol: the few commands the bridge needs.

From the Dobot Magician Communication Protocol V1.1.5 (2019-08-05), in manuals/:
  - serial port 115200 bit/s, 8 data bits, 1 stop bit, no parity (p. 1, Table 1);
  - packet: header 0xAA 0xAA, Len = 2 + n (ID, Ctrl and the n bytes of the parameters), payload
    (ID, Ctrl, Params), checksum (p. 3, Table 3);
  - checksum: 2's complement of the sum of the payload bytes, so that payload + checksum = 0 modulo 256
    (p. 2: "assuming the result R is 0x0A ... 0xF6", which is exactly the checksum of GetPose);
  - Ctrl: bit 0 = rw, bit 1 = isQueued (p. 3); parameters in little endian (p. 2);
  - GetDeviceVersion: ID 2, returns 3 x uint8 (major, minor, revision) (p. 5, Tables 11-12);
  - GetPose: ID 10, returns 8 x float32: x, y, z, r and the angles of the 4 joints (p. 8, Tables 21-22,
    Program 2).
Read commands (rw = 0) for the telemetry. Also a few commands that move or stop the arm, used by the
bridge only when started with --commands and only on request of the chat, after the operator confirmed:
  - SetHOMECmd: ID 31, rw 1, queued, params HOMECmd = uint32 reserved (p. 12, Table 35, Program 4); the default home
    position is (0°, 45°, 45°, 0°) (p. 10);
  - SetPTPCommonParams: ID 83, rw 1, params 2 x float32 velocityRatio, accelerationRatio (p. 29, Table 97, Program 16);
  - SetPTPCmd: ID 84, rw 1, queued, params uint8 ptpMode + 4 x float32 (p. 30, Table 101, Program 17); ptpMode 4 is
    MOVJ_ANGLE, "(x,y,z,r) is the target point in Joint coordinate system" (p. 30);
  - SetQueuedCmdStartExec 240, SetQueuedCmdStopExec 241, SetQueuedCmdForceStopExec 242, SetQueuedCmdClear 245,
    all rw 1, not queued, no params (pp. 60-63, Tables 199-210).
A queued command answers with uint64 queuedCmdIndex (Table 36, Table 102).
The pneumatic gripper of the pick-and-place station (bridge/station.py):
  - SetEndEffectorGripper: ID 63, rw 1, params uint8 isCtrlEnable (1 = air pump on), uint8 isGripped (1 = closed)
    (p. 19, Table 63); GetEndEffectorGripper: ID 63, rw 0, returns the same two bytes (Table 66). Tried on the real
    arm (firmware 3.7.0): open, close and pump off work, the state read back matches.
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import struct

HEADER = b"\xaa\xaa"
ID_DEVICE_VERSION = 2
ID_GET_POSE = 10
POSE_KEYS = ["x", "y", "z", "r", "j1", "j2", "j3", "j4"]
ID_HOME = 31
ID_PTP_COMMON = 83
ID_PTP = 84
MOVJ_ANGLE = 4
ID_QUEUE_START, ID_QUEUE_STOP, ID_QUEUE_FORCE_STOP, ID_QUEUE_CLEAR = 240, 241, 242, 245
ID_GRIPPER = 63
HOME_POSE = (0.0, 45.0, 45.0, 0.0)          # default home position, p. 10


def checksum(payload: bytes) -> int:
    """The checksum of a packet, as defined by the Communication Protocol: the byte that, added to the sum of
    all the payload bytes, gives 0 modulo 256 (the two's complement of the sum).

    Example from the manual: a payload whose bytes add up to 0x0A gives the checksum 0xF6, because 0x0A +
    0xF6 = 0x100.
    """
    return (256 - sum(payload) % 256) % 256


def packet(cmd_id: int, params: bytes = b"", rw: int = 0, queued: int = 0) -> bytes:
    """Build a complete packet for the arm: header 0xAA 0xAA, length, payload, checksum.

    The payload is the command id, one control byte (bit 0 = rw, 1 to write a value, 0 to read it; bit 1 =
    queued, 1 to put the command in the queue of the arm) and then the parameters.
    """
    payload = bytes([cmd_id, (rw & 1) | ((queued & 1) << 1)]) + params
    return HEADER + bytes([len(payload)]) + payload + bytes([checksum(payload)])


def read_packet(ser, expected_id: int, max_bytes: int = 512):
    """Reads from the serial port until a valid packet with that ID arrives.
    Returns its params (bytes), or None after a timeout or `max_bytes` without one."""
    seen = 0
    while seen < max_bytes:
        b = ser.read(1)
        if not b:
            return None                       # timeout of the port
        seen += 1
        if b != b"\xaa":
            continue
        if ser.read(1) != b"\xaa":
            continue
        ln = ser.read(1)
        if not ln:
            return None
        payload = ser.read(ln[0])
        chk = ser.read(1)
        if len(payload) != ln[0] or not chk or len(payload) < 2:
            return None
        if (sum(payload) + chk[0]) % 256 != 0:
            continue                          # damaged packet: look for the next header
        if payload[0] == expected_id:
            return payload[2:]
    return None


def get_pose(ser):
    """The pose of the arm as {x, y, z, r, j1..j4}, or None if it did not answer."""
    ser.reset_input_buffer()
    ser.write(packet(ID_GET_POSE))
    params = read_packet(ser, ID_GET_POSE)
    if params is None or len(params) != 32:
        return None
    return {k: round(v, 2) for k, v in zip(POSE_KEYS, struct.unpack("<8f", params))}


def get_version(ser):
    """Firmware version "major.minor.revision", or None.

    Protocol V1.1.5 p. 5, Table 12: 3 bytes. The arm of the laboratory answers with 14 bytes
    (03 07 00 01 00 00 00 00 00 00 03 07 00 00): the first 3 are read as in Table 12, the others are not
    described in that protocol and are ignored."""
    ser.reset_input_buffer()
    ser.write(packet(ID_DEVICE_VERSION))
    params = read_packet(ser, ID_DEVICE_VERSION)
    if params is None or len(params) < 3:
        return None
    return ".".join(str(x) for x in params[:3])


# ---------------------------------------------------------------- commands that move or stop the arm

def command(ser, cmd_id, params=b"", queued=0):
    """Sends a write command and waits for its answer; True if the arm answered."""
    ser.reset_input_buffer()
    ser.write(packet(cmd_id, params, rw=1, queued=queued))
    return read_packet(ser, cmd_id) is not None


def stop(ser):
    """Stops the movement at once and empties the queue, then starts the queue again for the next commands."""
    ok = command(ser, ID_QUEUE_FORCE_STOP)
    ok = command(ser, ID_QUEUE_CLEAR) and ok
    return command(ser, ID_QUEUE_START) and ok


def home(ser):
    """Homing (SetHOMECmd): the arm goes to the home position stored in its firmware (SetHOMEParams), (0, 45, 45, 0)
    by default (Protocol p. 10). The arm of the laboratory: (x 209.7, y 0, z 100, r 0), about J2 3, J3 14."""
    command(ser, ID_QUEUE_START)
    return command(ser, ID_HOME, struct.pack("<I", 0), queued=1)


def move_joints(ser, j1, j2, j3, j4, speed=20):
    """Joint move (SetPTPCmd, MOVJ_ANGLE) to the four angles, with velocity and acceleration at `speed` %."""
    command(ser, ID_QUEUE_START)
    if not command(ser, ID_PTP_COMMON, struct.pack("<2f", speed, speed)):
        return False
    return command(ser, ID_PTP, struct.pack("<B4f", MOVJ_ANGLE, j1, j2, j3, j4), queued=1)


# ---------------------------------------------------------------- the gripper

def set_gripper(ser, pump, closed):
    """SetEndEffectorGripper, not queued (it acts at once): pump on/off, gripper closed/open."""
    return command(ser, ID_GRIPPER, bytes([1 if pump else 0, 1 if closed else 0]))


def get_gripper(ser):
    """{"pump": bool, "closed": bool}, or None if the arm did not answer."""
    ser.reset_input_buffer()
    ser.write(packet(ID_GRIPPER))
    params = read_packet(ser, ID_GRIPPER)
    if params is None or len(params) < 2:
        return None
    return {"pump": bool(params[0]), "closed": bool(params[1])}
