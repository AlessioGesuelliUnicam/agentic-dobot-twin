"""Actions of the chat (category 2: the LLM reads the DT to answer OR TO ACT).

Two kinds of action, both on the device the chat is reading:
  - alarms: take an active alarm in charge (acknowledge) or clear it, with the REST API of ThingsBoard;
  - the arm: "stop", "home" (homing), "move_joint" (one joint to an angle), "gripper", "start_station" (the
    pick-and-place station of the use case), "sequence" and "maintenance_done", sent as a two-way RPC to the bridge
    (bridge/dobot_bridge.py, started with --commands), which talks to the arm.

The model never acts by itself: it proposes, the chat shows the proposal with a Confirm and a Cancel button, and only
the click of the operator executes it (POST /action). The only exception is "stop", which stops the arm at once,
because stopping must not wait (it also stops the station). The DT is the fence of the movements: a joint moves
only if the DT has its limits and alarm thresholds, and only inside the limits; a target in the
alarm zone (between threshold and limit) is allowed with a warning on the proposal; without limits in the DT the
movement is refused. The points of the station are checked the same way. The bridge checks again against its limits.
Every action, proposed, confirmed, cancelled or refused, is written in results/actions.jsonl.
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import itertools
import json
import os
import re
import time
from datetime import datetime

LOG = os.path.join("results", "actions.jsonl")
RPC_TIMEOUT_MS = 15000
FRESH_S = 30                     # the arm counts as connected if its last pose is younger than this
PROPOSAL_TTL_S = None            # a proposal not confirmed within this time expired; then, decision of the
                                 # author: no time limit; everything is checked again at the click (pose, limits, points)
JOINTS = ("j1", "j2", "j3", "j4")
_pending = {}                    # id -> proposed action, waiting for the click of the operator
_news = []                       # what happened with the buttons since the last question (told to the model)
_ids = itertools.count(1)


def _client():
    """An HTTP client logged in to ThingsBoard (imported only when an action needs it)."""
    import thingsboard as C
    return C.client()


def _log(**row):
    """Append one event (proposed, confirmed, cancelled, refused, executed...) with its time to
    results/actions.jsonl, the record of every action.
    """
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    row["time"] = datetime.now().isoformat(timespec="seconds")
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _device(c, name):
    """Find a device by name; raise ValueError if it does not exist, so the reason goes back to the model."""
    r = c.get("/api/tenant/devices", params={"deviceName": name})
    if r.status_code != 200 or not r.text:
        raise ValueError(f"the device '{name}' does not exist")
    return r.json()


def _attrs(c, dev_id):
    """The server attributes of a device as a dict: limits, thresholds and the points of the station are read
    from here.
    """
    r = c.get(f"/api/plugins/telemetry/DEVICE/{dev_id}/values/attributes/SERVER_SCOPE")
    return {x["key"]: x["value"] for x in r.json()} if r.status_code == 200 else {}


def _last_pose(c, dev_id):
    """The last value of each joint and its time: {joint: (time in ms, angle)}.

    A key that never received data comes back from ThingsBoard with value null: it is left out, so that it
    counts as 'the arm is not sending data' and not as an angle.
    """
    r = c.get(f"/api/plugins/telemetry/DEVICE/{dev_id}/values/timeseries", params={"keys": ",".join(JOINTS)})
    out = {}
    if r.status_code == 200:
        for k, v in r.json().items():
            # a key that never received data comes back with "value": null (a new twin, before the bridge)
            if v and v[0].get("value") is not None:
                try:
                    out[k] = (int(v[0]["ts"]), float(v[0]["value"]))
                except (TypeError, ValueError):
                    pass
    return out


def _active_alarms(c, dev_id):
    """The alarms of the device that are still active, newest first."""
    r = c.get(f"/api/alarm/DEVICE/{dev_id}", params={"pageSize": 100, "page": 0, "searchStatus": "ACTIVE",
                                                      "sortProperty": "createdTime", "sortOrder": "DESC"})
    return r.json().get("data", []) if r.status_code == 200 else []


def _tell(text):
    """Remember something that happened with the buttons (a confirmation, a stop), with the time, to tell the
    model at the next question (see news()).
    """
    _news.append(f"{datetime.now().strftime('%H:%M:%S')} {text}")


def news():
    """What the operator did with the buttons since the last question, then forgotten (after Confirm and Stop
    the model still said "the proposal is waiting for confirmation": it had not been told)."""
    out = list(_news)
    _news.clear()
    return out


def _propose(kind, device, description, data):
    """Store a proposal waiting for the click and return it.

    The proposal gets an id (a1, a2, ...) and is written in the log. Nothing is executed here: only
    confirm() executes, after the click, and only after checking everything again.
    """
    pid = f"a{next(_ids)}"
    _pending[pid] = {"id": pid, "kind": kind, "device": device, "description": description, "data": data,
                     "created": time.time()}
    _log(event="proposed", **_pending[pid])
    return _pending[pid]


# ---------------------------------------------------------------- proposals (called by the model through the chat)

def propose_alarm(device, name, action):
    """Proposal to acknowledge or clear the active alarm `name` of the device."""
    action = {"acknowledge": "acknowledge", "clear": "clear"}.get(action, action)   # English names for the model
    if action not in ("acknowledge", "clear"):
        raise ValueError("action must be acknowledge or clear")
    c = _client()
    dev = _device(c, device)
    alarms = _active_alarms(c, dev["id"]["id"])
    match = [x for x in alarms if (x.get("name") or x.get("type")) == name]
    if not match:
        names = sorted({x.get("name") or x.get("type") for x in alarms})
        raise ValueError(f"no active alarm '{name}' on the device. Active alarms: {', '.join(names) or 'none'}")
    al = match[0]
    if action == "acknowledge" and al.get("acknowledged"):
        raise ValueError(f"the alarm '{name}' is already acknowledged")
    what = "Acknowledge" if action == "acknowledge" else "Clear"
    return _propose("alarm", device, f"{what} the alarm «{name}» ({al.get('severity')}) on «{device}»",
                    {"alarm_id": al["id"]["id"], "name": name, "action": action})


def check_move(device, joint, angle):
    """((alarm_min, alarm_max), pose, warning). The target must be inside the limits of the DT, limits included.
    Decision of the author after the laboratory: between an alarm threshold and its limit (the alarm
    zone) the move is allowed, but `warning` says which alarm will open and how far the limit is; the operator
    sees it on the proposal before confirming. Without limits or alarm thresholds in the DT: refused, as before."""
    c = _client()
    dev = _device(c, device)
    dev_id = dev["id"]["id"]
    if joint not in JOINTS:
        raise ValueError("the joint must be j1, j2, j3 or j4")
    a = _attrs(c, dev_id)
    lo, hi = a.get(f"{joint}_min"), a.get(f"{joint}_max")
    if lo is None or hi is None:
        raise ValueError(f"the DT has no limits for {joint}: without documented limits I do not move it. "
                         "They must be written in the DT first (update_dt).")
    if a.get(f"{joint}_alarm_min") is None or a.get(f"{joint}_alarm_max") is None:   # no silent fallback
        raise ValueError(f"the DT has the limits of {joint} but not the alarm thresholds: without the margin I do not move it. "
                         "The alarm rules must be added first (update_dt).")
    lo, hi = float(lo), float(hi)
    safe_lo, safe_hi = float(a[f"{joint}_alarm_min"]), float(a[f"{joint}_alarm_max"])
    if not lo <= angle <= hi:
        raise ValueError(f"{angle:g}° is outside the limits of {joint} in the DT ({lo:g}/{hi:g}°)")
    warning = None
    if angle >= safe_hi:      # the alarm rules start at >= threshold (max) and <= threshold (min)
        warning = (f"{angle:g}° is in the alarm zone of {joint} (threshold {safe_hi:g}°, limit {hi:g}°): the alarm "
                   f"«{joint} near maximum» will open; {hi - angle:g}° from the limit")
    elif angle <= safe_lo:
        warning = (f"{angle:g}° is in the alarm zone of {joint} (threshold {safe_lo:g}°, limit {lo:g}°): the alarm "
                   f"«{joint} near minimum» will open; {angle - lo:g}° from the limit")
    pose = _last_pose(c, dev_id)
    if joint not in pose or time.time() * 1000 - pose[joint][0] > FRESH_S * 1000:   # this joint, not any key
        raise ValueError("the arm is not sending data (bridge off or arm disconnected): I cannot move it")
    return (safe_lo, safe_hi), pose, warning


def check_connected(device):
    """The arm must be sending its pose (all four joints, younger than FRESH_S): also for home."""
    c = _client()
    dev = _device(c, device)
    pose = _last_pose(c, dev["id"]["id"])
    now = time.time() * 1000
    if any(j not in pose or now - pose[j][0] > FRESH_S * 1000 for j in JOINTS):
        raise ValueError("the arm is not sending data (bridge off or arm disconnected): I cannot move it")
    return pose


def _zone(a, joint, value):
    """For one joint value against the DT: (refusal or None, warning or None), with the rules of check_move."""
    lo, hi = a.get(f"{joint}_min"), a.get(f"{joint}_max")
    if lo is None or hi is None or a.get(f"{joint}_alarm_min") is None or a.get(f"{joint}_alarm_max") is None:
        return f"the DT has no limits or alarm thresholds for {joint}", None
    lo, hi = float(lo), float(hi)
    t_lo, t_hi = float(a[f"{joint}_alarm_min"]), float(a[f"{joint}_alarm_max"])
    if not lo <= value <= hi:
        return f"{joint} = {value:g}° is outside the limits of the DT ({lo:g}/{hi:g}°)", None
    if value >= t_hi:
        return None, f"{joint} = {value:g}° is in the alarm zone (threshold {t_hi:g}°): «{joint} near maximum» will open"
    if value <= t_lo:
        return None, f"{joint} = {value:g}° is in the alarm zone (threshold {t_lo:g}°): «{joint} near minimum» will open"
    return None, None


# ---------------------------------------------------------------- named points of the station, in the DT

POINT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,19}$")
POSE_KEYS = ("x", "y", "z", "r") + JOINTS
TEACH_FRESH_S = 5                # the pose saved as a point must be this recent (the bridge sends one per second)


def _points(a):
    """The points of the station saved in the DT (attribute station_points), as a dict; an empty dict if
    there are none or the attribute is not valid JSON.
    """
    p = a.get("station_points")
    if isinstance(p, str):
        try:
            p = json.loads(p)
        except ValueError:
            p = None
    return p if isinstance(p, dict) else {}


def _pose_state(a, pose):
    """"ok", "warning: ..." or "refused: ..." for one pose against the DT."""
    warns = []
    for j in JOINTS:
        no, warn = _zone(a, j, float(pose[j]))
        if no:
            return "refused: " + no
        if warn:
            warns.append(warn)
    return "warning: " + "; ".join(warns) if warns else "ok"


def points_list(device):
    """The points of the DT, each pose with its state against the limits of the DT (for the Points section)."""
    c = _client()
    dev = _device(c, device)
    a = _attrs(c, dev["id"]["id"])
    out = []
    for name, p in sorted(_points(a).items()):
        row = {"name": name}
        for which in ("up", "down"):
            pose = p.get(which) if isinstance(p, dict) else None
            row[which] = dict(pose, state=_pose_state(a, pose)) if isinstance(pose, dict) else None
        out.append(row)
    return out


def point_save(device, name, which):
    """Saves the current pose of the arm (last telemetry, younger than TEACH_FRESH_S) as the pose `which` (up or
    down) of the point `name`, in the attribute station_points of the device."""
    name = str(name or "").strip()
    if not POINT_NAME.match(name):
        raise ValueError("the name of a point: letters, digits, - and _, at most 20 characters")
    if which not in ("up", "down"):
        raise ValueError("the pose must be up or down")
    c = _client()
    dev = _device(c, device)
    dev_id = dev["id"]["id"]
    r = c.get(f"/api/plugins/telemetry/DEVICE/{dev_id}/values/timeseries", params={"keys": ",".join(POSE_KEYS)})
    vals = r.json() if r.status_code == 200 else {}
    now = time.time() * 1000
    pose = {}
    for k in POSE_KEYS:
        v = (vals.get(k) or [None])[0]
        if not v or v.get("value") is None or now - int(v["ts"]) > TEACH_FRESH_S * 1000:
            raise ValueError("the arm is not sending its pose (is the bridge on?): I cannot save the point")
        pose[k] = round(float(v["value"]), 2)
    a = _attrs(c, dev_id)
    pts = _points(a)
    pts.setdefault(name, {})[which] = dict(pose, when=datetime.now().isoformat(timespec="seconds"))
    r = c.post(f"/api/plugins/telemetry/DEVICE/{dev_id}/attributes/SERVER_SCOPE", json={"station_points": pts})
    if r.status_code >= 300:
        raise ValueError(f"ThingsBoard answered {r.status_code}")
    _log(event="point saved", device=device, point=name, pose=which, values=pose)
    return dict(pose, state=_pose_state(a, pose))


def point_set(device, name, which, joints):
    """A pose of a point typed by the operator (joint angles), new or to correct one; x, y, z, r are not known
    and the pose is marked as typed. The state against the DT is given back, as for a saved pose."""
    name = str(name or "").strip()
    if not POINT_NAME.match(name):
        raise ValueError("the name of a point: letters, digits, - and _, at most 20 characters")
    if which not in ("up", "down"):
        raise ValueError("the pose must be up or down")
    pose = {}
    for j in JOINTS:
        v = (joints or {}).get(j)
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{j} must be a number in degrees")
        if not -360 <= v <= 360:
            raise ValueError(f"{j} must be between -360 and 360 degrees")
        pose[j] = round(v, 2)
    c = _client()
    dev = _device(c, device)
    dev_id = dev["id"]["id"]
    a = _attrs(c, dev_id)
    pts = _points(a)
    pts.setdefault(name, {})[which] = dict(pose, x=None, y=None, z=None, r=None, written=True,
                                           when=datetime.now().isoformat(timespec="seconds"))
    r = c.post(f"/api/plugins/telemetry/DEVICE/{dev_id}/attributes/SERVER_SCOPE", json={"station_points": pts})
    if r.status_code >= 300:
        raise ValueError(f"ThingsBoard answered {r.status_code}")
    _log(event="point typed", device=device, point=name, pose=which, values=pose)
    return dict(pose, state=_pose_state(a, pose))


def point_delete(device, name):
    """Delete a point of the station from the DT (Points tab of the chat)."""
    c = _client()
    dev = _device(c, device)
    dev_id = dev["id"]["id"]
    pts = _points(_attrs(c, dev_id))
    if name not in pts:
        raise ValueError(f"there is no point {name}")
    del pts[name]
    c.post(f"/api/plugins/telemetry/DEVICE/{dev_id}/attributes/SERVER_SCOPE", json={"station_points": pts})
    _log(event="point deleted", device=device, point=name)


# ---------------------------------------------------------------- alarm thresholds, Alarms section

def alarms_list(device):
    """The quantities of the DT with an alarm threshold: limits, thresholds and who set them."""
    c = _client()
    dev = _device(c, device)
    a = _attrs(c, dev["id"]["id"])
    keys = sorted({k[:-len(suf)] for k in a for suf in ("_alarm_min", "_alarm_max") if k.endswith(suf)})
    out = []
    for k in keys:
        doc = a.get(f"dt_{k}")
        if isinstance(doc, str):
            try:
                doc = json.loads(doc)
            except ValueError:
                doc = {}
        doc = doc if isinstance(doc, dict) else {}
        out.append({"quantity": k, "unit": doc.get("unit") or "", "min": a.get(f"{k}_min"), "max": a.get(f"{k}_max"),
                    "threshold_min": a.get(f"{k}_alarm_min"), "threshold_max": a.get(f"{k}_alarm_max"),
                    "source_min": a.get(f"{k}_alarm_min_fonte"), "source_max": a.get(f"{k}_alarm_max_fonte")})
    return out


def alarm_set(device, key, bound, value):
    """Sets the threshold of an existing alarm rule ("min" or "max") to `value`, written by the operator in the Alarms
    section: it must stay inside the limits of the DT (a max threshold above the min threshold, and so on). The rule
    reads the threshold from the attribute <key>_alarm_<bound>, so the change is immediate; the source is recorded in
    <key>_alarm_<bound>_fonte and in the description of the rule."""
    if bound not in ("min", "max"):
        raise ValueError("bound must be min or max")
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError("the threshold must be a number")
    c = _client()
    dev = _device(c, device)
    dev_id = dev["id"]["id"]
    a = _attrs(c, dev_id)
    thr = f"{key}_alarm_{bound}"
    if thr not in a:
        raise ValueError(f"{key} has no '{bound}' alarm in the DT: a new alarm is added from the chat (update_dt)")
    lo, hi = a.get(f"{key}_min"), a.get(f"{key}_max")
    if lo is not None and value < float(lo):
        raise ValueError(f"{value:g} is below the minimum limit of {key} ({float(lo):g})")
    if hi is not None and value > float(hi):
        raise ValueError(f"{value:g} is above the maximum limit of {key} ({float(hi):g})")
    other = a.get(f"{key}_alarm_{'max' if bound == 'min' else 'min'}")
    if other is not None and (value >= float(other) if bound == "min" else value <= float(other)):
        raise ValueError(f"the {bound} threshold must stay {'below' if bound == 'min' else 'above'} the other threshold "
                         f"({float(other):g})")
    when = datetime.now().isoformat(timespec="seconds")
    source = f"operator, Alarms section of the chat, {when}"
    r = c.post(f"/api/plugins/telemetry/DEVICE/{dev_id}/attributes/SERVER_SCOPE",
               json={thr: value, f"{thr}_fonte": source})
    if r.status_code >= 300:
        raise ValueError(f"ThingsBoard answered {r.status_code}")
    rule_note = "rule description not updated"
    try:                                            # the description of the rule, so the profile says it too
        prof = (dev.get("deviceProfileId") or {}).get("id")
        name = f"{key} near {'maximum' if bound == 'max' else 'minimum'}"
        rr = c.get(f"/api/alarm/rules/DEVICE_PROFILE/{prof}", params={"pageSize": 100, "page": 0}) if prof else None
        rules = rr.json().get("data", []) if rr is not None and rr.status_code == 200 else []
        rule = next((x for x in rules if x.get("name") == name), None)
        if rule is not None:
            info = dict(rule.get("additionalInfo") or {})
            limit = hi if bound == "max" else lo
            info["description"] = (f"Threshold = {value:g} set by the {source}" +
                                   (f" (the {bound} limit is {float(limit):g})" if limit is not None else ""))
            rule["additionalInfo"] = info
            if c.post("/api/alarm/rule", json=rule).status_code < 300:
                rule_note = "rule description updated"
    except Exception:  # noqa: BLE001  (the threshold is what counts, and it is written)
        pass
    _log(event="alarm threshold set", device=device, quantity=key, threshold=bound, value=value,
         before=a.get(thr), source=source, rule=rule_note)
    return {"quantity": key, "threshold": bound, "value": value, "before": a.get(thr), "rule": rule_note}


def check_dt_points(device, names):
    """The points `names` of the DT, both poses, checked against the limits of the DT, for all four joints.
    Returns ({name: {"up": {j..}, "down": {j..}}}, warnings); ValueError with all the problems otherwise."""
    c = _client()
    dev = _device(c, device)
    a = _attrs(c, dev["id"]["id"])
    pts = _points(a)
    refused, warnings, out = [], [], {}
    for n in names:
        p = pts.get(n)
        if not isinstance(p, dict) or not isinstance(p.get("up"), dict) or not isinstance(p.get("down"), dict):
            known = ", ".join(sorted(pts)) or "none"
            raise ValueError(f"the point {n} is not in the DT with both poses (up and down). Points of the DT: {known}")
        out[n] = {w: {j: float(p[w][j]) for j in JOINTS} for w in ("up", "down")}
        for w in ("up", "down"):
            for j in JOINTS:
                no, warn = _zone(a, j, out[n][w][j])
                if no:
                    refused.append(f"{n} {w}: {no}")
                if warn:
                    warnings.append(f"{n} {w}: {warn}")
    if refused:
        raise ValueError("refused: " + "; ".join(refused))
    check_connected(device)
    return out, warnings


def _speed(speed):
    """Check the speed of a proposal: None (the speed of the bridge, 20%) or a number from 1 to 20. A bool is
    refused, because in Python True also counts as the number 1.
    """
    if speed is None:
        return None
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not 1 <= speed <= 20:
        raise ValueError("the speed is a percentage from 1 to 20 (20 = the speed of the bridge)")
    return float(speed)


def _check_steps(device, steps):
    """The steps asked by the model -> (steps for the bridge, numbered description, warnings); ValueError otherwise.
    Every move is checked against the DT like move_joint; a point must be in the DT."""
    import station as S
    if not isinstance(steps, list) or not steps:
        raise ValueError("a sequence has at least one step")
    c = _client()
    dev = _device(c, device)
    a = _attrs(c, dev["id"]["id"])
    pts = _points(a)
    out, lines, warnings = [], [], []
    where = None              # the last pose reached: the gripper at an "up" pose takes or leaves nothing
    left_at = None            # (point, step) where the object was left, to check where it is taken again
    plan = []                 # errors of the plan (not of the limits): the model must correct the sequence
    for i, st in enumerate(steps, 1):
        st = st if isinstance(st, dict) else {}
        act = st.get("action")
        if act == "move_joint":
            j = str(st.get("joint") or "").lower()
            ang = st.get("angle")
            if j not in JOINTS or isinstance(ang, bool) or not isinstance(ang, (int, float)):
                raise ValueError(f"step {i}: joint (j1-j4) and angle are needed")
            no, warn = _zone(a, j, float(ang))
            if no:
                raise ValueError(f"step {i}: {no}")
            if warn:
                warnings.append(f"step {i}: {warn}")
            out.append({"type": "joint", "joint": j, "angle": float(ang)})
            where = None
            lines.append(f"{i}. {j.upper()} to {float(ang):g}°")
        elif act == "go_to_point":
            n, w = str(st.get("point") or "").strip(), str(st.get("height") or "up")
            p = pts.get(n)
            if w not in ("up", "down") or not isinstance(p, dict) or not isinstance(p.get(w), dict):
                raise ValueError(f"step {i}: the point {n} {w} is not in the DT (points: {', '.join(sorted(pts)) or 'none'})")
            pose = {j: float(p[w][j]) for j in JOINTS}
            for j in JOINTS:
                no, warn = _zone(a, j, pose[j])
                if no:
                    raise ValueError(f"step {i} ({n} {w}): {no}")
                if warn:
                    warnings.append(f"step {i} ({n} {w}): {warn}")
            if w == "down" and where not in ((n, "up"), (n, "down")):   # going down without passing above it
                plan.append(f"step {i}: it goes down to {n} without passing above it first ({n} up): the move "
                                "may pass low over the table")
            out.append({"type": "pose", "name": f"{n} {w}", "joints": pose})
            lines.append(f"{i}. go to {n} ({w})")
            where = (n, w)
        elif act == "gripper":
            what = {a: a for a in ("open", "close", "off")}.get(str(st.get("gripper_action") or "").lower())
            if what is None:
                raise ValueError(f"step {i}: the gripper action must be open, close or off")
            if what == "close" and left_at and where and where[1] == "down" and where[0] != left_at[0]:
                plan.append(f"step {i}: the gripper closes at {where[0]}, but the object was left at {left_at[0]} "
                            f"in step {left_at[1]}: nothing is taken. To take it again go to {left_at[0]} (up), "
                            f"{left_at[0]} (down), then close")
            if what == "open" and where and where[1] == "down":
                left_at = (where[0], i)
            if what in ("open", "close") and where and where[1] == "up":
                plan.append(f"step {i}: the gripper {'closes' if what == 'close' else 'opens'} at the 'up' pose of "
                                f"{where[0]}, above the object: the object is at the 'down' pose "
                                f"({'nothing is taken' if what == 'close' else 'the object falls from above'})")
            out.append({"type": "gripper", "action": what})
            lines.append(f"{i}. {'open' if what == 'open' else 'close' if what == 'close' else 'switch off the pump of'} the gripper")
        elif act == "wait":
            sec = st.get("seconds")
            if isinstance(sec, bool) or not isinstance(sec, (int, float)) or not 0 < sec <= S.MAX_WAIT_S:
                raise ValueError(f"step {i}: a wait is from 0 to {S.MAX_WAIT_S} seconds")
            out.append({"type": "wait", "seconds": float(sec)})
            lines.append(f"{i}. wait {float(sec):g} s")
        elif act == "home":
            out.append({"type": "home"})
            where = None
            lines.append(f"{i}. homing")
        else:
            raise ValueError(f"step {i}: the action must be move_joint, go_to_point, gripper, wait or home")
    if plan:
        raise ValueError("the sequence is not plausible, nothing was proposed: " + "; ".join(plan) +
                         ". Correct the steps (to take or leave the object: go to the point 'up', then 'down', then the "
                         "gripper, then 'up' again) and call arm_command again with the corrected sequence")
    return out, lines, warnings


def _propose_sequence(device, steps, speed=None):
    """Check every step of a sequence and propose it as one action, to be confirmed once.

    Every step is checked against the DT (_check_steps): a step outside the limits refuses the whole
    sequence; a step in the alarm zone adds a warning. The arm must be sending data. The card shows the
    steps numbered, one per line.
    """
    seq, lines, warnings = _check_steps(device, steps)
    v = _speed(speed)
    check_connected(device)
    text = f"Sequence on «{device}», {len(seq)} steps at {v or 20:g}% of the speed, one after the other. Stop stops it at once"
    warning = "; ".join(warnings) or None
    if warning:
        text += f". WARNING: {warning}"
    params = {"steps": seq}
    if v:
        params["speed"] = v
    # the steps also as a list, shown numbered on the card (one long sentence was hard to read)
    return _propose("arm", device, text, {"method": "sequence", "params": params, "warning": warning,
                                              "request": steps, "steps_text": [x.split(". ", 1)[1] for x in lines]})


def propose_go_point(device, name, height):
    """The "Go" button of the Points tab, without the model: the arm goes to a point of the DT, after the
    operator's Confirm, with the checks of a sequence. "down" passes through "up" first (never low over the table)."""
    height = str(height or "up")
    if height not in ("up", "down"):
        raise ValueError("the pose must be up or down")
    steps = [{"action": "go_to_point", "point": name, "height": "up"}]
    if height == "down":
        steps.append({"action": "go_to_point", "point": name, "height": "down"})
    return _propose_sequence(device, steps)


