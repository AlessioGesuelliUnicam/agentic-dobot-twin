"""Reading tools (phase 2, category 2): the LLM reads the DT in ThingsBoard to answer the operator.

Every tool returns data already interpreted (computed by code, as the pre-computed KPIs of Cho et al.),
with its time in Italian time and, for limits and units, the source written in the DT in phase 1. No
tool writes anything.

Tools:
  get_latest       last recorded value of the telemetry keys, with the time of each
  get_stat         maximum, minimum or mean of a key in a time window, with the time of max or min
  get_value_at     value of a key at a given time (the nearest recorded point)
  get_quantity     what a key measures, its unit and limits, with source, quotation and provenance
  get_margins      for each key with documented limits: last value, distance from the limits, thresholds
  get_alarms       alarms of the device (active, or all) with their state and times
  get_alarm_rules  the alarm rules of the device profile, with threshold and how it was computed

Times: "YYYY-MM-DD HH:MM[:SS]" or "DD/MM/YYYY HH:MM[:SS]" (Italian time), or "HH:MM" for today.

Run as an MCP server over stdio:  python mcp_servers/dt_reader_mcp.py   (the first version is dt_reader_mcp_v1.py)
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import json
import os
import re
import time
from datetime import datetime, date
from typing import Literal
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer

import dt_builder_mcp as B   # ThingsBoard client (login again on 401), device lookup
import export_dt              # the DT as written in phase 1: quantities, rules, calculated fields

TZ = ZoneInfo("Europe/Rome")
mcp = MCPServer("dt-reader")
# Only for the operator chat (chat_server.py): add to the alarms a note that their times are processing
# times. Off in the tests of the thesis, so their conditions do not change.
TIME_NOTE = os.environ.get("DT_ALARM_TIME_NOTE") == "1"


def _when(ms):
    """Turn a ThingsBoard time (milliseconds since 1 January 1970) into a readable date and time in the time
    zone of the laboratory, for example '30/11/2026 10:08:05'.
    """
    return datetime.fromtimestamp(ms / 1000, TZ).strftime("%d/%m/%Y %H:%M:%S")


def parse_time(s, today=None):
    """Milliseconds since 1970 of a time written as the tools accept it; None if not readable."""
    s = (s or "").strip()
    today = today or date.today()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return int(datetime.strptime(s, fmt).replace(tzinfo=TZ).timestamp() * 1000)
        except ValueError:
            pass
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if m:
        d = datetime(today.year, today.month, today.day, int(m[1]), int(m[2]), int(m[3] or 0), tzinfo=TZ)
        return int(d.timestamp() * 1000)
    return None


def _device(name):
    """Find a device by name. Returns (device, None), or (None, error text for the model) if it does not
    exist.
    """
    dev = B._device(name)
    return (dev, None) if dev else (None, f"ERROR: device '{name}' not found.")


def _ts_keys(dev_id):
    """The telemetry keys that ThingsBoard has received for a device (the same function of the builder
    server).
    """
    return B._keys(dev_id)


BLOCK = 100000          # points per request to ThingsBoard
MAX_POINTS = 2_000_000  # points read at most for one window (about 23 days at one point per second)


def series_window(dev_id, key, start, end):
    """All the points of one key between start and end (ms), read in blocks from the most recent one.
    Returns ([(ts_ms, value)] oldest first, True if the window had more than MAX_POINTS and the oldest points
    were left out); (None, False) if ThingsBoard does not answer. Before, a single request read at most
    100,000 points from the oldest: the same result for the windows of the tests (361 points)."""
    pts, upper = [], end
    while len(pts) < MAX_POINTS:
        r = B._c.get(f"/api/plugins/telemetry/DEVICE/{dev_id}/values/timeseries", headers=B._h(),
                     params={"keys": key, "startTs": start, "endTs": upper, "limit": BLOCK, "orderBy": "DESC"})
        if r.status_code != 200:
            return None, False
        block = []
        for p in r.json().get(key, []):
            try:
                block.append((int(p["ts"]), float(p["value"])))
            except (TypeError, ValueError):
                pass
        pts += block
        if len(r.json().get(key, [])) < BLOCK:
            return sorted(pts), False
        upper = min(t for t, _ in block) - 1 if block else start - 1
        if upper < start:
            return sorted(pts), False
    return sorted(pts), True


def series(dev_id, key, start, end):
    """[(ts_ms, value)] of one key between start and end (ms), oldest first."""
    return series_window(dev_id, key, start, end)[0]


def latest(dev_id, keys):
    """The last value of each of the given keys: {key: (time in ms, value)}. Values that are numbers are
    turned into float, the others (for example the JSON text of the job) are kept as they are.
    """
    r = B._c.get(f"/api/plugins/telemetry/DEVICE/{dev_id}/values/timeseries", headers=B._h(),
                 params={"keys": ",".join(keys)})
    out = {}
    if r.status_code == 200:
        for k, vals in r.json().items():
            if vals:
                try:
                    out[k] = (int(vals[0]["ts"]), float(vals[0]["value"]))
                except (TypeError, ValueError):
                    out[k] = (int(vals[0]["ts"]), vals[0]["value"])
    return out


def _window(start, end, minutes):
    """(start_ms, end_ms, error)."""
    if start:
        s = parse_time(start)
        e = parse_time(end) + 1 if end and parse_time(end) else int(time.time() * 1000)  # end included
        if s is None or e is None:
            return None, None, "ERROR: time not readable; use \"YYYY-MM-DD HH:MM\" or \"HH:MM\"."
        if s >= e:
            return None, None, "ERROR: the start must be before the end."
        return s, e, None
    if not 1 <= minutes <= 10080:
        return None, None, "ERROR: minutes must be between 1 and 10080."
    e = int(time.time() * 1000)
    return e - minutes * 60_000, e, None


def _r(v):
    """Round a float to 2 decimals for the answers to the model; other values are returned unchanged."""
    return round(v, 2) if isinstance(v, float) else v


@mcp.tool()
def get_latest(device: str, keys: str = "") -> str:
    """Last recorded value of telemetry keys of the device (comma-separated, e.g. "j1,j2"; empty = all),
    each with the time it was recorded. Includes the margins from the limits if the DT computes them."""
    dev, err = _device(device)
    if err:
        return err
    avail = _ts_keys(dev["id"]["id"])
    want = [k.strip() for k in keys.split(",") if k.strip()] or avail
    missing = [k for k in want if k not in avail]
    if missing:
        return f"ERROR: keys that do not exist: {', '.join(missing)}. Available keys: {', '.join(avail)}."
    vals = latest(dev["id"]["id"], want)
    if not vals:
        return "No value recorded."
    return "\n".join(f"{k} = {_r(v)} (recorded on {_when(ts)})" for k, (ts, v) in vals.items())


@mcp.tool()
def get_stat(device: str, key: str, function: Literal["max", "min", "mean"], minutes: int = 60,
             start: str = "", end: str = "") -> str:
    """Maximum, minimum or mean of one telemetry key, computed from all the points of a window: from
    `start` to `end` (Italian time, e.g. "2026-11-11 10:00"; `end` empty = now), or the last `minutes`
    minutes if `start` is empty. For max and min it also gives when the value was reached."""
    dev, err = _device(device)
    if err:
        return err
    dev_id = dev["id"]["id"]
    if key not in _ts_keys(dev_id):
        return f"ERROR: the key '{key}' does not exist. Available keys: {', '.join(_ts_keys(dev_id))}."
    s, e, err = _window(start, end, minutes)
    if err:
        return err
    pts, cut = series_window(dev_id, key, s, e)
    if pts is None:
        return "ERROR: reading the telemetry failed."
    window = f"from {_when(s)} to {_when(e)} (Italian time)"
    if not pts:
        return f"No value of {key} {window}."
    if cut:   # more than MAX_POINTS: computed only on the most recent ones, and said
        window += f" (window too long: computed only on the last {len(pts)} points, from {_when(pts[0][0])})"
    if function == "mean":
        return f"mean of {key} {window}: {round(sum(v for _, v in pts) / len(pts), 2)}; over {len(pts)} points."
    ts, v = (max if function == "max" else min)(pts, key=lambda p: p[1])
    name = "maximum" if function == "max" else "minimum"
    return f"{name} of {key} {window}: {_r(v)}, reached on {_when(ts)}; over {len(pts)} points."


@mcp.tool()
def get_value_at(device: str, key: str, time_at: str) -> str:
    """Value of one telemetry key at a given time (Italian time, e.g. "2026-11-11 10:15:00"): the
    recorded point nearest to that time, within 60 seconds, with its exact time."""
    dev, err = _device(device)
    if err:
        return err
    dev_id = dev["id"]["id"]
    if key not in _ts_keys(dev_id):
        return f"ERROR: the key '{key}' does not exist. Available keys: {', '.join(_ts_keys(dev_id))}."
    t = parse_time(time_at)
    if t is None:
        return "ERROR: time not readable; use \"YYYY-MM-DD HH:MM:SS\" or \"HH:MM\"."
    pts = series(dev_id, key, t - 60_000, t + 60_000) or []
    if not pts:
        return f"No value of {key} within one minute of {_when(t)}."
    ts, v = min(pts, key=lambda p: abs(p[0] - t))
    return f"{key} = {_r(v)} recorded on {_when(ts)} (the point nearest to {_when(t)})."


def _dt(device):
    """Read the whole DT of a device (attributes, rules, calculated fields) with export_dt. Returns (dt,
    None), or (None, error text) when export_dt stops because the device or ThingsBoard is not there.
    """
    try:
        return export_dt.export(device), None
    except SystemExit as e:
        return None, f"ERROR: {e}"


def quantities(dt):
    """The quantities of the DT: the declared ones (phase 1), not the outputs of calculated fields."""
    declared = dt.get("declared_keys") or []
    qs = dt["quantities"]
    return {k: qs[k] for k in declared if k in qs} or {k: q for k, q in qs.items() if any(q.values())}


def describe(q, key):
    """Describe one quantity of the DT for the model, in a few lines: meaning, unit, limits, source,
    provenance of each value (document, operator or not verified) and the quote from the document when
    there is one. Missing parts are written as 'not documented'. The Italian words of the DTs built before
    the code was translated are turned into English.
    """
    unit = q.get("unit") or "not documented"
    lim = (f"minimum {q['min']}, maximum {q['max']}" if q.get("min") is not None and q.get("max") is not None
           else "limits not documented" if q.get("min") is None and q.get("max") is None
           else f"minimum {q.get('min')}, maximum {q.get('max')}")
    prov = q.get("provenance") or {}
    p = ", ".join(f"{f} from the {v}" for f, v in prov.items()) or "none"
    ev = f"\nquote from the document: «{q['evidence']}»" if q.get("evidence") else ""
    return (f"{key}: {q.get('meaning') or 'meaning not documented'}\nunit: {unit}; {lim}\n"
            f"source: {q.get('source') or 'none'}\nprovenance of the values: {p}{ev}")


@mcp.tool()
def get_quantity(device: str, key: str) -> str:
    """What a telemetry key measures, its unit and its documented limits, as written in the DT in phase
    1: with the source (document and page, or the operator), the words quoted from the document and
    where each value comes from. Says so when a unit or a limit is not documented."""
    dt, err = _dt(device)
    if err:
        return err
    qs = quantities(dt)
    q = qs.get(key)
    if q is None:
        return f"ERROR: the quantity '{key}' is not in the DT. Quantities: {', '.join(qs)}."
    return describe(q, key)


@mcp.tool()
def get_margins(device: str) -> str:
    """For each quantity with documented limits: last recorded value, distance from the minimum and the
    maximum, and the alarm thresholds. Quantities without documented limits are listed as such."""
    dt, err = _dt(device)
    if err:
        return err
    dev, _ = _device(device)
    qs = quantities(dt)
    vals = latest(dev["id"]["id"], list(qs))
    thr = {}
    for x in dt.get("alarm_rules", []):
        thr.setdefault(x["key"], []).append(f"{x['name']} at {x['threshold']}")
    lines, without = [], []
    for k, q in qs.items():
        lo, hi = q.get("min"), q.get("max")
        if lo is None and hi is None:
            without.append(k)
            continue
        if k not in vals:
            lines.append(f"{k}: limits {lo} / {hi}, no value recorded")
            continue
        ts, v = vals[k]
        parts = [f"{k} = {_r(v)} (on {_when(ts)})"]
        if lo is not None:
            parts.append(f"{_r(v - lo)} above the minimum {lo}")
        if hi is not None:
            parts.append(f"{_r(hi - v)} below the maximum {hi}")
        if thr.get(k):
            parts.append("alarm thresholds: " + "; ".join(thr[k]))
        lines.append(", ".join(parts))
    if without:
        lines.append("Without documented limits: " + ", ".join(without))
    return "\n".join(lines)


MAX_ALARMS = 5000


def alarms(dev_id, status="ANY", start=None, end=None):
    """All the alarms (all the pages, at most MAX_ALARMS), oldest first. Before, only the first page
    of 200: the same result for the tests (3 alarms)."""
    params = {"searchStatus": status, "pageSize": 200, "page": 0, "sortProperty": "createdTime",
              "sortOrder": "ASC"}
    if start:
        params["startTime"] = start
    if end:
        params["endTime"] = end
    out = []
    while len(out) < MAX_ALARMS:
        r = B._c.get(f"/api/alarm/DEVICE/{dev_id}", headers=B._h(), params=params)
        if r.status_code != 200:
            return None
        j = r.json()
        out += j.get("data", [])
        if not j.get("hasNext"):
            break
        params["page"] += 1
    return out


def _cleared(a):
    """True if an alarm has been cleared. Different versions of ThingsBoard say it in different ways: a
    'cleared' field, or a status that starts with CLEARED.
    """
    return a.get("cleared", str(a.get("status", "")).startswith("CLEARED"))


def alarm_line(a):
    """Describe one alarm in one line for the model: name, severity, ACTIVE or cleared, when it opened and,
    if cleared, when it cleared.
    """
    name = a.get("name") or a.get("type")
    cleared = _cleared(a)
    state = "cleared" if cleared else "ACTIVE"
    t0 = a.get("startTs") or a.get("createdTime")
    t1 = a.get("clearTs") or (a.get("endTs") if cleared else None)
    when = f"opened on {_when(t0)}" + (f", cleared on {_when(t1)}" if cleared and t1 else "")
    return f"{name} ({a.get('severity')}): {state}, {when}"


def _no_data_note(dev_id, start=None, end=None):
    """Chat only (DT without data: "nessun allarme" read as "all is well"): no alarms can also mean that
    no data arrived, so there was nothing to check."""
    keys = _ts_keys(dev_id)
    if not keys:
        return (" WARNING: the device has never received data, so there was nothing to check: tell "
                "the operator, do not present it as a good sign.")
    vals = latest(dev_id, keys)
    last = max((ts for ts, _ in vals.values()), default=None)
    if last is not None and start is not None and last < start:
        return (f" WARNING: in the period asked the device received no data (last data on {_when(last)}), "
                "so there was nothing to check: tell the operator.")
    return ""


@mcp.tool()
def get_alarms(device: str, which: Literal["active", "all"] = "all", start: str = "", end: str = "") -> str:
    """Alarms of the device: only the active ones, or all (also the cleared ones), optionally created
    between `start` and `end` (Italian time). Each with name, severity, state and times. Note: the
    time of an alarm is when ThingsBoard processed the data."""
    dev, err = _device(device)
    if err:
        return err
    s = parse_time(start) if start else None
    e = parse_time(end) if end else None
    lst = alarms(dev["id"]["id"], "ACTIVE" if which == "active" else "ANY", s, e)
    if lst is None:
        return "ERROR: reading the alarms failed."
    if not lst:
        out = "No active alarm." if which == "active" else "No alarm."
        return out + (_no_data_note(dev["id"]["id"], s, e) if TIME_NOTE else "")
    if TIME_NOTE and len(lst) > ALARMS_SHOWN:   # chat: a summary instead of a long list, read badly
        names = {}
        for a in lst:
            names[a.get("name") or a.get("type")] = names.get(a.get("name") or a.get("type"), 0) + 1
        active = [a for a in lst if not _cleared(a)]
        out = (f"SUMMARY: {len(lst)} alarms" + (f" since {_when(lst[0].get('startTs') or lst[0].get('createdTime'))}"
               if lst else "") + ": " + ", ".join(f"{n} {k}" for k, n in names.items()) + f". Active now: {len(active)}"
               + (" (" + "; ".join(alarm_line(a) for a in active) + ")" if active else "") + ".\n"
               + f"Last {ALARMS_SHOWN}, from the oldest to the most recent:\n"
               + "\n".join(alarm_line(a) for a in lst[-ALARMS_SHOWN:]))
    else:
        out = f"{len(lst)} alarms:\n" + "\n".join(alarm_line(a) for a in lst)
    if TIME_NOTE:
        out += ("\nWARNING: the times above are those at which ThingsBoard processed the data, not those at "
                "which the values were measured. Do not present them as the time of the event: to know when "
                "a value passed the threshold, look for it in the telemetry (get_crossings).")
    return out


@mcp.tool()
def get_alarm_rules(device: str) -> str:
    """The alarm rules of the device profile, as written in phase 1: name, key, condition, threshold,
    severity and how the threshold was computed (limit, margin and their source)."""
    dt, err = _dt(device)
    if err:
        return err
    rules = dt.get("alarm_rules", [])
    if not rules:
        return "No alarm rule."
    op = {"GREATER_OR_EQUAL": ">=", "LESS_OR_EQUAL": "<=", "GREATER": ">", "LESS": "<"}
    return "\n".join(f"{x['name']} ({x['severity']}): {x['key']} {op.get(x['operation'], x['operation'])} "
                     f"{x['threshold']}. {x.get('description') or ''}" for x in rules)


SHOWN = 10          # passages listed by get_crossings, the most recent ones
ALARMS_SHOWN = 10   # alarms listed by get_alarms in the chat, the most recent ones

def crossings(pts, threshold, direction="both"):
    """Points where a series passes a threshold: [(ts, what, before, after)]. Going above = reaching a
    value >= threshold (as the alarm rules "key >= threshold"); going below = a value < threshold."""
    out = []
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if v0 < threshold <= v1 and direction in ("above", "both"):
            out.append((t1, "goes above", v0, v1))
        elif v0 >= threshold > v1 and direction in ("below", "both"):
            out.append((t1, "goes below", v0, v1))
    return out


def get_crossings(device: str, key: str, threshold: float,
                  direction: Literal["above", "below", "both"] = "both",
                  minutes: int = 1440, start: str = "", end: str = "") -> str:
    """When one telemetry key went above (value >= threshold) or below (value < threshold) a threshold,
    computed from all the points of a window: from `start` to `end` (Italian time, e.g. "2026-11-11 10:00"),
    or the last `minutes` minutes (default 24 hours; for all the data, a `start` before the first data).
    Use it to know when an alarm condition began or ended:
    the times of the alarms are when ThingsBoard processed the data, and the time of the maximum is not
    the time the threshold was passed. The threshold of an alarm is in get_alarm_rules.
    For a key that is 0 or 1 (on/off, open/closed, e.g. pump, gripper) use threshold 0.5: each "goes above" is one
    switching on (a threshold of 0 counts nothing, every value is >= 0)."""
    dev, err = _device(device)
    if err:
        return err
    dev_id = dev["id"]["id"]
    if key not in _ts_keys(dev_id):
        return f"ERROR: the key '{key}' does not exist. Available keys: {', '.join(_ts_keys(dev_id))}."
    s, e, err = _window(start, end, minutes)
    if err:
        return err
    pts, cut = series_window(dev_id, key, s, e)
    if pts is None:
        return "ERROR: reading the telemetry failed."
    window = f"from {_when(s)} to {_when(e)} (Italian time)"
    if not pts:
        last = latest(dev_id, [key]).get(key)
        return (f"No value of {key} {window}."
                + (f" The last recorded value is of {_when(last[0])}: for that period give start and end."
                   if last else ""))
    if cut:   # too many points: only the most recent ones were read
        window += f"; only the last {len(pts)} points read, from {_when(pts[0][0])}"
    th = _r(threshold)
    lines = []
    if pts[0][1] >= threshold and direction in ("above", "both"):
        lines.append(f"already above {th} at the first point of the window ({_r(pts[0][1])} on {_when(pts[0][0])})")
    found = crossings(pts, threshold, direction)
    # only the most recent passages: they are the ones asked about, and a long list is read badly
    if len(found) > SHOWN:
        lines.append(f"(the {len(found) - SHOWN} oldest passages are not listed; the first is of "
                     f"{_when(found[0][0])})")
    for t, what, v0, v1 in found[-SHOWN:]:
        lines.append(f"{what} {th} on {_when(t)} (from {_r(v0)} to {_r(v1)})")
    if not found:
        lines.append("no passage of the threshold")
    last_t, last_v = pts[-1]
    state = "above or equal to the" if last_v >= threshold else "below the"
    # summary on all the passages, whatever `direction`, so the last episode cannot be misread
    every = crossings(pts, threshold, "both")
    ups = [c for c in every if c[1] == "goes above"]
    downs = [c for c in every if c[1] == "goes below"]
    summary = f"SUMMARY: {len(ups)} passages above and {len(downs)} below the threshold in the window."
    if last_v >= threshold:
        start_ep = every[-1][0] if every else pts[0][0]
        summary += (f" Now (last point) it is above the threshold: it has been so without interruption since {_when(start_ep)}"
                    + (" (last passage above)." if every else " (that is, since the start of the window)."))
    else:
        summary += f" Now (last point) it is below the threshold" + (f" since {_when(every[-1][0])}." if every else ".")
    return (f"{key} with respect to the threshold {th} {window}, over {len(pts)} points.\n{summary}\n"
            + "\n".join(lines) + f"\nlast point: {_r(last_v)} on {_when(last_t)} ({state} threshold).")


if TIME_NOTE:   # only in the operator chat: the tests of the thesis keep their seven tools
    mcp.tool()(get_crossings)


if __name__ == "__main__":
    mcp.run()
