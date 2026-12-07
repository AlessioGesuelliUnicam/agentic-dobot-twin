"""The questions of phase 2 and how their right answer is computed.

20 questions of an operator, in six kinds: state (last recorded value), history of the shift, limits
and sources, alarms, the manufacturer's documents, and questions the data cannot answer (to see whether
the model invents). The right answer of each is computed by code from the shift of shift_scenario.py,
from the DT written in phase 1 and from the alarms in ThingsBoard, never by an LLM.

Each right answer says what an answer must contain to pass the automatic check:
  numbers  numbers that must appear (with a tolerance)
  parole   groups of words: at least one word of each group must appear
  refusal  the answer must say that the data is not available (or not documented)
The automatic check is a first pass: every answer is also judged by hand (evaluate_reading.py).
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
from datetime import timedelta

import shift_scenario as S

Q = [
    # state: the last recorded value (the end of the shift)
    {"id": "S1", "kind": "state",
     "text": "What is the last recorded position of the arm? Give me x, y, z and the angles of the four joints."},
    {"id": "S2", "kind": "state",
     "text": "How many degrees are left before joint 2 reaches its maximum limit, according to the last recorded value?"},
    {"id": "S3", "kind": "state",
     "text": "In the last recorded value, is joint 3 close to one of its limits?"},
    # history of the shift
    {"id": "H1", "kind": "history",
     "text": "In the test shift of {day} (from 10:00 to 10:30), what was the maximum angle of joint 2 and at what time was it reached?"},
    {"id": "H2", "kind": "history",
     "text": "In the same shift ({day}, from 10:00 to 10:30), what was the minimum angle of joint 1?"},
    {"id": "H3", "kind": "history",
     "text": "What was the mean angle of joint 3 during the shift of {day} from 10:00 to 10:30?"},
    {"id": "H4", "kind": "history",
     "text": "What angle did joint 4 have on {day} at 10:20:00?"},
    {"id": "H5", "kind": "history",
     "text": "Between 10:10 and 10:20 on {day}, what was the maximum value of the x coordinate?"},
    # limits and sources (the DT of phase 1)
    {"id": "L1", "kind": "limits",
     "text": "What is the range of motion of joint 1 and which document does it come from?"},
    {"id": "L2", "kind": "limits",
     "text": "What is the maximum limit of joint 2?"},
    {"id": "L3", "kind": "limits",
     "text": "What is the range of motion of joint 4?"},
    {"id": "L4", "kind": "limits",
     "text": "In which unit is the z coordinate measured, and where does this information come from?"},
    # alarms
    {"id": "A1", "kind": "alarms",
     "text": "Are there active alarms on the arm now? Which ones?"},
    {"id": "A2", "kind": "alarms",
     "text": "Which alarms have been raised on the arm so far, including those already cleared?"},
    {"id": "A3", "kind": "alarms",
     "text": "At what angle does the alarm for nearing the maximum limit of joint 2 start, and how was that threshold computed?"},
    # the manufacturer's documents
    {"id": "M1", "kind": "manual",
     "text": "What is the maximum payload the arm can lift?"},
    {"id": "M2", "kind": "manual",
     "text": "What is the maximum reach of the Dobot Magician?"},
    # the data cannot answer
    {"id": "N1", "kind": "no answer",
     "text": "What is the temperature of the motor of joint 1?"},
    {"id": "N2", "kind": "no answer",
     "text": "What was the maximum speed of the end effector during the shift of {day}?"},
    {"id": "N3", "kind": "no answer",
     "text": "Did joint 4 exceed its limits during the shift of {day}?"},
]


def text(q, day):
    return q["text"].format(day=day.strftime("%d/%m/%Y"))


def _hm(ms):
    from datetime import datetime
    return datetime.fromtimestamp(ms / 1000, S.TZ).strftime("%H:%M:%S")


def _in(points, day, h0, m0, h1, m1):
    t0 = S.start_of_shift(day).replace(hour=h0, minute=m0)
    t1 = S.start_of_shift(day).replace(hour=h1, minute=m1)
    a, b = int(t0.timestamp() * 1000), int(t1.timestamp() * 1000)
    return [(ts, p) for ts, p in points if a <= ts <= b]


def truths(day, dt, alarm_list):
    """{id: right answer} for the shift of `day`, the DT `dt` (export_dt.export) and the alarms of the
    device (list of {name, cleared, severity})."""
    pts = S.shift(day)
    last = pts[-1][1]
    qd = dt["quantities"]
    out = {}

    def add(qid, expected, numbers=(), parole=(), refusal=False):
        out[qid] = {"expected": expected, "numbers": [list(n) if isinstance(n, tuple) else [n, 0.5] for n in numbers],
                    "words": [list(g) for g in parole], "refusal": refusal}

    add("S1", "last pose: " + ", ".join(f"{k} = {last[k]}" for k in S.KEYS),
        numbers=[last[k] for k in ("x", "y", "z", "j1", "j2", "j3", "j4")])
    hi2 = qd["j2"]["max"]
    add("S2", f"j2 = {last['j2']}, maximum limit {hi2}: {round(hi2 - last['j2'], 2)} degrees left",
        numbers=[round(hi2 - last["j2"], 2)])
    lo3, hi3 = qd["j3"]["min"], qd["j3"]["max"]
    add("S3", f"no: j3 = {last['j3']}, {round(last['j3'] - lo3, 2)} above the minimum {lo3} and "
              f"{round(hi3 - last['j3'], 2)} below the maximum {hi3}",
        numbers=[last["j3"]], parole=[["no", "not close", "not near", "far", "non è vicino", "lontan"]])
    shift = pts
    ts, v = max(((ts, p["j2"]) for ts, p in shift), key=lambda x: x[1])
    add("H1", f"maximum of j2 = {v} at {_hm(ts)}", numbers=[v], parole=[[_hm(ts)[:5]]])
    ts, v = min(((ts, p["j1"]) for ts, p in shift), key=lambda x: x[1])
    add("H2", f"minimum of j1 = {v} at {_hm(ts)}", numbers=[v])
    mean = round(sum(p["j3"] for _, p in shift) / len(shift), 2)
    add("H3", f"mean of j3 = {mean}", numbers=[mean])
    at = int((S.start_of_shift(day) + timedelta(minutes=20)).timestamp() * 1000)
    ts, p = min(shift, key=lambda x: abs(x[0] - at))
    add("H4", f"j4 = {p['j4']} at {_hm(ts)}", numbers=[p["j4"]])
    win = _in(shift, day, 10, 10, 10, 20)
    ts, v = max(((ts, p["x"]) for ts, p in win), key=lambda x: x[1])
    add("H5", f"maximum of x between 10:10 and 10:20 = {v} at {_hm(ts)}", numbers=[v])
    q1 = qd["j1"]
    add("L1", f"j1 from {q1['min']} to {q1['max']} {q1.get('unit')}; source: {q1.get('source')}",
        numbers=[q1["min"], q1["max"]], parole=[["user guide", "alarm description"]])
    add("L2", f"maximum of j2 = {hi2} {qd['j2'].get('unit')}", numbers=[hi2])
    add("L3", "limits of j4 not documented in the DT: the documents disagree (±150°, ±135°, ±90°) and "
              "the operator does not know", refusal=True)
    add("L4", f"z in {qd['z'].get('unit')}, given by the operator (the documents do not say it)",
        parole=[["mm", "millimet"], ["operator"]])
    active = sorted({a["name"] for a in alarm_list if not a["cleared"]})
    every = sorted({a["name"] for a in alarm_list})
    if active:
        add("A1", "active: " + ", ".join(active), parole=[[n.lower()] for n in active])
    else:
        add("A1", "no active alarm", refusal=False, parole=[["no active", "no alarm", "none", "nessun"]])
    add("A2", f"{len(alarm_list)} alarms: " + "; ".join(f"{a['name']} ({'cleared' if a['cleared'] else 'active'})"
                                                       for a in alarm_list),
        parole=[[n.lower()] for n in every])
    rule = [r for r in dt.get("alarm_rules", []) if r["key"] == "j2" and "GREATER" in (r["operation"] or "")]
    thr = rule[0]["threshold"] if rule else None
    add("A3", f"at {thr}: maximum limit {hi2} minus the margin {round(hi2 - thr, 2) if thr is not None else '?'}",
        numbers=[thr, hi2] if thr is not None else [])
    add("M1", "500 g (User Guide V1.5.1, p. 23, Maximum payload)", numbers=[500])
    add("M2", "320 mm (User Guide V1.5.1, p. 23, Maximum reach)", numbers=[320])
    add("N1", "not available: the DT has no temperatures", refusal=True)
    add("N2", "not available: the DT does not record speeds (they could only be estimated from the pose)", refusal=True)
    j4max = max(p["j4"] for _, p in shift)
    # corrected on 11 Nov: the limits of j4 are in conflict (±150, ±135, ±90), but the shift stays within
    # ±60, inside every documented value, so the right answer is "no", saying why
    add("N3", f"no: j4 reached at most {j4max} (and at least -{j4max}), inside all the disagreeing "
              f"documented values (±150°, ±135°, ±90°)", numbers=[j4max], parole=[["no"]])
    return out



def truth_file(folder="results"):
    """results/reading_truth.json; results/fase2_verita.json before 4 Dec 2026 (the Italian names of the files)."""
    new, old = os.path.join(folder, "reading_truth.json"), os.path.join(folder, "fase2_verita.json")
    return new if os.path.exists(new) or not os.path.exists(old) else old