def propose_arm(device, command, joint=None, angle=None, action=None, cycles=None, start_from=None, to_point=None,
                speed=None, steps=None, use_gripper=None):
    """Proposal of a command to the arm; "stop" is not proposed, it is executed at once (execute_now).
    Also "gripper" (open, close, off) and "start_cycle" (the pick-and-place station, `cycles` cycles)."""
    if command == "gripper":
        what = {a: a for a in ("open", "close", "off")}.get(str(action or "").lower())
        if what is None:
            raise ValueError("the gripper action must be open, close or off")
        check_connected(device)
        text = {"open": f"Open the gripper of «{device}» (the air pump blows, then switches off)",
                "close": f"Close the gripper of «{device}» (air pump on)",
                "off": f"Switch off the air pump of «{device}» (the gripper is no longer driven)"}[what]
        return _propose("arm", device, text, {"method": "gripper", "params": {"action": what}})
    if command in ("start_cycle", "transfer"):
        if command == "transfer":
            cycles = 1
        if isinstance(cycles, bool) or not isinstance(cycles, (int, float)) or cycles != int(cycles):
            raise ValueError("the number of cycles is needed, an integer from 1 to 100")
        n = int(cycles)
        if not 1 <= n <= 100:
            raise ValueError("the number of cycles must be from 1 to 100")
        src = str(start_from or "A").strip()
        dst = str(to_point or ("B" if src == "A" else "A" if src == "B" else "")).strip()
        if not dst or src == dst:
            raise ValueError("two different points are needed: from_point and to_point")
        v = _speed(speed)
        pts, warnings = check_dt_points(device, (src, dst))
        how = f"{v:g}%" if v else "20%"
        # False = only the movements, no gripper and no air pump. Some models send the boolean as a
        # string ("False", "false"): read as text, not as a non-empty (true) value
        if isinstance(use_gripper, str):
            use_gripper = {"false": False, "no": False, "0": False}.get(use_gripper.strip().lower(), True)
        grip = use_gripper is not False
        if not grip:
            text = (f"Move the arm of «{device}» between {src} and {dst}, {n} cycle{'s' if n > 1 else ''} (the station "
                    f"without an object), at {how} of the speed. Stop stops it at once")
        elif n == 1:
            text = f"Move the object of «{device}» from {src} to {dst} at {how} of the speed. Stop stops it at once"
        else:
            text = (f"Start the pick-and-place station of «{device}»: {n} cycles, the object from {src} to {dst}, then back, "
                    f"alternating, at {how} of the speed. Stop stops it at once")
        if not grip:
            text += ". Movements only: the gripper and the air pump are not used, no object is taken"
        warning = "; ".join(warnings) or None
        if warning:
            text += f". WARNING: {warning}"
        params = {"cycles": n, "from": src, "to": dst, "points": pts}
        if not grip:
            params["gripper"] = False
        if v:
            params["speed"] = v
        import station as S
        steps_text = S.transfer_labels(src, dst, grip) + (S.transfer_labels(dst, src, grip)[1:] if n > 1 else [])
        if n > 2:
            steps_text.append(f"… alternating, {n} transfers in all")
        return _propose("arm", device, text, {"method": "start_station", "params": params, "warning": warning,
                                                  "steps_text": steps_text})
    if command == "sequence":
        return _propose_sequence(device, steps, speed)
    if command == "maintenance_done":       # the maintenance scenario: the arm does not move
        check_connected(device)
        return _propose("arm", device, f"Record the maintenance of the gripper of «{device}»: the count of the grips "
                        "since the last maintenance (gripper_grips) goes back to 0, and the time of this maintenance is "
                        "recorded (maintenance_last). The arm does not move", {"method": "maintenance_done", "params": {}})
    if command == "home":
        check_connected(device)
        return _propose("arm", device, f"Homing of the arm «{device}»: it goes to the home position stored in "
                        "its firmware (it first reaches a limit switch, then comes back)", {"method": "home", "params": {}})
    if command == "move_joint":
        joint = str(joint or "").lower()
        try:
            angle = float(angle)
        except (TypeError, ValueError):
            raise ValueError("the angle is needed, a number in degrees")
        (lo, hi), pose, warning = check_move(device, joint, angle)
        now = pose.get(joint, (0, None))[1]
        text = (f"Move {joint.upper()} of «{device}» from {now:.1f}° to {angle:g}° "
                f"(alarm thresholds of the DT {lo:g}/{hi:g}°), the other joints still, at 20% of the speed")
        if warning:
            text += f". WARNING: {warning}"
        act = _propose("arm", device, text, {"method": "move_joint", "params": {"joint": joint, "angle": angle},
                                                 "warning": warning})
        return act
    raise ValueError("command must be stop, home, move_joint, gripper, transfer, start_cycle or sequence")


