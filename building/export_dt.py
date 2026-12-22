"""Exports the DT of a device from ThingsBoard to a JSON file: the declared quantities, what is documented for
each of them with its source, the alarm rules and the calculated fields. The building agent, the operator chat
and the reading tools (dt_reader_mcp.py) call export().
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import json

import dt_builder_mcp as B


def export(device):
    """Read from ThingsBoard the whole DT of a device and return it as a plain dict.

    It contains: the quantities with meaning, unit, limits, source, quoted words and provenance (from the
    attributes dt_<key>); the alarm rules of the profile, each with name, severity, key, comparison,
    threshold and description (the threshold is read from its attribute when the rule points to one); and
    the calculated fields with their expression and output (None if they cannot be read). The chat
    shows it as the card of the DT.
    """
    dev = B._device(device)
    if dev is None:
        raise SystemExit(f"The device '{device}' does not exist.")
    dev_id = dev["id"]["id"]
    attrs = B._server_attrs(dev_id)
    quantities = {}
    for k in B._known_keys(dev_id, attrs):
        raw = attrs.get(f"dt_{k}")
        d = (json.loads(raw) if isinstance(raw, str) else raw) if raw else {}
        quantities[k] = {f: d.get(f) for f in ("meaning", "unit", "min", "max", "source", "evidence", "provenance")}
    rules = []
    r = B._c.get(f"/api/alarm/rules/DEVICE_PROFILE/{B._profile_id(dev)}", params={"pageSize": 100, "page": 0},
                 headers=B._h())
    for rule in (r.json().get("data", []) if r.status_code == 200 else []):
        for sev, cr in rule["configuration"]["createRules"].items():
            f = cr["condition"]["expression"].get("filters", [{}])[0]
            p = (f.get("predicates") or [{}])[0]
            v = p.get("value", {})
            thr = v.get("staticValue")
            if thr is None and v.get("dynamicValueArgument"):
                thr = attrs.get(v["dynamicValueArgument"])
            rules.append({"name": rule["name"], "severity": sev, "key": f.get("argument"),
                          "operation": p.get("operation"), "threshold": thr,
                          "description": (rule.get("additionalInfo") or {}).get("description", "")})
    cfs = B._calc_fields(dev)
    fields = None if cfs is None else [
        {"name": cf.get("name"), "expression": (cf.get("configuration") or {}).get("expression"),
         "output": ((cf.get("configuration") or {}).get("output") or {}).get("name")} for cf in cfs]
    return {"device": device, "profile": dev["type"], "declared_keys": B._declared(attrs),
            "declared_keys_source": attrs.get("dt_declared_keys_source"), "quantities": quantities,
            "alarm_rules": rules, "calculated_fields": fields}
