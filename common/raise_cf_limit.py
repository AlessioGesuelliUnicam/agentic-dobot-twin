"""Raises the limit of ThingsBoard on calculated fields per entity in the tenant profile (default: 5).

With 4 joints and 2 margins each, the agent needs 8 calculated fields on the profile of the Dobot.
This script logs in as system administrator, finds in the default tenant profile the setting whose
name speaks of calculated fields per entity, shows it, and sets it to the new value.

    python common/raise_cf_limit.py            # shows the setting and sets it to 10
    python common/raise_cf_limit.py --value 0 # 0 = no limit
    python common/raise_cf_limit.py --show-only

System administrator: TB_SYSADMIN / TB_SYSADMIN_PASS (default: the demo account of ThingsBoard CE).
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import argparse
import os

import httpx

TB_URL = os.environ.get("TB_URL", "http://localhost:8080")
USER = os.environ.get("TB_SYSADMIN", "sysadmin@thingsboard.org")
PASS = os.environ.get("TB_SYSADMIN_PASS", "sysadmin")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--value", type=int, default=10)
    p.add_argument("--show-only", action="store_true")
    a = p.parse_args()
    c = httpx.Client(base_url=TB_URL, timeout=20, trust_env=False)
    r = c.post("/api/auth/login", json={"username": USER, "password": PASS})
    r.raise_for_status()
    h = {"X-Authorization": f"Bearer {r.json()['token']}"}
    info = c.get("/api/tenantProfileInfo/default", headers=h)
    info.raise_for_status()
    prof = c.get(f"/api/tenantProfile/{info.json()['id']['id']}", headers=h)
    prof.raise_for_status()
    prof = prof.json()
    conf = prof["profileData"]["configuration"]
    keys = [k for k in conf if "calculatedfield" in k.lower() and "entity" in k.lower()]
    print(f"Tenant profile: {prof['name']}")
    for k in keys:
        print(f"  {k} = {conf[k]}")
    if len(keys) != 1:
        raise SystemExit("There is not exactly one setting on the calculated fields per entity: nothing changed. "
                         "Settings with 'calculated' in the name: "
                         + ", ".join(k for k in conf if "calculated" in k.lower()))
    if a.show_only:
        return
    conf[keys[0]] = a.value
    r = c.post("/api/tenantProfile", json=prof, headers=h)
    r.raise_for_status()
    print(f"Done: {keys[0]} = {r.json()['profileData']['configuration'][keys[0]]}")


if __name__ == "__main__":
    main()
