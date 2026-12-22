"""MCP tools to build a Digital Twin in ThingsBoard CE 4.3 (phase 1, category 1: the LLM builds the DT).

These are the tools the official MCP server does not have. As in Köhle et al., each tool checks its
input and, if something is wrong, returns an error message to the LLM instead of writing.
Design rules: an alarm can only be built on a limit that has already been documented with its source,
so the LLM cannot invent thresholds (the limit of Kim et al.); and a unit or a limit is accepted only
if it appears on the cited page of a document in manuals/ or was given by the operator (ask_operator
in the agent), so the LLM cannot pass a guess off as documentation. DT_CHECK_SOURCES=0 switches the
second check off (only for tests with made-up limits).

Tools:
  create_device          device + profile (from its type) + credentials, with the quantities it will send
  list_quantities        quantities of the device (declared or already received), with what is documented
  describe_quantity      meaning, unit, limits and source of one quantity  -> device attributes
  add_limit_alarm        alarm when a quantity gets within a margin of its documented limit -> alarm rule
  add_margin_field       distance of a quantity from its documented limit -> calculated field
  list_alarm_rules       re-reads the alarm rules of the profile, to check what was written
  dt_summary             re-reads the whole DT: quantities, limits, sources, alarm rules, calculated fields

Run as an MCP server over stdio:  python mcp_servers/dt_builder_mcp.py
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import json
import os
import re
from typing import Literal

import logging

import httpx
from mcp.server.mcpserver import MCPServer

import documents as D

TB_URL = os.environ.get("TB_URL", "http://localhost:8080")
TB_USER = os.environ.get("TB_USER", "tenant@thingsboard.org")
TB_PASS = os.environ.get("TB_PASS", "tenant")
CHECK_SOURCES = os.environ.get("DT_CHECK_SOURCES", "1") != "0"
# chat only (Festo CPE18): a quote with several different ranges ("2.5 … 10 2 … 10 2.5 … 10", one per column of
# a table whose merged cells are lost in the text) does not say which one is this device's: the limit is not accepted
# from the document and the agent must ask. The tests of phase 1 run without it, as they were run.
CHECK_AMBIGUOUS = os.environ.get("DT_AMBIGUOUS_RANGES") == "1"
_RANGE = re.compile(r"([-+]?\d+(?:[.,]\d+)?)\s*°?\w{0,2}\s*(?:…|\.\.\.|-|to|~)\s*([-+]?\d+(?:[.,]\d+)?)")


def _ranges(text):
    """The ranges "a … b" written in a quote, as pairs of numbers."""
    t = D.normalize(text)
    return {(float(a.replace(",", ".")), float(b.replace(",", "."))) for a, b in _RANGE.findall(t)}


def _ambiguous(values, evidence, prov):
    """The quotes that give a limit taken from a document and offer different values for it (several ranges)."""
    out = []
    for field in ("min", "max"):
        if prov.get(field) not in ("document", "documento"):
            continue
        for q in [x for x in re.split(r"\s*\|\s*", evidence or "") if x.strip()]:   # not on "…": it is in the ranges
            rs = _ranges(q)
            ends = {r[0] if field == "min" else r[1] for r in rs}   # "2.5 … 10 2 … 10": the max 10 is clear
            if D.value_on_page(field, values[field], q) and len(ends) > 1:
                out.append((field, q, sorted(rs)))
    return out

logging.getLogger("httpx").setLevel(logging.WARNING)
mcp = MCPServer("dt-builder-prototype")
_tok = {"v": None}


class _TBClient(httpx.Client):
    """httpx client that logs in again when the token of ThingsBoard has expired (401) and repeats the
    request once. In a long run (e.g. a model that reasons for hours) the token expires midway."""

    def send(self, request, **kwargs):
        """Send a request; if ThingsBoard answers 401 (the login token has expired), log in again and
        repeat the request once with the new token. The login request itself is never repeated.
        """
        r = super().send(request, **kwargs)
        if r.status_code == 401 and request.url.path != "/api/auth/login" and "X-Authorization" in request.headers:
            _tok["v"] = None
            request.headers["X-Authorization"] = _h()["X-Authorization"]
            r = super().send(request, **kwargs)
        return r


_c = _TBClient(base_url=TB_URL, timeout=20, trust_env=False)


def _h():
    """The header that authorises a request to ThingsBoard. The token is obtained with a login the first time
    and then kept in _tok, until a 401 clears it.
    """
    if _tok["v"] is None:
        r = _c.post("/api/auth/login", json={"username": TB_USER, "password": TB_PASS})
        r.raise_for_status()
        _tok["v"] = r.json()["token"]
    return {"X-Authorization": f"Bearer {_tok['v']}"}


def _device(name):
    """Find a device by name and return it as a dict, or None if it does not exist."""
    r = _c.get("/api/tenant/devices", params={"deviceName": name}, headers=_h())
    if r.status_code != 200 or not r.text:
        return None
    return r.json()


def _keys(dev_id):
    """The telemetry keys that ThingsBoard has received for a device (for example x, y, j1...), or an empty
    list.
    """
    r = _c.get(f"/api/plugins/telemetry/DEVICE/{dev_id}/keys/timeseries", headers=_h())
    return r.json() if r.status_code == 200 else []


def _server_attrs(dev_id):
    """The server attributes of a device as a dict {name: value}: the DT keeps meanings, units, limits,
    sources and thresholds there.
    """
    r = _c.get(f"/api/plugins/telemetry/DEVICE/{dev_id}/values/attributes/SERVER_SCOPE", headers=_h())
    return {a["key"]: a["value"] for a in r.json()} if r.status_code == 200 else {}


def _declared(attrs):
    """Quantities declared with create_device (the keys the bridge script will send)."""
    raw = attrs.get("dt_declared_keys")
    try:
        return json.loads(raw) if isinstance(raw, str) else (raw or [])
    except ValueError:
        return []


def _known_keys(dev_id, attrs=None):
    """Keys the LLM may document: declared with create_device or already received as telemetry.
    Anything else is refused, so the LLM cannot invent a quantity."""
    attrs = _server_attrs(dev_id) if attrs is None else attrs
    return sorted(set(_keys(dev_id)) | set(_declared(attrs)))


_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")


def _profile_id(dev):
    """The id of the device profile of a device: alarm rules and calculated fields belong to the profile."""
    return dev["deviceProfileId"]["id"]


def _err(msg):
    """The text of a refusal for the model: it always ends with 'Nothing was written.', so the model knows
    that the twin did not change.
    """
    return f"ERROR: {msg} Nothing was written."


def _same_name(path, name):
    """If an alarm rule / calculated field with this name already exists, return its id and version,
    so that saving it again updates it instead of creating a duplicate."""
    r = _c.get(path, params={"pageSize": 100, "page": 0}, headers=_h())
    if r.status_code == 200:
        for x in r.json().get("data", []):
            if x.get("name") == name:
                return {"id": x["id"], "version": x.get("version")}
    return {}


def _grounding(key, source, values, evidence=""):
    """For each given unit/limit: 'operator' if the operator gave it; 'document' if it is inside a quote
    (`evidence`) that is found word for word on a page cited in `source`; otherwise it is a problem.
    Returns (provenance, problems). A unit or number that is somewhere on the page is not enough: it must
    be in the words the LLM copied, so that "mm" of another part on the same page does not count."""
    prov, problems = {}, []
    pages = D.cited_pages(source, D.load_documents()) if CHECK_SOURCES else []
    ops = D.operator_answers(key) if CHECK_SOURCES else {}
    # Split the evidence into quotes and keep apart those found word for word on the cited pages and those that are
    # not there.
    quotes, missing = D.quotes_on_pages(evidence, pages) if CHECK_SOURCES else ([], [])
    for field, val in values.items():
        if val in (None, ""):
            continue
        if not CHECK_SOURCES:
            prov[field] = "not verified"
        # The value is the one we gave in an answer to ask_operator: accepted, with provenance operator.
        elif field in ops and D.same_value(ops[field], val):
            prov[field] = "operator"
        # The value is written in one of the quotes found on the cited pages: accepted, with provenance document.
        elif any(D.value_on_page(field, val, q) for q in quotes):
            prov[field] = "document"
        else:
            problems.append(f"{field}={val}")
    short = [q for q in missing if D.too_short(q)]
    if problems and short:
        problems.append("quote made only of a number (" + " | ".join(f"«{q[:40]}»" for q in short) + "): "
                        "it does not say what it refers to; copy also the words around it, for example the name of the joint")
    if problems and len(short) < len(missing):
        problems.append("quote not found on the cited pages: " +
                        " | ".join(f"«{q[:80]}»" for q in missing if q not in short))
    elif problems and not D.split_quotes(evidence):
        problems.append("evidence is missing (the exact words of the page that state the value)")
    return prov, problems


@mcp.tool()
def create_device(device: str, profile: str, keys: list[str], source: str, label: str = "") -> str:
    """Create the device of the DT and its device profile (named `profile`), with the access token the
    bridge script will use. `keys` are the telemetry quantities the device will send, exactly as the
    bridge names them; `source` says where they come from. If the device already exists with the same
    profile, only the declared quantities are updated. The access token is never shown."""
    if not device.strip() or not profile.strip():
        return _err("the names of the device and of the profile are needed.")
    if not source.strip():
        return _err("the source of the quantities is missing: give document and page, or the bridge script.")
    if not keys:
        return _err("at least one quantity is needed.")
    bad = [k for k in keys if not _KEY_RE.match(k)]
    if bad:
        return _err(f"invalid quantity names: {', '.join(bad)} (only letters, digits and _).")
    if len(set(keys)) != len(keys):
        return _err("some quantities are repeated.")
    dev = _device(device)
    created = dev is None
    if dev is not None and dev["type"] != profile:
        return _err(f"the device '{device}' already exists with the profile '{dev['type']}', not '{profile}'.")
    if created:
        r = _c.post("/api/device", json={"name": device, "type": profile, "label": label}, headers=_h())
        if r.status_code >= 300:
            return _err(f"ThingsBoard refused the device ({r.status_code}): {r.text[:300]}")
        dev = r.json()
    dev_id = dev["id"]["id"]
    r = _c.get(f"/api/device/{dev_id}/credentials", headers=_h())
    has_token = r.status_code == 200 and bool((r.json() or {}).get("credentialsId"))
    attrs = {"dt_declared_keys": json.dumps(keys), "dt_declared_keys_source": source}
    r = _c.post(f"/api/plugins/telemetry/DEVICE/{dev_id}/attributes/SERVER_SCOPE", json=attrs, headers=_h())
    if r.status_code >= 300:
        return _err(f"ThingsBoard answered {r.status_code}: {r.text[:300]}")
    what = "created" if created else "already existing, quantities updated"
    return (f"OK: device '{device}' {what}, profile '{dev['type']}', "
            f"credentials {'ready for the bridge script' if has_token else 'NOT found'}. "
            f"Declared quantities: {', '.join(keys)}.")


@mcp.tool()
def list_quantities(device: str) -> str:
    """List the telemetry keys of a device and, for each, what is already documented in the DT
    (meaning, unit, limits, source). Call this first."""
    dev = _device(device)
    if dev is None:
        return _err(f"the device '{device}' does not exist.")
    dev_id = dev["id"]["id"]
    attrs = _server_attrs(dev_id)
    received = set(_keys(dev_id))
    lines = [f"Device '{device}', profile '{dev['type']}':"]
    for k in _known_keys(dev_id, attrs):
        k_state = "" if k in received else " (declared, no data received yet)"
        doc = attrs.get(f"dt_{k}")
        lines.append(f"- {k}{k_state}: " + (doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False)
                                            if doc else "not documented yet"))
    return "\n".join(lines)


@mcp.tool()
def describe_quantity(device: str, key: str, meaning: str, source: str, unit: str = "",
                      min_value: float | None = None, max_value: float | None = None, evidence: str = "") -> str:
    """Document one telemetry quantity in the DT: what it measures, its unit and, if the documentation
    gives them, its minimum and maximum. `source` must say where each item was found: document title and
    page exactly as search_manual gives them, and "operator" for what the operator told you.
    `evidence`: for every unit or limit taken from a document, the exact words copied from the cited page
    that state it (several pieces separated by " | "), e.g. "Motion range Base -90°-90°".
    A unit or a limit that is not in those words, or whose words are not on the cited page, and that
    was not given by the operator, is refused.
    Do not guess: leave unit/min_value/max_value empty if nobody gives them."""
    dev = _device(device)
    if dev is None:
        return _err(f"the device '{device}' does not exist.")
    dev_id = dev["id"]["id"]
    keys = _known_keys(dev_id)
    if key not in keys:
        return _err(f"the quantity '{key}' is neither declared nor received. Available quantities: {', '.join(keys)}.")
    if not source.strip():
        return _err("the source is missing: give document and page.")
    if min_value is not None and max_value is not None and min_value >= max_value:
        return _err(f"the minimum ({min_value}) must be lower than the maximum ({max_value}).")
    prov, problems = _grounding(key, source, {"unit": unit, "min": min_value, "max": max_value}, evidence)
    amb = _ambiguous({"min": min_value, "max": max_value}, evidence, prov) if CHECK_AMBIGUOUS and not problems else []
    if amb:
        shown = "; ".join(" … ".join(f"{x:g}" for x in r) for r in amb[0][2])
        return _err(f"the quote «{amb[0][1][:120]}» contains several different ranges ({shown}): the text does not "
                    "say which one holds for this device (for example different columns or variants of a table). "
                    "Do not choose: ask the operator with ask_operator which one holds, citing the possible values and the "
                    "page; if they answer, write \"operator\" in the source.")
    if problems:
        checked = D.describe_pages(D.cited_pages(source, D.load_documents()))
        return _err(f"these values are not in the words quoted in evidence (found on the cited pages) and "
                    f"the operator did not give them: {'; '.join(problems)}. Pages checked: {checked}. Cite title "
                    f"and page as search_manual gives them and copy into evidence the exact words of the page; leave "
                    f"the field empty if the documents do not say it, or ask the operator with ask_operator.")
    doc = {"meaning": meaning, "unit": unit, "min": min_value, "max": max_value, "source": source,
           "evidence": evidence, "provenance": prov}
    attrs = {f"dt_{key}": json.dumps(doc, ensure_ascii=False)}
    if min_value is not None:
        attrs[f"{key}_min"] = min_value
    if max_value is not None:
        attrs[f"{key}_max"] = max_value
    r = _c.post(f"/api/plugins/telemetry/DEVICE/{dev_id}/attributes/SERVER_SCOPE", json=attrs, headers=_h())
    if r.status_code >= 300:
        return _err(f"ThingsBoard answered {r.status_code}: {r.text[:300]}")
    empty = [f for f, v in (("unit", unit), ("min_value", min_value), ("max_value", max_value)) if v in (None, "")]
    note = ""
    if empty:
        note = (f" Empty fields: {', '.join(empty)}. If no document gives them, or different documents give different "
                "values, ask the operator with ask_operator before finishing.")
    return f"OK: '{key}' documented ({', '.join(attrs)}).{note}"


def _cond(key, op, arg):
    """Build, in the format of ThingsBoard, the condition of an alarm rule: the telemetry key compared with
    op (for example GREATER_OR_EQUAL) against the value of an attribute arg (the threshold), not a fixed
    number. If the threshold attribute changes, the rule follows it without being rewritten.
    """
    return {"type": "SIMPLE", "expression": {"type": "SIMPLE", "filters": [
        {"argument": key, "valueType": "NUMERIC",
         "predicates": [{"type": "NUMERIC", "operation": op, "value": {"dynamicValueArgument": arg}}]}]}}


@mcp.tool()
def add_limit_alarm(device: str, key: str, bound: Literal["max", "min"], margin: float,
                    severity: Literal["CRITICAL", "MAJOR", "MINOR", "WARNING"], source: str) -> str:
    """Add an alarm rule to the device profile: the alarm starts when `key` gets within `margin` of its
    documented limit (`bound` = max or min) and clears when it moves back. The limit must already be
    documented with describe_quantity; `source` says where the margin or the rule comes from."""
    dev = _device(device)
    if dev is None:
        return _err(f"the device '{device}' does not exist.")
    dev_id = dev["id"]["id"]
    attrs = _server_attrs(dev_id)
    if key not in _known_keys(dev_id, attrs):
        return _err(f"the quantity '{key}' is neither declared nor received.")
    if not source.strip():
        return _err("the source of the rule or of the margin is missing.")
    limit = attrs.get(f"{key}_{bound}")
    if limit is None:
        return _err(f"the '{bound}' limit of '{key}' is not documented: first use describe_quantity with the source.")
    if margin < 0:
        return _err("the margin must be positive or zero.")
    threshold = float(limit) - margin if bound == "max" else float(limit) + margin
    thr_key = f"{key}_alarm_{bound}"
    r = _c.post(f"/api/plugins/telemetry/DEVICE/{dev_id}/attributes/SERVER_SCOPE",
                json={thr_key: threshold}, headers=_h())
    if r.status_code >= 300:
        return _err(f"ThingsBoard answered {r.status_code}: {r.text[:300]}")
    start, stop = ("GREATER_OR_EQUAL", "LESS") if bound == "max" else ("LESS_OR_EQUAL", "GREATER")
    name = f"{key} near {'maximum' if bound == 'max' else 'minimum'}"
    body = {"entityId": {"entityType": "DEVICE_PROFILE", "id": _profile_id(dev)}, "name": name,
            "additionalInfo": {"description": f"Threshold = {bound} limit {limit} {'-' if bound == 'max' else '+'} "
                                              f"margin {margin}. Source: {source}"},
            "configuration": {"type": "ALARM",
                              "arguments": {key: {"refEntityKey": {"key": key, "type": "TS_LATEST"}},
                                            thr_key: {"refEntityKey": {"key": thr_key, "type": "ATTRIBUTE",
                                                                       "scope": "SERVER_SCOPE"}}},
                              "createRules": {severity: {"condition": _cond(key, start, thr_key)}},
                              "clearRule": {"condition": _cond(key, stop, thr_key)}}}
    body.update(_same_name(f"/api/alarm/rules/DEVICE_PROFILE/{_profile_id(dev)}", name))
    r = _c.post("/api/alarm/rule", json=body, headers=_h())
    if r.status_code >= 300:
        return _err(f"ThingsBoard refused the rule ({r.status_code}): {r.text[:300]}")
    return f"OK: rule '{name}' on the profile '{dev['type']}', starts at {threshold} ({severity})."


@mcp.tool()
def add_margin_field(device: str, key: str, bound: Literal["max", "min"]) -> str:
    """Add a calculated field to the device profile: the distance of `key` from its documented limit,
    saved as the telemetry key `<key>_margin_<bound>`. The limit must already be documented."""
    dev = _device(device)
    if dev is None:
        return _err(f"the device '{device}' does not exist.")
    dev_id = dev["id"]["id"]
    lim_key = f"{key}_{bound}"
    if lim_key not in _server_attrs(dev_id):
        return _err(f"the '{bound}' limit of '{key}' is not documented: first use describe_quantity with the source.")
    expr = f"{lim_key} - {key}" if bound == "max" else f"{key} - {lim_key}"
    out = f"{key}_margin_{bound}"
    body = {"entityId": {"entityType": "DEVICE_PROFILE", "id": _profile_id(dev)}, "type": "SIMPLE",
            "name": f"Margin of {key} from {bound}",
            "configuration": {"type": "SIMPLE",
                              "arguments": {key: {"refEntityKey": {"key": key, "type": "TS_LATEST"}},
                                            lim_key: {"refEntityKey": {"key": lim_key, "type": "ATTRIBUTE",
                                                                       "scope": "SERVER_SCOPE"}}},
                              "expression": expr,
                              "output": {"type": "TIME_SERIES", "name": out, "decimalsByDefault": 2}}}
    for path in _CF_PATHS:
        found = _same_name(path.format(id=_profile_id(dev)), body["name"])
        if found:
            body.update(found)
            break
    r = _c.post("/api/calculatedField", json=body, headers=_h())
    if r.status_code >= 300:
        return _err(f"ThingsBoard refused the calculated field ({r.status_code}): {r.text[:300]}")
    return f"OK: calculated field '{out}' = {expr}."


def _rule_lines(dev):
    """Read the alarm rules of the profile of a device and write one line per rule: name, severity, key,
    comparison, threshold and description. Returns (lines, None), or (None, reason) if ThingsBoard
    refuses.
    """
    r = _c.get(f"/api/alarm/rules/DEVICE_PROFILE/{_profile_id(dev)}", params={"pageSize": 50, "page": 0},
               headers=_h())
    if r.status_code >= 300:
        return None, f"ThingsBoard answered {r.status_code}: {r.text[:300]}"
    lines = []
    for rule in r.json()["data"]:
        conf = rule["configuration"]
        for sev, cr in conf["createRules"].items():
            f = cr["condition"]["expression"].get("filters", [{}])[0]
            p = (f.get("predicates") or [{}])[0]
            v = p.get("value", {})
            lines.append(f"- {rule['name']} [{sev}]: {f.get('argument')} {p.get('operation')} "
                         f"{v['staticValue'] if v.get('staticValue') is not None else v.get('dynamicValueArgument')}"
                         f" | {(rule.get('additionalInfo') or {}).get('description', '')}")
    return lines, None


# The REST path that lists calculated fields is not the same in every 4.x release: try both.
_CF_PATHS = ("/api/calculatedField/DEVICE_PROFILE/{id}", "/api/DEVICE_PROFILE/{id}/calculatedFields")


def _calc_fields(dev):
    """Read the calculated fields of the profile of a device. Different versions of ThingsBoard use different
    paths for this list (_CF_PATHS): the first that answers is used. Returns the list, or None.
    """
    for path in _CF_PATHS:
        r = _c.get(path.format(id=_profile_id(dev)), params={"pageSize": 100, "page": 0}, headers=_h())
        if r.status_code == 200 and r.text:
            body = r.json()
            return body.get("data", body) if isinstance(body, dict) else body
    return None


@mcp.tool()
def list_alarm_rules(device: str) -> str:
    """Re-read the alarm rules of the device profile, in short form, to check what was written."""
    dev = _device(device)
    if dev is None:
        return _err(f"the device '{device}' does not exist.")
    lines, err = _rule_lines(dev)
    if err:
        return _err(err)
    return "\n".join(lines) or "No alarm rule on the profile."


@mcp.tool()
def dt_summary(device: str) -> str:
    """Re-read the whole DT built so far: declared quantities and their source, what is documented for
    each (meaning, unit, limits, source), the alarm rules and the calculated fields. Call it at the end
    to check the result and to list what the documentation did not give."""
    dev = _device(device)
    if dev is None:
        return _err(f"the device '{device}' does not exist.")
    dev_id = dev["id"]["id"]
    attrs = _server_attrs(dev_id)
    out = [f"DT of the device '{device}' (profile '{dev['type']}')",
           f"Declared quantities: {', '.join(_declared(attrs)) or 'none'}"
           f" | source: {attrs.get('dt_declared_keys_source', '-')}", "Documented quantities:"]
    gaps = []
    for k in _known_keys(dev_id, attrs):
        raw = attrs.get(f"dt_{k}")
        if not raw:
            out.append(f"- {k}: not documented")
            gaps.append(f"{k}: everything")
            continue
        d = json.loads(raw) if isinstance(raw, str) else raw
        prov = d.get("provenance") or {}
        out.append(f"- {k}: {d.get('meaning')} [{d.get('unit')}], min {d.get('min')}, max {d.get('max')}"
                   f" | source: {d.get('source')}" + (f" | checked: {prov}" if prov else ""))
        if d.get("min") is None and d.get("max") is None:
            gaps.append(f"{k}: limits")
    lines, err = _rule_lines(dev)
    out.append("Alarm rules:")
    out += (lines or ["- none"]) if not err else [f"- not read: {err}"]
    cfs = _calc_fields(dev)
    out.append("Calculated fields:")
    if cfs is None:
        out.append("- not readable through the API in this version of ThingsBoard")
    else:
        out += [f"- {cf.get('name')}: {(cf.get('configuration') or {}).get('expression')}" for cf in cfs] or ["- none"]
    undocumented = [g.split(":")[0] for g in gaps if g.endswith("everything")]
    if undocumented:
        out.insert(0, f"WARNING: quantities not documented yet: {', '.join(undocumented)}. Search the documents for "
                      "their meaning and document them, even without unit or limits.")
    out.append("Missing from the documentation: " + ("; ".join(gaps) if gaps else "nothing"))
    return "\n".join(out)


if __name__ == "__main__":
    mcp.run()