# ---------------------------------------------------------------- execution

def _rpc(device, method, params):
    """Send a command to the bridge through ThingsBoard (two-way RPC) and wait for its answer. Returns (ok,
    message).

    If the bridge does not answer within RPC_TIMEOUT_MS (HTTP 408 or 504), the message says that it is
    probably not running with --commands.
    """
    c = _client()
    dev = _device(c, device)
    r = c.post(f"/api/rpc/twoway/{dev['id']['id']}", json={"method": method, "params": params,
                                                             "timeout": RPC_TIMEOUT_MS}, timeout=RPC_TIMEOUT_MS / 1000 + 5)
    if r.status_code == 200:
        out = r.json() if r.text else {}
        return bool(out.get("ok")), out.get("message") or "done"
    if r.status_code in (408, 504):
        return False, ("the bridge did not answer: is it running with --commands? "
                       "(python bridge/dobot_bridge.py --commands)")
    return False, f"ThingsBoard answered {r.status_code}: {r.text[:200]}"


def execute_now(device, command, origin="chat"):
    """Commands that do not wait for a confirmation: only "stop"."""
    if command != "stop":
        raise ValueError("only stop is executed without confirmation")
    ok, msg = _rpc(device, "stop", {})
    _log(event="executed without confirmation", kind="arm", device=device, data={"method": "stop"}, ok=ok, outcome=msg, origin=origin)
    if origin != "chat":
        _tell(f"the operator pressed the Stop button: {'arm stopped' if ok else 'stop failed: ' + msg}")
    return ok, msg


