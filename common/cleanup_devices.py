"""Moves test devices to a "trash" in ThingsBoard, saving their DT first; can also put them back or delete them.

ThingsBoard CE has no folders: the trash is a customer named "Trash" ("Cestino" before 4 Dec 2026). A device assigned to it stays in ThingsBoard,
with its data, but the chat no longer lists it. The names are in a text file, one per line (# = comment).
Without --execute it only shows what it would do. The DT of every device is saved first in kit_dobot_materiale/archivio/deleted_devices/.

    cd kit_dobot
    source .venv/bin/activate
    python common/cleanup_devices.py common/pulizia_elenco.txt                      # only shows
    python common/cleanup_devices.py common/pulizia_elenco.txt --execute             # to the trash
    python common/cleanup_devices.py common/pulizia_elenco.txt --restore --execute  # back from the trash
    python common/cleanup_devices.py common/pulizia_elenco.txt --delete --execute   # deleted for good (no undo)
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import argparse
import json
import os
import re

import thingsboard as C

TRASH = "Trash"
# 1 Dec: the English DTs of the final evaluation (FINALE4) and the devices in use; the Italian ones can go to the trash
KEEP = {"Dobot Magician (LLM flash next EN)",   # source of phase 2: its profile is shared with phase 2 and demo EN
        "Dobot Magician (phase 2)", "Dobot Magician (demo EN)", "Dobot Magician (laboratorio)"}   # never removed


def main():
    p = argparse.ArgumentParser()
    p.add_argument("list")
    p.add_argument("--execute", action="store_true")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--restore", action="store_true", help="takes the devices out of the trash")
    g.add_argument("--delete", action="store_true", help="deletes device and profile for good (no undo)")
    a = p.parse_args()
    names = [l.strip() for l in open(a.list, encoding="utf-8") if l.strip() and not l.lstrip().startswith("#")]
    c = C.client()
    trash = None
    if not a.delete:
        r = c.get("/api/tenant/customers", params={"customerTitle": TRASH})
        if r.status_code == 200 and r.text:
            trash = r.json()["id"]["id"]
        elif a.execute and not a.restore:
            trash = C.check(c.post("/api/customer", json={"title": TRASH}), "creation of the customer Trash")["id"]["id"]
    out = os.path.join(os.path.dirname(_ROOT), "kit_dobot_materiale", "archivio", "deleted_devices")   # 1 Dec: outside the project
    os.makedirs(out, exist_ok=True)
    for name in names:
        if name in KEEP:
            print(f"  keep      {name} (protected)")
            continue
        r = c.get("/api/tenant/devices", params={"deviceName": name})
        if r.status_code != 200 or not r.text:
            print(f"  missing   {name}")
            continue
        dev = r.json()
        in_trash = trash is not None and (dev.get("customerId") or {}).get("id") == trash
        verb = "would restore" if a.restore else ("would delete" if a.delete else "would move to the trash")
        if not a.execute:
            print(f"  {verb} {name}" + ("  (already in the trash)" if in_trash and not a.restore else ""))
            continue
        if a.restore:
            if in_trash:
                C.check(c.delete(f"/api/customer/device/{dev['id']['id']}"), f"restore of {name}")
                print(f"  restored {name}")
            else:
                print(f"  not in the trash: {name}")
            continue
        import export_dt
        dt = export_dt.export(name)
        path = os.path.join(out, re.sub(r"[^\w.-]+", "_", name).strip("_") + ".json")
        json.dump(dt, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        if not a.delete:
            if not in_trash:
                C.check(c.post(f"/api/customer/{trash}/device/{dev['id']['id']}"), f"trash for {name}")
            print(f"  in the trash {name}  (DT saved in {os.path.relpath(path, _ROOT)})")
            continue
        C.check(c.delete(f"/api/device/{dev['id']['id']}"), f"deletion of {name}")
        msg = f"  deleted {name}  (DT saved in {os.path.relpath(path, _ROOT)})"
        prof = dev["deviceProfileId"]["id"]
        pr = c.get(f"/api/deviceProfileInfo/{prof}")
        if pr.status_code == 200 and pr.json().get("name") == dev["type"] == name:
            d = c.delete(f"/api/deviceProfile/{prof}")
            msg += "; profile removed" if d.status_code < 300 else f"; profile kept ({d.status_code})"
        print(msg)
    if not a.execute:
        print("\nNothing was touched: add --execute to do it.")


if __name__ == "__main__":
    main()
