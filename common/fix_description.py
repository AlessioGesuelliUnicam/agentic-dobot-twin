"""3 Dec 2026: correct the meaning of cycle_count in the DTs of the Dobot (real and emulated arm).
Since 2 Dec cycle_count counts the cycles of the station that is running (it restarts from 0 when a station
starts and is sent at the end of each cycle); the DT still said "since the bridge was started".
Only the "meaning" field changes: unit, limits, source, evidence and provenance stay as they are.
The old value is printed and saved in kit_dobot_materiale/archivio/versioni_precedenti/.

  python common/fix_description.py            # shows the current meaning, changes nothing
  python common/fix_description.py --write   # writes the new meaning
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import thingsboard as C

DEVICES = ["Dobot Magician (real arm)", "Dobot Magician (emulated arm)"]
KEY = "cycle_count"
NEW = ("Number of cycles completed by the pick-and-place station that is running, or by the last one that ran. "
       "It restarts from 0 when a station is started and is sent once at the end of each cycle.")
ARCHIVE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "kit_dobot_materiale", "archivio", "versioni_precedenti")


def main():
    write = "--write" in sys.argv
    c = C.client()
    saved = {}
    for name in DEVICES:
        r = c.get("/api/tenant/devices", params={"deviceName": name})
        if r.status_code != 200 or not r.text:
            print(f"{name}: device not found, skipped")
            continue
        dev_id = r.json()["id"]["id"]
        attrs = {a["key"]: a["value"] for a in
                 C.check(c.get(f"/api/plugins/telemetry/DEVICE/{dev_id}/values/attributes/SERVER_SCOPE",
                               params={"keys": f"dt_{KEY}"}), "Reading the attributes")}
        raw = attrs.get(f"dt_{KEY}")
        if raw is None:
            print(f"{name}: dt_{KEY} not in the DT, skipped")
            continue
        doc = json.loads(raw) if isinstance(raw, str) else raw
        print(f"{name}\n  now: {doc.get('meaning')}")
        saved[name] = raw
        if write:
            doc["meaning"] = NEW
            C.check(c.post(f"/api/plugins/telemetry/DEVICE/{dev_id}/attributes/SERVER_SCOPE",
                           json={f"dt_{KEY}": json.dumps(doc, ensure_ascii=False)}), "Writing the attribute")
            print(f"  new: {NEW}")
    if write and saved:
        os.makedirs(ARCHIVE, exist_ok=True)
        path = os.path.join(ARCHIVE, f"dt_{KEY}_{time.strftime('%Y%m%d_%H%M%S')}.json")
        with open(path, "w") as f:
            json.dump(saved, f, ensure_ascii=False, indent=2)
        print(f"Old values saved in {path}")
    elif not write:
        print("\nNothing written. Run again with --write to write the new meaning.")


if __name__ == "__main__":
    main()
