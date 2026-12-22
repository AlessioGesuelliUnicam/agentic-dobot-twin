"""Bridge between the real Dobot Magician (USB) and its DT in ThingsBoard (MQTT).

Every --interval seconds it asks the arm its pose (GetPose of the Communication Protocol V1.1.5, see
dobot_protocol.py) and the state of the gripper (GetEndEffectorGripper), and sends them to ThingsBoard as telemetry:
x, y, z, r, j1, j2, j3, j4, gripper, pump, with the keys of the station and of the maintenance counter when they
change. If the arm or ThingsBoard is lost, it tries again without stopping.

By default it only reads. With --commands it also accepts the commands of the chat (two-way RPC, sent only after the
operator confirmed): stop, home, move_joint, gripper, start_station, sequence and maintenance_done (handle_command).
The chat checks every target against the limits of the DT; the bridge checks it again against the limits of the
arm, whatever the DT says: J1 -90/90, J2 0/85, J3 -10/90 from the ALARM Description V1.0.1, p. 7 (Table 3.4);
J4 -150/150 measured on the real arm (firmware 3.7.0), because there the -90/90 of Table 3.4 does not hold for J4.

The data go to the device "Dobot Magician (real arm)", a copy of a DT built by the building agent (same profile:
alarm rules and calculated fields; same attributes: meanings, units, limits, sources), so that the data of
different arms are not mixed. The first time, create it with --create-from.

    python bridge/dobot_bridge.py --test                    # one pose, printed; nothing is sent
    python bridge/dobot_bridge.py --print-only                   # poses printed every second; nothing is sent
    python bridge/dobot_bridge.py --create-from "<a DT built by the agent>"   # once
    python bridge/dobot_bridge.py                            # the bridge: poses to ThingsBoard
    python bridge/dobot_bridge.py --port /dev/cu.usbserial-1410 --interval 0.5
    python bridge/dobot_bridge.py --commands                  # also the commands of the chat

Close DobotStudio first: the serial port can be used by one program at a time.
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import argparse
import glob
import json
import os
import sys
import threading
import time

import serial

import dobot_protocol as P
import station as S
import maintenance as M

MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
DEVICE = "Dobot Magician (real arm)"
# names of USB-serial ports on macOS: CH340 (Magician V1), CP210x (V2), others
PORT_PATTERNS = ["/dev/cu.usbserial*", "/dev/cu.wchusbserial*", "/dev/cu.SLAB_USBtoUART*", "/dev/cu.usbmodem*",
                 "/dev/ttyUSB*", "/dev/ttyACM*"]


# limits of the joints checked by the bridge before every move.
# J1-J3: ALARM Description V1.0.1 p. 7, Table 3.4 ("Inverse resolve limitation alarm"); not measured, and the alarm
# thresholds of the DT are stricter anyway.
# J4: measured on the real arm, firmware 3.7.0: jogging and PTP MOVJ_ANGLE
# reach -150/150 with no alarm, so the -90/90 of Table 3.4 does not hold for J4; -150/150 is also the value of the
# User Manual V1.2.4, p. 17. Decision of the author: the bridge uses the measured limit.
FIRMWARE_LIMITS = {"j1": (-90, 90), "j2": (0, 85), "j3": (-10, 90), "j4": (-150, 150)}
SPEED = 20      # % of the maximum velocity and acceleration for the commanded moves
GRIPPER = {"open": (True, False), "close": (True, True), "off": (False, False)}   # pump, closed


def handle_command(arm, method, params, station=None, counter=None):
    """Executes one command of the chat on the arm; returns {"ok", "message", "pose"}.
    Called with the lock of the serial port held. Also the gripper ("gripper") and the pick-and-place
    station ("start_station"); "stop" also stops the station; while the station runs, no other move is accepted."""
    params = params or {}
    if method == "stop":
        cycle = station.stop() if station is not None else False     # before the stop: no new step after it
        ok = P.stop(arm)
        # decision of the author after the laboratory: a stop also switches the air pump off (everything
        # stopped and without energy; an object held may fall)
        pump_off = P.set_gripper(arm, False, False)
        msg = ("arm stopped" + (", station/sequence stopped" if cycle else "") +
               (", air pump off" if pump_off else ", the air pump did not answer")) if ok \
            else "the arm did not answer the stop"
        return {"ok": ok, "message": msg, "pose": P.get_pose(arm)}
    if method == "maintenance_done":         # the operator recorded a maintenance: grips back to 0 (the arm does not move)
        if counter is None:
            return {"ok": False, "message": "the maintenance counter is not available in this bridge"}
        before = counter.reset()
        return {"ok": True, "message": f"maintenance recorded: grips of the gripper back to 0 (they were {before})"}
    if station is not None and station.running and method in ("home", "move_joint", "gripper", "start_station", "sequence"):
        return {"ok": False, "message": "the station or a sequence is running: stop it first (Stop)"}
    if method == "gripper":
        what = str(params.get("action", "")).lower()
        if what not in GRIPPER:
            return {"ok": False, "message": "action must be open, close or off"}
        pump, closed = GRIPPER[what]
        ok = P.set_gripper(arm, pump, closed)
        if ok and what == "open":          # once open the gripper stays open, the pump is switched off
            time.sleep(S.OPEN_S)
            ok = P.set_gripper(arm, False, False)
        return {"ok": ok, "message": {"open": "gripper open, air pump off", "close": "gripper closed (air pump on)",
                                        "off": "air pump off"}[what] if ok else "the arm did not accept the command"}
    if method == "start_station":
        if station is None:
            return {"ok": False, "message": "the station is not available in this bridge"}
        return station.start(params.get("cycles"), str(params.get("from") or "A"), points=params.get("points"),
                             dest=params.get("to"), speed=params.get("speed"), gripper=params.get("gripper", True))
    if method == "sequence":
        if station is None:
            return {"ok": False, "message": "sequences are not available in this bridge"}
        return station.start_sequence(params.get("steps"), speed=params.get("speed"))
    if method == "home":
        ok = P.home(arm)
        return {"ok": ok, "message": "homing: the arm is going to the home position stored in its firmware" if ok
                else "the arm did not accept the command", "pose": P.get_pose(arm)}
    if method == "move_joint":
        j, angle = str(params.get("joint", "")).lower(), params.get("angle")
        if j not in FIRMWARE_LIMITS or isinstance(angle, bool) or not isinstance(angle, (int, float)):
            return {"ok": False, "message": "joint (j1-j4) and angle (number) are needed"}
        lo, hi = FIRMWARE_LIMITS[j]
        if not lo <= angle <= hi:
            return {"ok": False, "message": f"{angle}° is outside the firmware limits of {j} ({lo}/{hi}°)"}
        now = P.get_pose(arm)
        if now is None:
            return {"ok": False, "message": "I cannot read the current pose"}
        target = [now[k] for k in ("j1", "j2", "j3", "j4")]
        target[int(j[1]) - 1] = float(angle)
        ok = P.move_joints(arm, *target, speed=SPEED)
        return {"ok": ok, "message": f"{j} towards {angle}° at {SPEED}% of the speed" if ok
                else "the arm did not accept the command", "pose": now}
    return {"ok": False, "message": f"unknown command: {method}"}


def find_port():
    """Find the serial port of the arm among the USB ports of the computer and return its name.

    It looks for every port whose name matches PORT_PATTERNS (the usual names of the USB-serial chips). If
    there is none, or more than one, it stops with a message: with more than one, the port must be given
    with --port.
    """
    ports = sorted({p for pat in PORT_PATTERNS for p in glob.glob(pat)})
    if not ports:
        sys.exit("No USB serial port found. Is the arm connected and on? "
                 "Compare `ls /dev/cu.*` before and after connecting it; if nothing appears, the driver "
                 "of the USB chip is needed (CH340 on the V1, CP210x on the V2).")
    if len(ports) > 1:
        sys.exit("Several USB serial ports: choose the one of the arm with --port\n  " + "\n  ".join(ports))
    return ports[0]


def open_arm(port):
    """Open the serial port of the arm with the settings of the Communication Protocol: 115200 baud, 8 data
    bits, no parity, 1 stop bit (8N1), and a timeout of 1 s on every read.
    """
    # exclusive, so a second program on the same port (DobotLink, a test script) gets an error instead of
    # mixing its packets with those of the bridge
    return serial.Serial(port, 115200, bytesize=8, parity="N", stopbits=1, timeout=1, exclusive=True)


def create_lab_device(source_name, name):
    """Device `name` on the profile of `source_name`, with its server attributes."""
    import thingsboard as C
    c = C.client()
    src = c.get("/api/tenant/devices", params={"deviceName": source_name})
    if src.status_code != 200 or not src.text:
        sys.exit(f"Device '{source_name}' not found.")
    src = src.json()
    old = c.get("/api/tenant/devices", params={"deviceName": name})
    if old.status_code == 200 and old.text:
        sys.exit(f"The device '{name}' already exists: I do not touch it.")
    dev = C.check(c.post("/api/device", json={"name": name, "type": src["type"],
                                              "label": f"real arm; DT copied from '{source_name}'"}),
                  "Creation of the device")
    attrs = C.check(c.get(f"/api/plugins/telemetry/DEVICE/{src['id']['id']}/values/attributes/SERVER_SCOPE"),
                    "Reading the attributes")
    C.check(c.post(f"/api/plugins/telemetry/DEVICE/{dev['id']['id']}/attributes/SERVER_SCOPE",
                   json={x["key"]: x["value"] for x in attrs}), "Copy of the attributes")
    print(f"Device '{name}' created on the profile '{src['type']}', {len(attrs)} attributes copied from '{source_name}'.")


def mqtt_client(name, on_command=None):
    """Connect to ThingsBoard over MQTT as the device called name, and return the client.

    Steps: find the device and its access token through the REST API; create an MQTT client that logs in
    with that token; if on_command is given, subscribe to the RPC requests of the device, so that the
    commands of the chat arrive here; connect in the background (loop_start), which also reconnects by
    itself if ThingsBoard goes away.
    """
    import paho.mqtt.client as mqtt
    import thingsboard as C
    c = C.client()
    dev = c.get("/api/tenant/devices", params={"deviceName": name})
    if dev.status_code != 200 or not dev.text:
        sys.exit(f"Device '{name}' not found: create it with --create-from \"<a DT built by the agent>\".")
    token = C.access_token(c, dev.json()["id"]["id"])
    m = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    m.username_pw_set(token)
    m.reconnect_delay_set(1, 30)
    if on_command:
        def on_connect(client, userdata, flags, reason, props):    # also after every reconnection
            """Called at every (re)connection: subscribe again to the RPC requests, otherwise the
            commands would stop arriving after a reconnection.
            """
            client.subscribe("v1/devices/me/rpc/request/+", qos=1)

        def on_message(client, userdata, msg):
            """Called for every RPC request from ThingsBoard: run the command and publish the answer.

            The last part of the topic is the request id, which the answer must carry. Any error
            is turned into an answer with ok false, so that the chat always gets a reply instead
            of waiting until its timeout.
            """
            req = msg.topic.rsplit("/", 1)[-1]
            try:
                body = json.loads(msg.payload or b"{}")
                out = on_command(body.get("method"), body.get("params"))
            except Exception as e:  # noqa: BLE001  (bad request, port lost: the chat must get an answer)
                out = {"ok": False, "message": f"error in the bridge: {e}"}
            print(f"{time.strftime('%H:%M:%S')} command {msg.payload.decode(errors='replace')[:120]}: {out}", flush=True)
            client.publish(f"v1/devices/me/rpc/response/{req}", json.dumps(out), qos=1)
        m.on_connect, m.on_message = on_connect, on_message
    m.connect_async(MQTT_HOST, 1883)
    m.loop_start()            # reconnects by itself if ThingsBoard goes away
    return m


def fmt(p):
    """Write a pose as one line of text, for example 'x=200.1 y=0.0 z=40.2 ...'."""
    return " ".join(f"{k}={v}" for k, v in p.items())


def main():
    """Read the options, open the arm and run the bridge until Ctrl+C.

    Steps: --create-from only creates the device of the laboratory and exits; otherwise find and open the
    serial port and read the firmware version; --test reads one pose and exits. Then, every --interval
    seconds: read pose, gripper and pump from the arm, add the grip counter and the state of the station,
    and send everything to ThingsBoard as telemetry (or print it with --print-only). If the port is lost,
    it closes it and tries to open it again every 5 s; if ThingsBoard is not reachable, the poses wait in
    the queue of the MQTT client.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", help="serial port of the arm (default: found by itself)")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between two readings (default 1)")
    ap.add_argument("--device", default=DEVICE, help=f"device in ThingsBoard (default '{DEVICE}')")
    ap.add_argument("--test", action="store_true", help="reads one pose, prints it and exits; sends nothing")
    ap.add_argument("--print-only", action="store_true", help="prints the poses without sending them")
    ap.add_argument("--create-from", metavar="SOURCE_DEVICE", help="creates the device of the laboratory copying this DT and exits")
    ap.add_argument("--commands", action="store_true",
                    help="accepts the commands of the chat (stop, home, joints, gripper, station, sequences); without it, read only")
    a = ap.parse_args()

    if a.create_from:
        create_lab_device(a.create_from, a.device)
        return

    port = a.port or find_port()
    if not os.path.exists(port):
        sys.exit(f"The port {port} does not exist: run without --port, or look at `ls /dev/cu.*`.")
    try:
        arm = open_arm(port)
    except serial.SerialException as e:
        sys.exit(f"I cannot open {port}: {e}\n(is DobotLink or DobotStudio still open?)")
    time.sleep(0.5)
    version = P.get_version(arm)
    print(f"Arm on {port}, firmware {version or 'not read'}.", flush=True)

    if a.test:
        p = P.get_pose(arm)
        if p is None:
            sys.exit("No answer to GetPose: check port, power and that DobotLink/DobotStudio is closed.")
        print("Pose:", fmt(p))
        print("Compare it with the one shown by DobotLab/DobotStudio (same arm, arm still).")
        return

    # Only one thread at a time may talk to the arm: a packet of a command in the middle of the GetPose of the loop
    # would mix the two answers.
    lock = threading.Lock()            # the pose loop, the commands and the station share the serial port
    holder = {"arm": arm}
    station = S.Station(holder, lock, FIRMWARE_LIMITS, SPEED) if a.commands else None
    counter = M.Counter(M.file_for(a.device))   # grips since the last maintenance, one file per device

    def on_command(method, params):
        """Run one command of the chat while holding the lock, so that the command and the reading of the
        pose never use the serial port at the same time.
        """
        with lock:
            return handle_command(holder["arm"], method, params, station, counter)
    m = None if a.print_only else mqtt_client(a.device, on_command if a.commands else None)
    if a.commands and m is not None:
        print("Chat commands ON: stop, home, move_joint, gripper, station between points, sequences (limits of the bridge, speed "
              f"{SPEED}%).", flush=True)
    sent, missed = 0, 0
    print(("Printing" if a.print_only else f"Sending to '{a.device}'") + f" one pose every {a.interval} s. Ctrl+C to stop.",
          flush=True)
    try:
        # The loop of the bridge: one reading of the arm and one message to ThingsBoard per interval.
        while True:
            t0 = time.time()
            try:
                with lock:
                    p = P.get_pose(arm)
                    g = P.get_gripper(arm) if p is not None else None
                if g is not None:              # the gripper and the station, for the DT of the use case
                    p.update(gripper=1 if g["closed"] else 0, pump=1 if g["pump"] else 0)
                    counter.seen(g["closed"])
                    p.update(counter.telemetry())
                if p is not None and station is not None:
                    p.update(station.telemetry())
                    if station.error:
                        print(f"Station stopped: {station.error}", flush=True)
                        station.error = None
            except Exception as e:  # noqa: BLE001  (SerialException, OSError, termios.error: port lost)
                p = None
                print(f"Port lost ({e}): retrying in 5 s...", flush=True)
                try:
                    arm.close()
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(5)
                try:
                    arm = open_arm(port)
                    holder["arm"] = arm
                    print("Port reopened.", flush=True)
                except Exception:  # noqa: BLE001
                    continue
            if p is None:
                missed += 1
                if missed in (1, 10) or missed % 60 == 0:
                    print(f"No answer from the arm ({missed} in a row).", flush=True)
            else:
                missed = 0
                ts = int(time.time() * 1000)
                if m is None:
                    print(time.strftime("%H:%M:%S"), fmt(p), flush=True)
                else:
                    m.publish("v1/devices/me/telemetry", json.dumps({"ts": ts, "values": p}), qos=1)
                    sent += 1
                    if not m.is_connected():
                        print("ThingsBoard not reachable: the pose stays in the queue until it is back.", flush=True)
                    if sent % 60 == 1:
                        print(f"{time.strftime('%H:%M:%S')} sent {sent} poses; last: {fmt(p)}", flush=True)
            # Sleep only for the rest of the interval: the time spent reading and sending is subtracted, so that the
            # poses keep the same rhythm.
            time.sleep(max(0.0, a.interval - (time.time() - t0)))
    except KeyboardInterrupt:
        print(f"\nStopped. Poses sent: {sent}.")
    finally:
        if m is not None:
            m.loop_stop()
            m.disconnect()
        arm.close()


if __name__ == "__main__":
    main()
