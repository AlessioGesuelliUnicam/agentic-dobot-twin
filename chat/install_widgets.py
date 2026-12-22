"""Install the widgets of the Dobot in ThingsBoard and the dashboard "Dobot Magician - assistant":
  - "Dobot arm state" (state_widget/): joints in real time with limits, alarm thresholds and margins, alarms;
  - "Dobot assistant (LLM)" (chat_widget/): the chat with the agent of chat_server.py.
Run it again after changing the widget files: it updates the widgets and the dashboard in place.

    python chat/install_widgets.py
    python chat/install_widgets.py --device "Dobot Magician (phase 2)"   # device shown by "Arm state"
    python chat/install_widgets.py --home          # also makes the dashboard the tenant's Home page
    python chat/install_widgets.py --remove-home    # only puts the usual Home page back

The device default is CHAT_DEVICE in .env (the same the chat reads), else "Dobot Magician (real arm)".
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import argparse
import json
import os
import re
import uuid

from thingsboard import check, client

TITLE = "Dobot Magician - assistant"
OLD_TITLES = ()   # titles of earlier versions of the dashboard, renamed instead of duplicated
HERE = os.path.dirname(os.path.abspath(__file__))
WIDGETS = {   # fqn: (folder, name, description)
    "dobot_chat": ("chat_widget", "Dobot assistant (LLM)",
                   "Chat with the agent that reads the DT of the Dobot Magician (chat_server.py)"),
    "dobot_state": ("state_widget", "Dobot arm state",
                    "Joints in real time with limits, thresholds and margins of the DT, and alarms"),
}


def default_device():
    """The device shown by the 'Arm state' widget when none is given: CHAT_DEVICE from the .env file,
    otherwise the device of the real arm.
    """
    try:
        for line in open(os.path.join(_ROOT, ".env"), encoding="utf-8"):
            if line.startswith("CHAT_DEVICE="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return "Dobot Magician (real arm)"


def read(folder, name):
    """Read one file (HTML, CSS or JavaScript) of a widget from its folder next to this script."""
    with open(os.path.join(HERE, folder, name), encoding="utf-8") as f:
        return f.read()


def widget_config(settings, padding="12px"):
    """The configuration ThingsBoard needs for a widget placed on a dashboard: no data sources (the widgets
    read the chat server themselves), no title, white background, the given padding and settings.
    """
    return {"datasources": [], "showTitle": False, "backgroundColor": "#ffffff", "color": "rgba(0, 0, 0, 0.87)",
            "padding": padding, "dropShadow": True, "enableFullscreen": True, "settings": settings}


def install_widget(c, fqn, settings):
    """Creates or updates the tenant widget `fqn`; deletes the copies left by earlier installs (fqn + digits)."""
    folder, name, description = WIDGETS[fqn]
    body = {"fqn": fqn, "name": name, "description": description,
            "descriptor": {"type": "static", "sizeX": 12, "sizeY": 12, "resources": [],
                           "templateHtml": read(folder, "template.html"), "templateCss": read(folder, "style.css"),
                           "controllerScript": read(folder, "controller.js"),
                           "settingsSchema": "{}", "dataKeySettingsSchema": "{}",
                           "defaultConfig": json.dumps(widget_config(settings))}}
    r = c.get("/api/widgetTypes", params={"pageSize": 100, "page": 0, "textSearch": "dobot", "tenantOnly": "true"})
    found = [w for w in (r.json().get("data", []) if r.status_code == 200 else [])
             if re.fullmatch(re.escape(fqn) + r"\d*", str(w.get("fqn", "")))]
    old = next((w for w in found if w.get("fqn") == fqn), found[0] if found else None)
    if old:
        d = check(c.get(f"/api/widgetType/{old['id']['id']}"), "Reading of the widget")
        body["id"], body["version"], body["fqn"] = d["id"], d.get("version"), d["fqn"]
    w = check(c.post("/api/widgetType", json=body), "Saving of the widget")
    print(f"Widget {'updated' if old else 'created'}: {w['name']} (tenant.{w['fqn']})")
    for x in found:
        if x["id"]["id"] != w["id"]["id"]:
            r = c.delete(f"/api/widgetType/{x['id']['id']}")
            print(f"  copy deleted: fqn={x['fqn']}" if r.status_code < 300
                  else f"  copy NOT deleted: fqn={x['fqn']} ({r.status_code} {r.text[:200]})")
    return w["fqn"]


def install_dashboard(c, parts):
    """parts: [(fqn, settings, col, sizeX)] side by side, as tall as the page."""
    widgets, layout = {}, {}
    for fqn, settings, col, size_x in parts:
        wid = str(uuid.uuid4())
        widgets[wid] = {"typeFullFqn": f"tenant.{fqn}", "type": "static", "sizeX": size_x, "sizeY": 14,
                        "row": 0, "col": col, "id": wid, "config": widget_config(settings)}
        layout[wid] = {"sizeX": size_x, "sizeY": 14, "row": 0, "col": col}
    conf = {"description": "DT of the Dobot Magician: arm state and chat with the LLM that reads the DT (category 2)",
            "widgets": widgets,
            "states": {"default": {"name": TITLE, "root": True,
                                   "layouts": {"main": {"widgets": layout,
                                                        "gridSettings": {"backgroundColor": "#eeeeee", "columns": 24,
                                                                         "margin": 10, "outerMargin": True,
                                                                         "backgroundSizeMode": "100%",
                                                                         "autoFillHeight": True,
                                                                         "mobileAutoFillHeight": True}}}}},
            "entityAliases": {}, "filters": {},
            "settings": {"stateControllerId": "entity", "showTitle": False, "showDashboardsSelect": True,
                         "showEntitiesSelect": True, "showDashboardTimewindow": False,
                         "showDashboardExport": True, "toolbarAlwaysOpen": True}}
    page = check(c.get("/api/tenant/dashboards", params={"pageSize": 100, "page": 0, "textSearch": "Dobot Magician - assist"}),
                 "Search for the dashboard")
    old = next((d for d in page["data"] if d["title"] == TITLE), None) or \
        next((d for d in page["data"] if d["title"] in OLD_TITLES), None)
    if old:
        d = check(c.get(f"/api/dashboard/{old['id']['id']}"), "Reading the dashboard")
        d["configuration"], d["title"] = conf, TITLE
    else:
        d = {"title": TITLE, "configuration": conf}
    d = check(c.post("/api/dashboard", json=d), "Saving the dashboard")
    print(f"Dashboard {'updated' if old else 'created'}: {TITLE}\n  {c.base_url}/dashboards/{d['id']['id']}")
    return d["id"]


def set_home(c, dashboard_id, hide_toolbar=True):
    """Home page of the tenant (POST /api/tenant/dashboard/home/info); dashboard_id None = the usual Home."""
    body = {"dashboardId": dashboard_id, "hideDashboardToolbar": bool(dashboard_id) and hide_toolbar}
    check(c.post("/api/tenant/dashboard/home/info", json=body), "Setting the Home")
    info = check(c.get("/api/tenant/dashboard/home/info"), "Reading the Home")
    print(f"Home of the tenant: {TITLE if info and info.get('dashboardId') else 'the one of ThingsBoard'}")


def main():
    """Install the two widgets ('Arm state' and the chat) and the dashboard that holds them side by side;
    with --home the dashboard becomes the Home page of the tenant, and --remove-home puts back the normal
    Home.
    """
    p = argparse.ArgumentParser()
    p.add_argument("--server", default="http://localhost:8765", help="address of chat_server.py")
    p.add_argument("--device", default=default_device(), help="device shown by \"Arm state\"")
    p.add_argument("--home", action="store_true", help="makes the dashboard the Home of the tenant")
    p.add_argument("--with-bar", action="store_true", help="with --home: keeps the toolbar of the dashboard")
    p.add_argument("--remove-home", action="store_true", help="puts back the normal Home and installs nothing")
    a = p.parse_args()
    c = client()
    if a.remove_home:
        set_home(c, None)
        return
    state = install_widget(c, "dobot_state", {"device": a.device, "windowSeconds": 120, "serverUrl": a.server})
    chat = install_widget(c, "dobot_chat", {"serverUrl": a.server})
    dash = install_dashboard(c, [(state, {"device": a.device, "windowSeconds": 120, "serverUrl": a.server}, 0, 11),
                          (chat, {"serverUrl": a.server}, 11, 13)])
    print(f"\"Arm state\" shows the device '{a.device}'.")
    if a.home:
        set_home(c, dash, hide_toolbar=not a.with_bar)


if __name__ == "__main__":
    main()
