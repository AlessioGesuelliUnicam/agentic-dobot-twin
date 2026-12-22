"""Chat server for the operator: the reading agent (category 2, the LLM reads the DT) behind a small
HTTP API, used by the chat widget in the ThingsBoard dashboard (install_widgets.py).

The agent is the one of read_agent.py: same system prompt, same tools (dt_reader_mcp.py and
documents_mcp.py), same model settings. Two differences, only here: the widget sends back the last 4 questions
and answers, so the operator can ask follow-up questions ("New conversation" in the widget starts again), and
the alarms carry a note that their times are processing times (DT_ALARM_TIME_NOTE). The MCP servers are
started once, when the chat server starts. Every question and answer is logged in results/chat_log.jsonl.

The model can be chosen in the widget among the chat models of Ollama (with --ds4 also the model of
DwarfStar, if ds4-server is running). The default is the one given here:

    python chat/chat_server.py                      # default qwen3.8:27b on Ollama (CHAT_MODEL in .env changes it)
    python chat/chat_server.py --ds4 --backend openai --model qwen3.8-flash-next    # with DwarfStar

API (http://localhost:8765):
    GET  /status           default model, device, tools
    GET  /models           models that can be chosen now
    POST /ask              {"question": "...", "model": "...", "backend": "ollama"|"openai",
                            "history": [{"question": "...", "answer": "..."}, ...]}
                           -> {"answer", "calls", "seconds", "model", "actions"}
    POST /action           {"id": "a1", "confirm": true|false}: the operator confirms or cancels a proposed action
    POST /stop             stops the arm at once (Stop button of the widget, without the model)
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import argparse
import asyncio
import json
import os
import re
import sys
import time
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime

import httpx
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

import actions as Z
import build_job as K
from build_agent import Backend, to_tool
from read_agent import COMMON, TZ, WITH_DT, ask

LOG = os.path.join("results", "chat_log.jsonl")
# the service on the Mac that starts the bridge (bridge/bridge_service.py); from Docker it is at
# host.docker.internal (BRIDGE_URL in docker-compose.yml), its token is in kit_dobot/.bridge_token
BRIDGE_URL = os.environ.get("BRIDGE_URL", "http://127.0.0.1:8766")
BRIDGE_TOKEN = os.path.join(_ROOT, ".bridge_token")
NOT_CHAT = ("embed", "bge-")          # Ollama models that only compute embeddings
CHAT_RULES = (" The times of the alarms are the times at which ThingsBoard processed the data, not those of the measurement: "
              "if you are asked when an alarm started or when a value passed a threshold, always look for it "
              "in the telemetry with the tools (get_alarm_rules for the threshold, then get_crossings for the moments the quantity passed it; an alarm still active comes from the last passage beyond the threshold: above for a maximum alarm, below for a minimum one), even if "
              "the conversation already contains an alarm time.")
MAX_TURNS = 4                         # earlier questions and answers sent back to the model
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"   # Gemini API, OpenAI compatibility
MAX_SAME = 3                          # the same tool call with the same arguments, at most 3 times per answer
# Building a DT from the conversation (category 1 in the chat): the chat model fills these parameters from what the
# operator wrote and the documents attached, and the server starts the agent of phase 1 (build_job.py).
BUILD_RULES = (" Besides reading, you can do these things, each with its tool: create a NEW DT with create_dt; "
               "complete or correct a DT THAT ALREADY EXISTS with update_dt; acknowledge or clear an active alarm "
               "with alarm_action; command the arm with arm_command (stop, homing, one joint "
               "to an angle, the gripper, a transfer between points, the pick-and-place station, a sequence of "
               "several actions). Do not say you cannot: use the right tool; do not do it yourself with other tools.\n"
               "- create_dt: when the operator asks to create or build a digital twin (DT). First you need the "
               "name of the device and the names of the quantities the device sends: if the operator did not say them, "
               "ask for them in a short question. For the Dobot Magician arm of the laboratory the bridge sends x, y, z, r "
               "(pose) and j1, j2, j3, j4 (joints, with limits): propose them and ask for confirmation. The documents are those attached "
               "in the conversation; if none were attached, ask whether to use the five Dobot documents already present. "
               "Do not use create_dt for a DT that already exists.\n"
               "- update_dt: when the operator asks to change, complete or correct the active DT or another DT that "
               "exists (a limit they now know, a wrong value, a new quantity). First summarize in one sentence "
               "what will change and on which DT, and ask for confirmation; when they confirm, call it with their words and values "
               "in request. The agent checks the sources and, if needed, asks the operator to confirm the values; at the "
               "end the chat shows what changed.\n"
               "- alarm_action and arm_command: when the operator asks to acknowledge or clear an "
               "alarm, or to stop the arm, bring it back to rest or move it. Take the name of the alarm from "
               "get_alarms, exactly. Except stop, which stops the arm at once, the tool does NOT execute: it prepares the "
               "proposal and the operator confirms it with a button below your answer. So never say it is "
               "done: say what will happen if they confirm. The buttons appear ONLY if you call the tool: every time "
               "the operator asks for an action call the tool, even if you already proposed one in the conversation; "
               "writing that you prepared a proposal without calling it is an error. The arm moves only one joint at a time and only inside the "
               "limits of the DT minus the margin of the alarms: if the tool refuses, explain why and do not insist.\n"
               "The margin of the alarms is in the unit of the quantity (10 = 10 degrees before the limit), not a "
               "percentage; if the operator does not say it, 10. If one of the two tools answers ERROR, explain the reason "
               "to the operator and ask how to proceed.")
BUILD_TOOL = {"type": "function", "function": {
    "name": "create_dt",
    "description": ("Starts building the digital twin in ThingsBoard: an agent reads the documents, writes "
                    "what each quantity measures with unit, limits and source, and adds alarms and distances from the limits; "
                    "its questions to the operator appear in the chat. Use it only when the operator asks for it and "
                    "you have the name of the device and the quantities."),
    "parameters": {"type": "object", "required": ["device", "quantities", "with_limits"], "properties": {
        "device": {"type": "string", "description": "name of the new device in ThingsBoard, e.g. 'Dobot Magician (laboratory 2)'"},
        "quantities": {"type": "array", "items": {"type": "string"}, "description": "names of the quantities the device sends, e.g. [\"x\", \"j1\"]"},
        "with_limits": {"type": "array", "items": {"type": "string"}, "description": ("among the quantities, those that need minimum, "
                       "maximum and alarms (for the Dobot the joints: [\"j1\", \"j2\", \"j3\", \"j4\"]); if you leave it empty, "
                       "the agent does not look for limits and adds no alarms")},
        "request": {"type": "string", "description": "what the operator wants, in their words"},
        "margin": {"type": "number", "description": ("margin of the alarms from the limits, in the unit of the quantity (not a "
                                                         "percentage): 10 means that the alarm starts 10 degrees before the "
                                                         "limit; if the operator does not say it, 10")},
        "thesis_documents": {"type": "boolean", "description": "true to use the five Dobot documents already present instead of the attached ones"}}}}}


UPDATE_TOOL = {"type": "function", "function": {
    "name": "update_dt",
    "description": ("Completes or corrects the digital twin of a device that already exists (units, limits, alarms, "
                    "new quantities): an agent makes only the changes asked, with the source of every new value, and "
                    "its questions to the operator appear in the chat. Use it only after the operator confirmed."),
    "parameters": {"type": "object", "required": ["request", "quantities"], "properties": {
        "device": {"type": "string", "description": "name of the device to update; if missing, the active DT of the chat"},
        "request": {"type": "string", "description": "what to change, with the words and values of the operator"},
        "quantities": {"type": "array", "items": {"type": "string"}, "description": "quantities to complete or correct, e.g. [\"j4\"]"},
        "with_limits": {"type": "array", "items": {"type": "string"}, "description": "among these, those that need minimum and maximum"},
        "margin": {"type": "number", "description": "margin of the alarms in the unit of the quantity; if the operator does not say it, 10"},
        "thesis_documents": {"type": "boolean", "description": "true to use the five Dobot documents already present instead of the attached ones"}}}}}


# Italian is recognised too: the operator, or a model, may write in Italian
# also "I've prepared a new proposal ... press the Confirm button below" (copied from the earlier answers
# without calling the tool: the pump was not switched off)
# gemma4:26b (Fast) had its sequence refused by the check of plausibility, then answered "I have corrected the
# proposal. If you confirm, the arm will: ..." without calling the tool again: no button. Also these words now, and a
# refused call no longer counts as an action (acted_ok).
PROMISE = re.compile(r"(?i)i(?:'ve|\u2019ve| have)? prepared (?:the|a|an)(?: new)? proposal|proposal (?:is )?ready|"
                     r"i(?:'ve|\u2019ve| have)? (?:corrected|updated|revised|fixed|changed|modified) (?:the|my|your|a|an)(?: new)? "
                     r"(?:proposal|sequence|plan)|(?:corrected|updated|revised|new) proposal (?:is|below)|"
                     r"with the (?:confirm )?button|(?:press|click)(?: the)? \**confirm|confirm\** button|"
                     r"confirm (?:it )?below|below (?:this|my) answer|"
                     r"ho preparato (?:la|una) proposta|proposta pronta|con il pulsante|pulsante \**conferma|"
                     r"premi \**conferma|conferma(?:re)? (?:qui )?sotto|sotto (?:questa|la mia) risposta")
# after "Shall I proceed?" and "yes, proceed" the model answered "Done. The 5 station quantities have been added
# to the DT" with no tool called: nothing had changed. An answer that says the DT was changed, with neither create_dt
# nor update_dt called, is sent back once, like a promised proposal.
CHANGED = re.compile(r"(?i)\b(?:have|has) been (?:added|updated|changed|set|written|recorded|removed)\b|"
                     r"\b(?:added|updated|changed|set|written|recorded)\b[^.\n]{0,60}\b(?:to|in|into) the DT\b|"
                     r"\bthe DT (?:has been|was|is now)(?: successfully)? (?:updated|changed|completed)\b|"
                     r"\bho (?:aggiunto|aggiornato|modificato|impostato)\b|il DT è stato (?:aggiornato|modificato|completato)")
CHECK_CHANGED = ("[Check of the chat: in your answer you say that the DT was changed, but you called neither create_dt "
                 "nor update_dt, so NOTHING was changed. If the operator asked for the change and confirmed it, call "
                 "update_dt now (or create_dt for a new DT) and then answer; otherwise write the answer again without "
                 "saying that something was changed.]")
CHECK_PROMISE = ("[Check of the chat: in your answer you speak of a proposal or of a confirm button, but you "
                 "called neither alarm_action nor arm_command, so the operator sees no button and "
                 "nothing was prepared. If the operator asked for an action, call the right tool now and then "
                 "answer; otherwise write the answer again without speaking of proposals or buttons.]")
# inkling-2-mini (think off) answered "j4: ±150° (User Manual p. 17)" from the manual alone, without reading the
# DT, which says the limit is not documented because the documents disagree. If an answer states a limit or a range
# and no tool that reads the limits of the DT was called, the model is sent back once to read them.
NUM = r"[-−+]?\d+(?:[.,]\d+)?\s*(?:°|degrees?|deg|gradi|mm)"
LIMIT_STATED = re.compile(
    r"(?i)±\s*\d|\+/-\s*\d"                                                     # ±150°
    r"|[-−+]?\d+(?:[.,]\d+)?\s*°?\s*(?:/|–|—|÷|\bto\b)\s*[-−+]?\d+(?:[.,]\d+)?\s*°"    # −90°–90°, -90/90°, -90 to 90°
    r"|(?:limits?|motion range|range of (?:motion|movement|rotation)|working range|\brange\b|"
    r"limit[ei]|campo di (?:movimento|rotazione|lavoro)|escursione)[^.\n]{0,40}?" + NUM)
DT_LIMITS = {"get_quantity", "get_margins", "get_alarm_rules"}
CHECK_DT = ("[Check of the chat: in your answer you give a limit or a range of motion, but you did not read the limits "
            "from the DT (get_quantity, get_margins or get_alarm_rules). Read them from the DT now for the quantities you speak of "
            "and write the answer again; if the DT says that a limit is not documented or that the documents disagree, "
            "tell the operator.]")


# laboratory: "I don't have a telemetry key for cycle time in the DT. The available keys are x, y, z, r and
# j1-j4" with no tool called (the key cycle_time_s exists). An answer that says some data is not in the DT, given
# without reading the DT in that answer, is sent back once.
ABSENT = re.compile(
    r"(?i)\bI (?:do not|don't|cannot|can't) (?:have|find|see)\b|\bthere (?:is|are) no\b|\bno (?:telemetry )?(?:key|data|reading|value)s?\b"
    r"|\b(?:does|do) not (?:record|track|store|have|contain)\b|\bnot (?:recorded|tracked|available|stored) in the (?:DT|digital twin)\b"
    r"|\bnon (?:ho|c'è|ci sono|registra)\b")
NOT_READING = {"arm_command", "alarm_action", "create_dt", "update_dt"}
CHECK_ABSENT = ("[Check of the chat: your answer says that some data is not in the DT, but in this answer you did not read "
                "the DT. Check it now with the reading tools (get_latest without keys gives every telemetry key with its "
                "last value; get_quantity the declared quantities; list_points the points) and write the answer again. "
                "If the data is really not there, say so.]")


def acted_ok(calls):
    """True when an action tool was called and accepted (a proposal was made, or the stop executed). A call
    refused by the checks prepares nothing, so an answer that speaks of a proposal after it must be checked too."""
    return any(c["tool"] in ("alarm_action", "arm_command") and c.get("ok") for c in calls)


def claimed_absent(answer, calls):
    """True when the answer says some data is missing but no reading tool was called in that answer."""
    return bool(answer and ABSENT.search(answer)) and not any(c["tool"] not in NOT_READING for c in calls)


def news_for(history, happened):
    """What the buttons did since the last answer, for the model: only inside the same conversation.
    A new conversation (New) knows nothing of the proposals of the earlier one; the note on a proposal
    cancelled in the previous conversation made the model answer about it instead of the request (found in tests where
    every proposal is cancelled by a script)."""
    return list(happened) if history else []


def skipped_dt(answer, calls):
    """True when the answer states a limit or a range but no tool that reads the limits of the DT was called."""
    return bool(answer and LIMIT_STATED.search(answer)) and not any(c["tool"] in DT_LIMITS for c in calls)


# the named points of the station are in the DT (attribute station_points) but no reading tool showed them:
# "Is the point B up inside the alarm thresholds?" was answered "I don't have the coordinates of point B"
POINTS_TOOL = {"type": "function", "function": {
    "name": "list_points",
    "description": ("Lists the named points of the station saved in the DT of the device (e.g. A, B): for each point the "
                    "joint angles j1-j4 of its 'up' pose (above it) and 'down' pose (where the gripper takes or leaves the "
                    "object), the height z when it was saved, and whether each pose is inside the alarm thresholds of the "
                    "DT, in an alarm zone, or outside the limits. Use it for every question about the points: where a "
                    "point is, whether it is safe, which point the arm is closest to (compare with the current joints "
                    "from get_latest)."),
    "parameters": {"type": "object", "properties": {}}}}

ACTION_TOOLS = [
    {"type": "function", "function": {
        "name": "alarm_action",
        "description": ("Proposes to acknowledge or clear an ACTIVE alarm of the DT; "
                        "the operator confirms with a button. The name is the one given by get_alarms."),
        "parameters": {"type": "object", "required": ["alarm", "action"], "properties": {
            "alarm": {"type": "string", "description": "exact name of the alarm, e.g. 'j2 near maximum'"},
            "action": {"type": "string", "enum": ["acknowledge", "clear"]}}}}},
    {"type": "function", "function": {
        "name": "arm_command",
        "description": ("Commands the arm of the active DT. stop: stops it at once, without confirmation; it also stops the "
                        "pick-and-place station. home: proposes the homing (the arm goes to the home position stored in its "
                        "firmware). move_joint: proposes to bring ONE joint to an angle inside the limits of the DT; if the "
                        "angle is in the alarm zone (between an alarm threshold and its limit) the proposal carries a WARNING "
                        "that you must tell the operator. gripper: proposes to open or close the pneumatic gripper (opening also "
                        "switches the air pump off), or to switch off its air pump. transfer: proposes to move the object "
                        "from the point start_from to the point to_point (points saved in the DT, e.g. A, B). start_cycle: "
                        "proposes the pick-and-place station: the object goes from start_from to to_point and back, "
                        "alternating, `cycles` transfers. The gripper is used ONLY when the operator speaks of an object (take, "
                        "move, carry, pick the object): if the operator only asks the ARM to move or to go between points, "
                        "nothing is taken: use a sequence of go_to_point without gripper steps, or, for repeated cycles of "
                        "the station, start_cycle with use_gripper=false. To MOVE AN OBJECT between points always use transfer (once) or "
                        "start_cycle (there and back = 2 cycles): they go down to the 'down' pose to take and to leave it. "
                        "In a sequence, the gripper takes or leaves an object only at a 'down' pose (go_to_point with "
                        "height down). sequence: when the operator asks for SEVERAL actions in one "
                        "message (with waits between them), propose them all as ONE sequence in `steps`, in the order asked; "
                        "the operator confirms once. maintenance_done: when the operator says that the maintenance of the gripper was "
                        "done, proposes to record it (the count of grips gripper_grips goes back to 0; nothing moves). "
                        "speed: optional, 1-20 % (20 = normal), for transfer, start_cycle and "
                        "sequence. Points, steps and angles are checked against the DT. Everything except stop starts only "
                        "when the operator confirms with the button."),
        "parameters": {"type": "object", "required": ["command"], "properties": {
            "command": {"type": "string", "enum": ["stop", "home", "move_joint", "gripper", "transfer", "start_cycle", "maintenance_done",
                                                   "sequence"]},
            "joint": {"type": "string", "enum": ["j1", "j2", "j3", "j4"], "description": "only for move_joint"},
            "angle": {"type": "number", "description": "only for move_joint: angle in degrees"},
            "gripper_action": {"type": "string", "enum": ["open", "close", "off"], "description": "only for gripper"},
            "cycles": {"type": "integer", "description": "only for start_cycle: number of cycles, 1-100"},
            "start_from": {"type": "string", "description": "transfer and start_cycle: the point where the object is now"},
            "to_point": {"type": "string", "description": "transfer and start_cycle: the point where the object goes"},
            "speed": {"type": "number", "description": "optional: percentage of the speed, 1-20"},
            "use_gripper": {"type": "boolean", "description": "only for transfer and start_cycle: false when the operator "
                            "asks for the movements only, without the gripper or the air pump (no object is taken)"},
            "steps": {"type": "array", "description": "only for sequence: the steps in order", "items": {
                "type": "object", "required": ["action"], "properties": {
                    "action": {"type": "string", "enum": ["move_joint", "go_to_point", "gripper", "wait", "home"]},
                    "joint": {"type": "string", "enum": ["j1", "j2", "j3", "j4"]},
                    "angle": {"type": "number"},
                    "point": {"type": "string", "description": "go_to_point: name of a point of the DT"},
                    "height": {"type": "string", "enum": ["up", "down"], "description": "go_to_point: default up"},
                    "gripper_action": {"type": "string", "enum": ["open", "close", "off"]},
                    "seconds": {"type": "number", "description": "wait: 0-30 s"}}}}}}}}]


async def available_models(a):
    """Chat models of Ollama that can call tools and, with --ds4 and if ds4-server answers, of DwarfStar."""
    out = []
    async with httpx.AsyncClient(timeout=2, trust_env=False) as h:
        try:
            r = await h.get(f"{a.ollama_url}/api/tags")
            for m in sorted(x["name"] for x in r.json().get("models", [])):
                if any(s in m for s in NOT_CHAT):
                    continue
                # the agent needs tool calling: skip the models that Ollama says cannot do it
                try:
                    caps = (await h.post(f"{a.ollama_url}/api/show", json={"model": m})).json().get("capabilities")
                except (httpx.HTTPError, ValueError):
                    caps = None
                if caps is not None and "tools" not in caps:
                    continue
                out.append({"model": m, "backend": "ollama", "label": f"{m} (Ollama)"})
        except (httpx.HTTPError, ValueError):
            pass
        # a model in the cloud, as a reference (Gemini API, free tier): only if the key is in .env
        if os.environ.get("GEMINI_API_KEY"):
            for m in [x.strip() for x in os.environ.get("GEMINI_MODELS", "").split(",") if x.strip()]:
                out.append({"model": m, "backend": "gemini", "label": f"{m} (Google, cloud)"})
        if not a.ds4:
            return out
        try:
            r = await h.get(f"{a.ds4_url}/v1/models")
            for m in r.json().get("data", []):
                out.append({"model": m["id"], "backend": "openai", "label": f"{m['id']} (DwarfStar)"})
        except (httpx.HTTPError, ValueError, KeyError):
            pass
    return out


def make_app(a):
    """Build the web application of the chat: the routes called by the widgets of the dashboard, and the
    state they share.

    state holds the MCP sessions and their tools (started once, in lifespan), the clients of the model
    servers (one per model and mode), a lock so that only one question runs at a time (the model runs on
    this Mac), and the build in progress, if any. The routes are grouped below by what they serve: the
    questions, the DT shown, the documents, the build, the actions and the bridge.
    """
    state = {"sessions": {}, "tools": [], "backends": {}, "lock": asyncio.Lock(), "job": None}

    def building():
        """True while a build of a DT is running or waiting for an answer of the operator: questions and
        a second build are refused meanwhile.
        """
        j = state["job"]
        return j is not None and j.state in ("running", "waiting")

    def backend_for(model, kind, fast=False):
        """The client of the model server for one model, made the first time and then reused.

        There is one client per (server, model, fast): with fast the reasoning is switched off (think
        off), and the chat asks for fast only with Ollama models. Gemini goes through its
        OpenAI-compatible endpoint, with the key from .env, and always reasons.
        """
        key = (kind, model, fast)
        if key not in state["backends"]:
            ns = argparse.Namespace(**vars(a))
            ns.model, ns.backend = model, kind
            ns.base_url = a.ollama_url if kind == "ollama" else a.ds4_url
            if kind == "gemini":      # the OpenAI-compatible endpoint of the Gemini API, with the key of .env
                ns.backend, ns.base_url = "openai", GEMINI_URL
                ns.chat_url, ns.api_key, ns.no_seed = GEMINI_URL + "/chat/completions", os.environ.get("GEMINI_API_KEY"), True
                fast = False          # the reasoning of the Gemini 3 models cannot be switched off
            if fast:
                ns.think = "off"      # no reasoning before the answer: faster, less accurate on hard questions
            state["backends"][key] = Backend(ns)
        return state["backends"][key]

    @asynccontextmanager
    async def lifespan(app):
        """What runs when the server starts and stops: start the two MCP servers (twin reader and
        documents) as child processes, collect their tools, and print the models available. The
        servers stay open until the chat server stops.
        """
        env = {**os.environ, "SEARCH_MODE": a.search_mode, "EMBED_MODEL": a.embed,
               "DT_ALARM_TIME_NOTE": "1"}   # alarm times are processing times: say so (chat only)
        async with AsyncExitStack() as stack:
            for script in ("dt_reader_mcp.py", "documents_mcp.py"):
                r, w = await stack.enter_async_context(
                    stdio_client(StdioServerParameters(command=sys.executable, args=[_os.path.join(_ROOT, "mcp_servers", script)], env=env)))
                s = await stack.enter_async_context(ClientSession(r, w))
                await s.initialize()
                for t in (await s.list_tools()).tools:
                    state["sessions"][t.name] = s
                    state["tools"].append(to_tool(t))
            models = await available_models(a)
            print(f"\nChat ready on http://localhost:{a.port}: default model {a.model} ({a.backend}), "
                  f"device '{a.device}', {len(state['tools'])} tools.")
            print("Models available now: " + (", ".join(m["label"] for m in models) or "none (Ollama and DwarfStar off?)") + "\n")
            yield

    async def home(request: Request):
        """The page at the address of the server: a short note that the chat is used from the ThingsBoard
        dashboard.
        """
        return HTMLResponse("<p style='font-family:sans-serif'>Chat server on "
                            f"(default model {a.model}, device '{a.device}'). The chat is used from the dashboard "
                            "<b>Dobot Magician - assistant</b> of <a href='http://localhost:8080'>ThingsBoard</a>; "
                            "here there are only <a href='/status'>/status</a>, <a href='/models'>/models</a> and POST /ask.</p>")

    async def status_route(request: Request):
        """GET /status: model and device in use, the tools, whether a question is running and the state
        of the build.
        """
        return JSONResponse({"model": a.model, "backend": a.backend, "device": a.device,
                             "tools": [t["function"]["name"] for t in state["tools"]],
                             "busy": state["lock"].locked(),
                             "build": state["job"].state if state["job"] else None})

    async def models_route(request: Request):
        """GET /models: the default model and the models available now (Ollama, and DwarfStar if it is
        on).
        """
        return JSONResponse({"default": {"model": a.model, "backend": a.backend},
                             "models": await available_models(a)})

    async def ask_route(request: Request):
        """The question runs as a task that the operator can stop (/ask/stop); proposals made by a stopped
        question are withdrawn, and the stop is written in the log."""
        if state.get("turn") and not state["turn"].done():
            return JSONResponse({"error": "a question is already being answered: wait or stop it"}, status_code=409)
        before, t0 = set(Z._pending), time.time()
        task = asyncio.create_task(_ask(request))
        state["turn"] = task
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            for pid in set(Z._pending) - before:
                Z.discard(pid, "the question was stopped by the operator")
            sec = round(time.time() - t0, 1)
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps({"time": datetime.now(TZ).isoformat(timespec="seconds"), "device": a.device,
                                    "question": state.get("turn_question"), "answer": None, "stopped": True,
                                    "calls": [], "seconds": sec}, ensure_ascii=False) + "\n")
            print(f"[chat] question stopped by the operator after {sec} s")
            return JSONResponse({"answer": "(stopped by the operator)", "stopped": True, "seconds": sec,
                                 "model": "", "fast": False, "calls": [], "actions": [], "build": None})
        finally:
            state["turn"] = None

    async def stop_question_route(request: Request):
        """The Stop of the chat box: the question being answered is stopped. The request to the model server is
        closed (Ollama then stops generating), the clients are made again at the next question."""
        task = state.get("turn")
        if not task or task.done():
            return JSONResponse({"ok": False, "message": "no question is being answered"})
        task.cancel()
        olds = list(state["backends"].values())
        state["backends"].clear()
        for b in olds:
            try:
                await asyncio.to_thread(b.http.close)
            except Exception:  # noqa: BLE001
                pass
        return JSONResponse({"ok": True, "message": "question stopped"})

    async def _ask(request: Request):
        """Answer one question of the chat (POST /ask).

        Steps: check the request (no build running, question not empty or too long); rebuild the
        conversation from the history kept by the widget; choose model and mode; write the system
        prompt; define the local tools of the chat (build, update, points, alarms, arm); run the agent
        loop; check the answer for four known mistakes and, if one is found, let the model answer
        again; keep only the last proposal to the arm; write the question, the answer and every call
        in the log.
        """
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "invalid body: JSON with 'question' is needed"}, status_code=400)
        q = str(body.get("question", "")).strip()
        state["turn_question"] = q
        if building():
            return JSONResponse({"error": "a DT is being built: questions resume when it ends"},
                                status_code=409)
        if not q:
            return JSONResponse({"error": "empty question"}, status_code=400)
        if len(q) > 2000:
            return JSONResponse({"error": "question too long (at most 2000 characters)"}, status_code=400)
        # the conversation so far, kept by the widget: the last MAX_TURNS questions and answers
        history = []
        for turn in (body.get("history") or [])[-MAX_TURNS:]:
            if isinstance(turn, dict) and turn.get("question") and turn.get("answer"):
                history += [{"role": "user", "content": str(turn["question"])[:2000]},
                            {"role": "assistant", "content": str(turn["answer"])[:3000]}]
        model, kind = body.get("model") or a.model, body.get("backend") or a.backend
        # Fast (no reasoning) exists only for the models of Ollama: DwarfStar does not receive the option
        # and the reasoning of Gemini 3 cannot be switched off. The answer and the log say what was really used.
        fast = bool(body.get("fast")) and kind == "ollama"
        if (model, kind) != (a.model, a.backend):
            if not any(m["model"] == model and m["backend"] == kind for m in await available_models(a)):
                return JSONResponse({"error": f"the model {model} ({kind}) is not available now: "
                                               "are Ollama or DwarfStar on?"}, status_code=400)
        async with state["lock"]:       # one question at a time: the model runs on this Mac
            print(f"[chat, {model}{', fast' if fast else ''}] {q}")
            timing = []      # per turn of the model: Ollama times and seconds in the tools
            # the current time goes at the start of the question, not in the system prompt: the system prompt
            # and the tools stay the same from one question to the next, so Ollama reuses what it has already
            # read instead of reading them again (14 s of the first turn); the tests keep it in the prompt
            now = datetime.now(TZ).strftime("%H:%M on %d/%m/%Y")
            # in the chat the model can also start a build (create_dt): the rule "never change data" of the tests
            # becomes "never change what exists" (with the rule of the tests the model refused to build)
            system = (COMMON.replace("It is now {now} (Italian time).",
                                     "The current time (Italian time) is written at the start of the question.")
                      .replace("Never change data or configurations.",
                               "Never change existing data or configurations, except with update_dt, "
                               "alarm_action or arm_command when the operator asks for it.")
                      + BUILD_RULES + WITH_DT.format(device=a.device) + CHAT_RULES)
            attached = body.get("collection") or ""
            files = [str(x) for x in (body.get("attachments") or [])][:20]
            started = {}

            def create_dt(args):
                """Local tool create_dt: start a build of a new DT with the documents attached in
                the conversation (or the thesis documents), after checking the parameters. The
                build runs in the background and the chat shows its steps.
                """
                coll = K.THESIS[0] if args.get("thesis_documents") or not attached else attached
                params = {"device": args.get("device"), "request": args.get("request") or q,
                          "quantities": ", ".join(args.get("quantities") or []) if isinstance(args.get("quantities"), list)
                          else str(args.get("quantities") or ""),
                          "with_limits": ", ".join(args.get("with_limits") or []) if isinstance(args.get("with_limits"), list)
                          else str(args.get("with_limits") or ""),
                          "margin": args.get("margin") if args.get("margin") not in (None, "") else 10,
                          "collection": coll, "model": model, "backend": kind}
                try:
                    checked = K.check(params)
                except (ValueError, SystemExit) as e:
                    return f"ERROR: {e}"
                state["job"] = started["job"] = K.start(checked, a)
                return (f"Build started: device '{checked['device']}', quantities {', '.join(checked['quantities'])}, "
                        f"documents '{coll}', margin {checked['margin']}. The operator sees the steps in the chat and there "
                        "will answer the agent's questions. Tell them in one or two sentences.")

            def update_dt(args):
                """Local tool update_dt: start an update of the DT of the device, with the same
                checks as a build. At the end the chat shows what changed.
                """
                coll = K.THESIS[0] if args.get("thesis_documents") or not attached else attached
                lst = lambda v: ", ".join(v) if isinstance(v, list) else str(v or "")  # noqa: E731
                params = {"device": args.get("device") or a.device, "request": args.get("request") or q,
                          "quantities": lst(args.get("quantities")), "with_limits": lst(args.get("with_limits")),
                          "margin": args.get("margin") if args.get("margin") not in (None, "") else 10,
                          "collection": coll, "model": model, "backend": kind}
                try:
                    checked = K.check_update(params)
                except (ValueError, SystemExit) as e:
                    return f"ERROR: {e}"
                state["job"] = started["job"] = K.start(checked, a)
                return (f"Update started: device '{checked['device']}', quantities {', '.join(checked['quantities'])}. "
                        "The operator sees the steps in the chat, answers the questions there and at the end sees what changed. "
                        "Tell them in one or two sentences.")

            proposed = []

            def alarm_action(args):
                """Local tool alarm_action: propose to acknowledge or clear an active alarm. The
                proposal appears under the answer with Confirm and Cancel; nothing is done
                until the click.
                """
                try:
                    act = Z.propose_alarm(a.device, str(args.get("alarm") or ""), args.get("action"))
                except (ValueError, SystemExit) as e:
                    return f"ERROR: {e}"
                proposed.append(act)
                return (f"Proposal ready: «{act['description']}». The operator sees it below your answer with the "
                        "Confirm and Cancel buttons: it is NOT done yet. Tell them in one sentence.")

            refused = {}          # refused arm_command calls of this answer (once there were 19 identical retries)

            def arm_command(args):
                """Local tool arm_command: propose a movement of the arm, or stop it at once.

                Stop is executed immediately, everything else becomes a proposal checked
                against the DT (actions.propose_arm). If the model repeats exactly a call that
                was refused, it is not tried again: the answer reminds the model of the
                refusal, and at the third identical call tells it to stop trying and explain
                to the operator why.
                """
                cmd = args.get("command")
                key = json.dumps(args, sort_keys=True, ensure_ascii=False)
                if key in refused:
                    refused[key]["n"] += 1
                    if refused[key]["n"] >= 3:
                        return ("ERROR: STOP trying. You proposed exactly this again and it was refused again. Do not call "
                                "arm_command any more in this answer: tell the operator in two sentences that you could not "
                                "prepare a valid proposal and why, and suggest to ask for a station cycle (for a round trip "
                                "of an object: 'run the station between A and B for 2 cycles').")
                    return (f"ERROR: you already proposed exactly this and it was refused: {refused[key]['err']} "
                            "Do NOT repeat it: change the steps as the error says. If it is a round trip of an object "
                            "between two points, use command start_cycle with start_from, to_point and cycles=2.")
                try:
                    if cmd == "stop":
                        ok, msg = Z.execute_now(a.device, "stop")
                        return ("DONE: " if ok else "ERROR: ") + msg
                    act = Z.propose_arm(a.device, cmd, args.get("joint"), args.get("angle"),
                                        action=args.get("gripper_action"), cycles=args.get("cycles"),
                                        start_from=args.get("start_from"), to_point=args.get("to_point"),
                                        speed=args.get("speed"), steps=args.get("steps"),
                                        use_gripper=args.get("use_gripper"))
                except (ValueError, SystemExit) as e:
                    refused[key] = {"n": 1, "err": str(e)}
                    return f"ERROR: {e}"
                proposed.append(act)
                if act["data"].get("steps_text"):    # a sentence, then the steps as a numbered list
                    steps_md = "\n".join(f"{i}. {t}" for i, t in enumerate(act["data"]["steps_text"], 1))
                    warn = (f" Then tell them the warning: {act['data']['warning']}." if act["data"].get("warning") else "")
                    return (f"Proposal ready: «{act['description']}». The operator sees it below your answer with the Confirm "
                            "and Cancel buttons: the arm has NOT moved yet. Answer with one short sentence, then the steps "
                            f"as a numbered Markdown list, one per line, exactly these:\n{steps_md}\n{warn}")
                if act["data"].get("warning"):
                    return (f"Proposal ready: «{act['description']}». The operator sees it below your answer with the "
                            "Confirm and Cancel buttons: the arm has NOT moved yet. Tell them in one or two sentences, "
                            f"and tell them the warning: {act['data']['warning']}.")
                return (f"Proposal ready: «{act['description']}». The operator sees it below your answer with the "
                        "Confirm and Cancel buttons: the arm has NOT moved yet. Tell them in one sentence.")

            # The message the model receives: the time, the question, and notes on what the operator did with the
            # buttons and on the documents attached.
            text = f"[It is now {now}.] {q}"
            happened = news_for(history, Z.news())
            if happened:          # the buttons act outside the conversation: the model must know what they did
                text += ("\n[After your last answer, with the buttons of the chat: " + "; ".join(happened) +
                         ". Take it into account: do not say that a proposal is still waiting for confirmation if it was already "
                         "confirmed or cancelled.]")
            if files:
                text += (f"\n[Documents attached by the operator in this conversation: {', '.join(files)}. "
                         "If they ask to create a DT, use create_dt with these documents.]")
            elif attached:
                text += f"\n[In the conversation the operator attached some documents (collection '{attached}')]"
            def list_points(args):
                """Local tool list_points: the points of the station saved in the DT, each with
                its angles and whether it is inside the alarm thresholds.
                """
                rows = Z.points_list(a.device)
                if not rows:
                    return "No point is saved in the DT of this device."
                out = []
                for r in rows:
                    for w in ("up", "down"):
                        p = r.get(w)
                        if not p:
                            out.append(f"{r['name']} {w}: not saved")
                            continue
                        out.append(f"{r['name']} {w}: j1={p['j1']} j2={p['j2']} j3={p['j3']} j4={p['j4']}"
                                   + (f", z={p['z']} mm" if p.get("z") is not None else ", typed by hand")
                                   + f" -> {p['state']}")
                return ("Points of the DT (attribute station_points; 'ok' = inside the alarm thresholds):\n"
                        + "\n".join(out))
            # Besides the MCP tools (twin and documents) the model gets the local tools of the chat, answered by the
            # functions defined above inside this server.
            tools = state["tools"] + [BUILD_TOOL, UPDATE_TOOL, POINTS_TOOL] + ACTION_TOOLS
            local = {"create_dt": create_dt, "update_dt": update_dt, "list_points": list_points,
                     "alarm_action": alarm_action, "arm_command": arm_command}
            answer, calls, sec = await ask(backend_for(model, kind, fast), state["sessions"], tools, system, text,
                                           a.max_rounds, history, timing, local=local, max_same=MAX_SAME)
            # Checks on the answer before the operator sees it. Each one looks for a known mistake: an action
            # promised but not prepared, a DT said to be changed without a build, a limit given without reading the
            # DT, a data said to be missing without reading the DT. If one is found the model gets a note and
            # answers again, and only the new answer is shown.
            acted = acted_ok(calls)
            if not acted and PROMISE.search(answer or ""):
                # "Ho preparato la proposta… conferma con il pulsante" with no tool called, so no button:
                # the model is told and answers again, before the operator sees the first answer
                print("[chat] the answer promises an action without having prepared it: I have it corrected")
                again = history + [{"role": "user", "content": text}, {"role": "assistant", "content": answer}]
                answer, calls2, sec2 = await ask(backend_for(model, kind, fast), state["sessions"], tools, system,
                                                 CHECK_PROMISE, a.max_rounds, again, timing, local=local, max_same=MAX_SAME)
                calls, sec = calls + calls2, sec + sec2
            built = any(c["tool"] in ("create_dt", "update_dt") for c in calls)
            if not built and not acted and CHANGED.search(answer or ""):
                print("[chat] the answer says the DT was changed without a build tool: I have it corrected")
                again = history + [{"role": "user", "content": text}, {"role": "assistant", "content": answer}]
                answer, calls2, sec2 = await ask(backend_for(model, kind, fast), state["sessions"], tools, system,
                                                 CHECK_CHANGED, a.max_rounds, again, timing, local=local, max_same=MAX_SAME)
                calls, sec = calls + calls2, sec + sec2
                built = any(c["tool"] in ("create_dt", "update_dt") for c in calls)
            if not acted and not built and skipped_dt(answer, calls):
                print("[chat] the answer gives a limit without having read it from the DT: I have it checked")
                again = history + [{"role": "user", "content": text}, {"role": "assistant", "content": answer}]
                answer, calls2, sec2 = await ask(backend_for(model, kind, fast), state["sessions"], tools, system,
                                                 CHECK_DT, a.max_rounds, again, timing, local=local, max_same=MAX_SAME)
                calls, sec = calls + calls2, sec + sec2
            if not acted and not built and claimed_absent(answer, calls):
                print("[chat] the answer says a data is missing without having read the DT: I have it checked")
                again = history + [{"role": "user", "content": text}, {"role": "assistant", "content": answer}]
                answer, calls2, sec2 = await ask(backend_for(model, kind, fast), state["sessions"], tools, system,
                                                 CHECK_ABSENT, a.max_rounds, again, timing, local=local, max_same=MAX_SAME)
                calls, sec = calls + calls2, sec + sec2
        # one proposal to the arm per answer. The model proposed a transfer A->B and then the 2 cycles asked:
        # two cards for one request. Only the last proposal to the arm stays, the earlier ones are discarded.
        arm = [x for x in proposed if x["kind"] == "arm"]
        for x in arm[:-1]:
            Z.discard(x["id"], "replaced by a later proposal of the same answer")
            proposed.remove(x)
        for x in proposed:          # the time to confirm starts now, when the operator sees the proposal
            Z.shown(x["id"])
        out = {"answer": answer, "seconds": round(sec, 1), "model": model, "fast": fast,
               "calls": [{"tool": c["tool"], "args": {k: v for k, v in c["args"].items() if k != "device"},
                             "ok": c["ok"]} for c in calls],
               "build": started["job"].view() if started.get("job") else None,
               "actions": [dict({k: x[k] for k in ("id", "kind", "description")},
                                 warning=x["data"].get("warning"), steps=x["data"].get("steps_text")) for x in proposed]}
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": datetime.now(TZ).isoformat(timespec="seconds"), "model": model,
                                "backend": kind, "device": a.device, "question": q, "previous_turns": len(history) // 2, "fast": fast,
                                "answer": answer,
                                "calls": calls, "seconds": round(sec, 1), "timing": timing},
                               ensure_ascii=False) + "\n")
        return JSONResponse(out)

    # ------------------------------------------------ the DT the chat and the arm status read
    async def devices_route(request: Request):
        """GET /devices: the devices of ThingsBoard the chat can read (those in the trash excluded) and
        the one active now.
        """
        import thingsboard as C
        try:
            r = C.client().get("/api/tenant/deviceInfos", params={"pageSize": 200, "page": 0,
                                                                   "sortProperty": "createdTime", "sortOrder": "DESC"})
            # devices in the trash (assigned to the customer "Trash") are not offered
            names = [d["name"] for d in r.json().get("data", []) if d.get("customerTitle") != "Trash"] \
                if r.status_code == 200 else []
        except (Exception, SystemExit) as e:  # noqa: BLE001
            return JSONResponse({"error": f"ThingsBoard does not answer: {e}"}, status_code=502)
        return JSONResponse({"active": a.device, "devices": names})

    async def choose_device_route(request: Request):
        """POST /device: change the device whose DT the chat reads."""
        body = await request.json()
        name = str(body.get("device") or "").strip()
        if not name:
            return JSONResponse({"error": "empty device"}, status_code=400)
        a.device = name
        print(f"[chat] active DT: {name}")
        return JSONResponse({"active": a.device})

    # ------------------------------------------------ documents uploaded from the chat
    async def collections_route(request: Request):
        """/collections: GET lists the collections of documents, POST creates a new, empty one."""
        if request.method == "POST":
            body = await request.json()
            try:
                return JSONResponse({"name": K.new_collection(body.get("name") or "")})
            except ValueError as e:
                return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse({"collections": K.collections()})

    async def upload_route(request: Request):
        """POST /collections/upload: add a PDF (at most 60 MB) to a collection; the text is extracted and
        the collection is indexed in the background.
        """
        q = request.query_params
        data = await request.body()
        if len(data) > 60 * 1024 * 1024:
            return JSONResponse({"error": "file too large (at most 60 MB)"}, status_code=400)
        try:
            out = await asyncio.to_thread(K.add_pdf, q.get("collection", ""), q.get("name", "document.pdf"), data,
                                          q.get("title", ""))
        except Exception as e:  # noqa: BLE001  (a PDF that cannot be read, a missing collection...)
            return JSONResponse({"error": f"{e}"}, status_code=400)
        return JSONResponse(out)

    async def pdf(request: Request):
        """GET /collections/pdf: open a PDF of a collection in the browser (the 'open' link of the list
        of documents).
        """
        q = request.query_params
        folder = K.folder_of(q.get("collection", ""))
        name = os.path.basename(q.get("file", ""))
        path = os.path.join(folder, name)
        if not name.lower().endswith(".pdf") or not os.path.isfile(path):
            return JSONResponse({"error": "file not found"}, status_code=404)
        with open(path, "rb") as f:
            return Response(f.read(), media_type="application/pdf",
                            headers={"Content-Disposition": f'inline; filename="{name}"'})

    # ------------------------------------------------ building a DT from the chat (category 1)
    # ------------------------------------------------ actions: the click of the operator (actions.py)
    async def action_route(request: Request):
        """POST /action: the click of the operator on Confirm or Cancel of a proposal. The proposal is
        checked again and only then executed (actions.confirm).
        """
        body = await request.json()
        ok, msg = await asyncio.to_thread(Z.confirm, str(body.get("id") or ""), bool(body.get("confirm")))
        print(f"[chat] action {body.get('id')} {'confirmed' if body.get('confirm') else 'cancelled'}: {msg}")
        return JSONResponse({"ok": ok, "message": msg})

    async def stop(request: Request):
        """The Stop button of the widget: straight to the bridge, without the model ("stop the arm" typed
        through the model took 31.6 s, too long for a stop)."""
        ok, msg = await asyncio.to_thread(Z.execute_now, a.device, "stop", "button")
        print(f"[chat] stop from the button: {msg}")
        return JSONResponse({"ok": ok, "message": msg})

    # ------------------------------------------------ the named points of the station, in the DT
    async def points_route(request: Request):
        """GET /points: the points of the station saved in the DT, for the Points tab."""
        try:
            rows = await asyncio.to_thread(Z.points_list, a.device)
        except (ValueError, Exception) as e:  # noqa: BLE001
            return JSONResponse({"error": str(e)}, status_code=502)
        return JSONResponse({"device": a.device, "points": rows})

    async def points_action_route(request: Request):
        """POST /points/action: the buttons of the Points tab. save stores the current pose as a point,
        write stores angles typed by hand, delete removes a point, go moves the arm there at once (the
        click is the command, with the same checks of the DT and of the bridge).
        """
        try:
            body = await request.json()
        except ValueError:
            body = {}
        try:
            if body.get("action") == "save":
                pose = await asyncio.to_thread(Z.point_save, a.device, body.get("name"), body.get("which"))
                return JSONResponse({"ok": True, "message": f"saved {body.get('name')} {body.get('which')}", "pose": pose})
            if body.get("action") == "write":
                pose = await asyncio.to_thread(Z.point_set, a.device, body.get("name"), body.get("which"), body.get("joints"))
                return JSONResponse({"ok": True, "message": f"written {body.get('name')} {body.get('which')}", "pose": pose})
            if body.get("action") == "delete":
                await asyncio.to_thread(Z.point_delete, a.device, str(body.get("name") or ""))
                return JSONResponse({"ok": True, "message": f"deleted {body.get('name')}"})
            if body.get("action") == "go":
                # the Go button of the Points tab. Decision of the author: the click of the operator is the command,
                # executed at once (no model, no second click); the checks of the DT and of the bridge stay the same.
                act = await asyncio.to_thread(Z.propose_go_point, a.device, str(body.get("name") or ""), body.get("which"))
                ok, msg = await asyncio.to_thread(Z.confirm, act["id"], True)
                print(f"[chat] Go {body.get('name')} {body.get('which')} from the Points tab: {msg}")
                return JSONResponse({"ok": ok, "message": msg, "warning": act["data"].get("warning"),
                                     "steps": act["data"].get("steps_text")}, status_code=200 if ok else 409)
        except ValueError as e:
            return JSONResponse({"ok": False, "message": str(e), "error": str(e)}, status_code=400)
        return JSONResponse({"ok": False, "error": "action must be save, write, delete or go"}, status_code=400)

    async def alarms_route(request: Request):
        """The Alarms section: quantities with an alarm threshold, and their change."""
        if request.method == "GET":
            try:
                rows = await asyncio.to_thread(Z.alarms_list, a.device)
            except (Exception, SystemExit) as e:  # noqa: BLE001
                return JSONResponse({"error": str(e)}, status_code=502)
            return JSONResponse({"device": a.device, "alarms": rows})
        try:
            body = await request.json()
        except ValueError:
            body = {}
        try:
            out = await asyncio.to_thread(Z.alarm_set, a.device, str(body.get("quantity") or ""), body.get("threshold"),
                                          body.get("value"))
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        Z._tell(f"the operator set the {out['threshold']} alarm threshold of {out['quantity']} to {out['value']:g} "
                f"(it was {out['before']}) in the Alarms section")
        return JSONResponse(dict(out, ok=True))

    async def job_route(request: Request):
        """The job of the bridge (station or sequence) for the Steps section: telemetry "job" of the device."""
        def read():
            """The last value of the telemetry 'job' of the device (the step of the station or
            sequence the bridge is doing) and its time.
            """
            import thingsboard as C
            c = C.client()
            dev = c.get("/api/tenant/devices", params={"deviceName": a.device}).json()
            r = c.get(f"/api/plugins/telemetry/DEVICE/{dev['id']['id']}/values/timeseries", params={"keys": "job"})
            v = ((r.json() if r.status_code == 200 else {}).get("job") or [None])[0]
            if not v:
                return None, None
            try:
                return json.loads(v["value"]), int(v["ts"])
            except (ValueError, TypeError):
                return None, None
        try:
            job, ts = await asyncio.to_thread(read)
        except (Exception, SystemExit) as e:  # noqa: BLE001
            return JSONResponse({"error": f"ThingsBoard does not answer: {e}"}, status_code=502)
        return JSONResponse({"device": a.device, "job": job, "ts": ts})

    async def gripper_route(request: Request):
        """The gripper buttons (Open / Close / Pump off), always at hand: GET its state (telemetry gripper and
        pump, recent only), POST executes at once, without the model (decision of the author), through the bridge."""
        if request.method == "GET":
            def read():
                """The state of gripper and pump from their last telemetry: True or False if the
                value is younger than 10 s, None if it is older or missing.
                """
                import thingsboard as C
                c = C.client()
                dev = c.get("/api/tenant/devices", params={"deviceName": a.device}).json()
                r = c.get(f"/api/plugins/telemetry/DEVICE/{dev['id']['id']}/values/timeseries", params={"keys": "gripper,pump"})
                vals = r.json() if r.status_code == 200 else {}
                now = time.time() * 1000
                out = {}
                for k in ("gripper", "pump"):
                    v = (vals.get(k) or [None])[0]
                    fresh = v and now - int(v["ts"]) < 10000
                    out[k] = (str(v["value"]) in ("1", "1.0", "true", "True")) if fresh else None
                return out
            try:
                return JSONResponse(dict(await asyncio.to_thread(read), device=a.device))
            except (Exception, SystemExit) as e:  # noqa: BLE001
                return JSONResponse({"error": f"ThingsBoard does not answer: {e}"}, status_code=502)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        what = str(body.get("action") or "")
        if what not in ("open", "close", "off"):
            return JSONResponse({"ok": False, "error": "action must be open, close or off"}, status_code=400)
        try:
            act = await asyncio.to_thread(Z.propose_arm, a.device, "gripper", None, None, what)
        except ValueError as e:
            return JSONResponse({"ok": False, "message": str(e), "error": str(e)}, status_code=409)
        ok, msg = await asyncio.to_thread(Z.confirm, act["id"], True)
        print(f"[chat] gripper {what} from the button: {msg}")
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 409)

    # ------------------------------------------------ start and stop the bridge from the chat
    async def _bridge(method, path, body=None):
        """Call the small service that starts and stops the bridge on this Mac
        (bridge/bridge_service.py), with the token it writes in .bridge_token when it starts. Returns
        (HTTP status, JSON); 503 with a message if the service is not on.
        """
        try:
            with open(BRIDGE_TOKEN, encoding="utf-8") as f:
                token = f.read().strip()
        except OSError:
            return 503, {"ok": False, "message": "the service that starts the bridge is not on: start it with bash start.sh"}
        try:
            async with httpx.AsyncClient(timeout=15) as cl:
                r = await cl.request(method, BRIDGE_URL + path, json=body, headers={"X-Token": token})
            return r.status_code, r.json()
        except (httpx.HTTPError, ValueError) as e:
            return 503, {"ok": False, "message": f"the service that starts the bridge does not answer ({type(e).__name__}): "
                                                    "start it with bash start.sh"}

    async def bridge_status_route(request: Request):
        """GET /bridge: whether the bridge is running and on which device."""
        code, j = await _bridge("GET", "/status")
        j["device_chat"] = a.device
        return JSONResponse(j, status_code=200 if code == 200 else code)

    async def bridge_action_route(request: Request):
        """POST /bridge/action: start or stop the bridge. Before the bridge is stopped a stop is sent to
        its arm, so that the arm does not keep moving without a bridge.
        """
        try:
            body = await request.json()
        except ValueError:
            body = {}
        what = body.get("action") if isinstance(body, dict) else None
        if what == "start":
            code, j = await _bridge("POST", "/start", {"device": a.device})
        elif what == "stop":
            _, st = await _bridge("GET", "/status")
            if st.get("on") and st.get("device"):     # an arm that is moving is stopped before its bridge
                try:
                    ok, msg = await asyncio.to_thread(Z.execute_now, st["device"], "stop", "button")
                except (Exception, SystemExit) as e:  # noqa: BLE001  (the bridge is stopped anyway)
                    msg = f"stop not sent: {e}"
                print(f"[chat] stop before stopping the bridge: {msg}")
            code, j = await _bridge("POST", "/stop")
        else:
            return JSONResponse({"ok": False, "message": "action must be start or stop"}, status_code=400)
        print(f"[chat] bridge {what}: {j.get('message')}")
        return JSONResponse(j, status_code=code)

    async def build_route(request: Request):
        """POST /build: start a build from the form of the chat (no question and no other build may be
        running).
        """
        if building():
            return JSONResponse({"error": "a build is already running"}, status_code=409)
        if state["lock"].locked():
            return JSONResponse({"error": "the chat is answering a question: try again shortly"}, status_code=409)
        try:
            params = await asyncio.to_thread(K.check, await request.json())
        except (ValueError, SystemExit) as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        state["job"] = K.start(params, a)
        return JSONResponse(state["job"].view())

    async def build_status_route(request: Request):
        """GET /build_status: the state and the new events of the build; while it runs the widget asks
        again every two seconds.
        """
        j = state["job"]
        if j is None:
            return JSONResponse({"state": None})
        return JSONResponse(j.view(int(request.query_params.get("since", 0) or 0)))

    async def build_answer_route(request: Request):
        """POST /build_status/answer: the answer of the operator to the question the agent is waiting on."""
        j = state["job"]
        if j is None or j.state != "waiting":
            return JSONResponse({"error": "no question waiting"}, status_code=409)
        j.give_answer(str((await request.json()).get("text", "")))
        return JSONResponse({"ok": True})

    async def stop_build_route(request: Request):
        """POST /build_status/stop: ask the build to stop. It ends at the next step of the agent, or
        within a second if it is waiting for an answer.
        """
        j = state["job"]
        if j is not None and building():
            j.stop = True
        return JSONResponse({"ok": True})

    async def build_options_route(request: Request):
        """GET /build_status/options: the default values of the build form (quantities, quantities with
        limits, margin, collection).
        """
        return JSONResponse({"quantities": K.DEFAULT_KEYS, "with_limits": K.DEFAULT_LIMITED, "margin": 10,
                             "collection": K.THESIS[0]})

    return Starlette(routes=[Route("/", home), Route("/status", status_route), Route("/models", models_route),
                             Route("/ask", ask_route, methods=["POST"]),
                             Route("/ask/stop", stop_question_route, methods=["POST"]),
                             Route("/devices", devices_route), Route("/device", choose_device_route, methods=["POST"]),
                             Route("/collections", collections_route, methods=["GET", "POST"]),
                             Route("/collections/upload", upload_route, methods=["POST"]), Route("/collections/pdf", pdf),
                             Route("/build", build_route, methods=["POST"]),
                             Route("/action", action_route, methods=["POST"]), Route("/stop", stop, methods=["POST"]), Route("/build_status", build_status_route),
                             Route("/bridge", bridge_status_route), Route("/bridge/action", bridge_action_route, methods=["POST"]),
                             Route("/points", points_route), Route("/points/action", points_action_route, methods=["POST"]),
                             Route("/job", job_route), Route("/gripper", gripper_route, methods=["GET", "POST"]), Route("/alarms", alarms_route, methods=["GET", "POST"]),
                             Route("/build_status/answer", build_answer_route, methods=["POST"]),
                             Route("/build_status/stop", stop_build_route, methods=["POST"]),
                             Route("/build_status/options", build_options_route)],
                     lifespan=lifespan,
                     middleware=[Middleware(CORSMiddleware, allow_origins=a.origins.split(","),
                                            allow_methods=["GET", "POST"], allow_headers=["Content-Type"])])


def main():
    """Read the options and start the chat server (uvicorn). By default it listens only on this Mac, because
    the agent reads ThingsBoard with the tenant account.
    """
    p = argparse.ArgumentParser()
    p.add_argument("--model", default=os.environ.get("CHAT_MODEL", "qwen3.8:27b"),
                   help="default model (qwen3.8:27b: 60/60 with the DT, 12.7 s per question with Fast)")
    p.add_argument("--backend", choices=["ollama", "openai"], default="ollama",
                   help="backend of the default model: ollama, or openai for DwarfStar")
    p.add_argument("--ollama-url", default=os.environ.get("OLLAMA_URL", "http://localhost:11434"))
    p.add_argument("--ds4", action="store_true", help="also offer the model of DwarfStar in the widget")
    p.add_argument("--ds4-url", default="http://127.0.0.1:8000", help="DwarfStar (ds4-server)")
    p.add_argument("--device", default="Dobot Magician (phase 2)", help="device of the DT in ThingsBoard")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1",
                   help="address to listen on: 127.0.0.1 on the Mac; 0.0.0.0 in the container (the port stays local only)")
    p.add_argument("--origins", default="http://localhost:8080,http://127.0.0.1:8080",
                   help="pages allowed to call the server (ThingsBoard)")
    p.add_argument("--search-mode", choices=["bm25", "hybrid", "semantic"], default="hybrid")
    p.add_argument("--embed", default=os.environ.get("EMBED_MODEL", "bge-m3"))
    p.add_argument("--num-ctx", type=int, default=65536)
    p.add_argument("--max-rounds", type=int, default=20)
    p.add_argument("--max-answer-tokens", type=int, default=8192)
    p.add_argument("--think", choices=["default", "off", "on"], default="default")
    a = p.parse_args()
    # only this Mac can reach the server: the agent reads ThingsBoard with the tenant account
    uvicorn.run(make_app(a), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