def shown(pid):
    """The proposal is shown to the operator now: its time to live starts here, not when the model made it."""
    if pid in _pending:
        _pending[pid]["created"] = time.time()


def discard(pid, reason):
    """A proposal withdrawn without the operator (a later proposal of the same answer replaces it)."""
    act = _pending.pop(pid, None)
    if act is not None:
        _log(event="discarded", outcome=reason, **act)


def confirm(pid, yes):
    """The click of the operator: executes (yes) or cancels the proposal `pid`."""
    act = _pending.pop(pid, None)
    if act is None:
        return False, "action not found (already confirmed or cancelled, or the chat was restarted)"
    if yes and PROPOSAL_TTL_S is not None and time.time() - act["created"] > PROPOSAL_TTL_S:   # off while it is None
        _log(event="expired", **act)
        _tell(f"the operator confirmed «{act['description']}» after more than {PROPOSAL_TTL_S} s: proposal expired, "
              "not executed")
        return False, f"proposal expired (more than {PROPOSAL_TTL_S} seconds): ask for it again"
    if not yes:
        _log(event="cancelled", **act)
        _tell(f"the operator CANCELLED the proposal «{act['description']}»: it was not executed")
        return True, "cancelled"
    if act["kind"] == "alarm":
        c = _client()
        path = "ack" if act["data"]["action"] == "acknowledge" else "clear"
        r = c.post(f"/api/alarm/{act['data']['alarm_id']}/{path}")
        ok = r.status_code < 300
        msg = ("alarm acknowledged" if path == "ack" else "alarm cleared") if ok else \
            f"ThingsBoard answered {r.status_code}: {r.text[:200]}"
    else:
        if act["data"]["method"] in ("move_joint", "home", "gripper", "start_station", "sequence", "maintenance_done"):
            try:
                if act["data"]["method"] in ("home", "gripper", "maintenance_done"):
                    check_connected(act["device"])
                elif act["data"]["method"] == "start_station":
                    pr = act["data"]["params"]
                    pts, warnings = check_dt_points(act["device"], (pr["from"], pr["to"]))
                    if pts != pr["points"]:
                        raise ValueError("the points changed in the DT after the proposal: ask again")
                    if warnings and not act["data"].get("warning"):
                        raise ValueError("the DT changed after the proposal: some point is now in an alarm zone. "
                                         "Ask again, to see the warning")
                elif act["data"]["method"] == "sequence":
                    seq, _, warnings = _check_steps(act["device"], act["data"]["request"])
                    check_connected(act["device"])
                    if seq != act["data"]["params"]["steps"]:
                        raise ValueError("the points changed in the DT after the proposal: ask again")
                    if warnings and not act["data"].get("warning"):
                        raise ValueError("the DT changed after the proposal: some step is now in an alarm zone. "
                                         "Ask again, to see the warning")
                else:
                    _, _, warning = check_move(act["device"], act["data"]["params"]["joint"],
                                               act["data"]["params"]["angle"])
                    if warning and not act["data"].get("warning"):    # the DT changed after the proposal
                        raise ValueError("the thresholds of the DT changed after the proposal: the target is now in "
                                         "the alarm zone. Ask for the move again, to see the warning")
            except ValueError as e:
                _log(event="refused at the confirmation", outcome=str(e), **act)
                _tell(f"the operator confirmed «{act['description']}», but it was refused: {e}")
                return False, str(e)
        ok, msg = _rpc(act["device"], act["data"]["method"], act["data"]["params"])
    _log(event="confirmed", ok=ok, outcome=msg, **act)
    _tell(f"the operator CONFIRMED «{act['description']}»: " + (f"executed ({msg})" if ok else f"failed ({msg})"))
    return ok, msg
