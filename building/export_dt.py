"""Exports the DT of a device from ThingsBoard to a JSON file, to keep it or to compare it with another.

The JSON has the same shape as reference_dt.json (the DT built by hand from the manual), so that
compare_dt.py can compare the DT built by the LLM with the reference.

    python building/export_dt.py "Dobot Magician (LLM)"                      # -> results/dt_Dobot_Magician_LLM.json
    python building/export_dt.py "Dobot Magician (LLM)" --out my_twin.json
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import argparse
import json
import os
import re

import dt_builder_mcp as B


def export(device):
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


def main():
    p = argparse.ArgumentParser()
    p.add_argument("device")
    p.add_argument("--out")
    a = p.parse_args()
    out = a.out or os.path.join("results", "dt_" + re.sub(r"\W+", "_", a.device).strip("_") + ".json")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(export(a.device), f, ensure_ascii=False, indent=2)
    print("Written", out)


if __name__ == "__main__":
    main()
