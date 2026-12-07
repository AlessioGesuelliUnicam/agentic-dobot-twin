"""Creates the device of the real arm, with a device profile of its own, as a copy of a DT already built.

Why: "Dobot Magician (laboratorio)" received the data of the fake arm, and its profile is shared with "phase 2" and with
the DT it was copied from: alarm rules or limits added in the laboratory (for example the limits of J4) would change
the profile of the phase 2 tests too. The new device gets:
  - its own profile (ThingsBoard creates it from the device type);
  - a copy of the server attributes of the source device (meanings, units, limits with source and quotes, alarm
    thresholds);
  - a copy of the alarm rules and of the calculated fields of the source profile, pointed at the new profile.
Nothing is changed on the source device or on its profile.

    cd kit_dobot
    source .venv/bin/activate
    python common/create_lab_device.py                     # from the DT of phase 1 to "Dobot Magician (real arm)"
    python common/create_lab_device.py --source "<device>" --name "<new device>"
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import argparse
import sys

import thingsboard as C

SOURCE = "Dobot Magician (LLM qwen3_8_flash_next 165317)"   # the DT of phase 1 used for phase 2
NAME = "Dobot Magician (real arm)"
DROP = ("id", "createdTime", "tenantId", "version", "entityId", "externalId")   # filled by ThingsBoard


def device(c, name):
    r = c.get("/api/tenant/devices", params={"deviceName": name})
    return r.json() if r.status_code == 200 and r.text else None


def listed(c, paths, pid):
    """The items (alarm rules or calculated fields) of a profile; the REST path changes between 4.x releases."""
    for path in paths:
        r = c.get(path.format(id=pid), params={"pageSize": 100, "page": 0})
        if r.status_code == 200 and r.text:
            body = r.json()
            return body.get("data", body) if isinstance(body, dict) else body
    return None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--source", default=SOURCE, help=f"device to copy (default '{SOURCE}')")
    p.add_argument("--name", default=NAME, help=f"name of the new device and of its profile (default '{NAME}')")
    a = p.parse_args()
    c = C.client()
    src = device(c, a.source)
    if src is None:
        sys.exit(f"Device '{a.source}' not found.")
    if device(c, a.name) is not None:
        sys.exit(f"The device '{a.name}' already exists: I leave it alone.")
    if a.name == src["type"]:
        sys.exit("The new profile must have a name different from that of the source device.")

    # 1. device and its own profile (the type names the profile; ThingsBoard creates it)
    dev = C.check(c.post("/api/device", json={"name": a.name, "type": a.name,
                                              "label": f"real arm; DT copied from '{a.source}'"}), "Creation of the device")
    pid, src_pid = dev["deviceProfileId"]["id"], src["deviceProfileId"]["id"]
    if pid == src_pid:
        sys.exit("ThingsBoard put the new device on the same profile: I stop.")
    print(f"Device '{a.name}' created, new profile '{dev['type']}'.")

    # 2. server attributes (the DT: meanings, units, limits, sources, thresholds)
    attrs = C.check(c.get(f"/api/plugins/telemetry/DEVICE/{src['id']['id']}/values/attributes/SERVER_SCOPE"),
                    "Reading of the attributes")
    C.check(c.post(f"/api/plugins/telemetry/DEVICE/{dev['id']['id']}/attributes/SERVER_SCOPE",
                   json={x["key"]: x["value"] for x in attrs}), "Copy of the attributes")
    print(f"  {len(attrs)} attributes copied.")

    # 3. alarm rules of the profile
    rules = listed(c, ("/api/alarm/rules/DEVICE_PROFILE/{id}",), src_pid)
    if rules is None:
        sys.exit("Cannot read the alarm rules of the source profile.")
    for rule in rules:
        body = {k: v for k, v in rule.items() if k not in DROP}
        body["entityId"] = {"entityType": "DEVICE_PROFILE", "id": pid}
        C.check(c.post("/api/alarm/rule", json=body), f"Copy of the rule '{rule.get('name')}'")
    print(f"  {len(rules)} alarm rules copied: {', '.join(r.get('name', '?') for r in rules)}.")

    # 4. calculated fields of the profile
    fields = listed(c, ("/api/calculatedField/DEVICE_PROFILE/{id}", "/api/DEVICE_PROFILE/{id}/calculatedFields"), src_pid)
    if fields is None:
        sys.exit("Cannot read the calculated fields of the source profile.")
    for f in fields:
        body = {k: v for k, v in f.items() if k not in DROP}
        body["entityId"] = {"entityType": "DEVICE_PROFILE", "id": pid}
        C.check(c.post("/api/calculatedField", json=body), f"Copy of the field '{f.get('name')}'")
    print(f"  {len(fields)} calculated fields copied.")

    # 5. check: the new profile has the same rules and fields
    n_rules = len(listed(c, ("/api/alarm/rules/DEVICE_PROFILE/{id}",), pid) or [])
    n_fields = len(listed(c, ("/api/calculatedField/DEVICE_PROFILE/{id}", "/api/DEVICE_PROFILE/{id}/calculatedFields"),
                          pid) or [])
    ok = n_rules == len(rules) and n_fields == len(fields)
    print(f"Check: new profile with {n_rules} rules and {n_fields} calculated fields: {'OK' if ok else 'DOES NOT MATCH'}.")
    print(f"\nFor the bridge:  python bridge/dobot_bridge.py --device \"{a.name}\" --commands\n"
          f"In the chat: choose the device \"{a.name}\" in the menu of the devices.")


if __name__ == "__main__":
    main()
