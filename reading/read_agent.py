"""The reading agent (phase 2, category 2): the LLM answers the operator's questions reading the DT.

The operator chat (chat/chat_server.py) uses its function ask() and its instructions (COMMON and WITH_DT), with the
reading tools of dt_reader_mcp.py (DT in ThingsBoard) and the search tools of documents_mcp.py (documents of the
manufacturer).
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import asyncio
import json
import time
from zoneinfo import ZoneInfo

from build_agent import text_of

TZ = ZoneInfo("Europe/Rome")

COMMON = ("You are the assistant of the operator of a Dobot Magician robotic arm in the laboratory. "
          "Answer in English, briefly. If you do not have a piece of data, say so: do not estimate it and do not make it up. "
          "Never change data or configurations. It is now {now} (Italian time).")
WITH_DT = (" The digital twin (DT) of the arm is on ThingsBoard as the device '{device}': use the tools "
           "to read its values, limits, alarms and rules, and to search the manufacturer's documents. "
           "Answer only with what the tools give you, not with your general knowledge of the Dobot. "
           "For every number say where it comes from: data of the DT (with its time) or document and page. "
           "The telemetry keys are x, y, z, r (pose) and j1, j2, j3, j4 (angles of joints 1-4).")


async def ask(backend, sessions, tools, system, question, max_rounds, history=None, timing=None, local=None,
              max_same=None):
    """One question in a new conversation. Returns (answer, calls, seconds).
    `history` (only the operator chat uses it): earlier questions and answers of the same conversation,
    as [{"role": "user"|"assistant", "content": ...}], put before the question.
    `timing` (only the operator chat uses it): a list that receives, for every turn of the model, the
    times reported by Ollama and the seconds spent in the tools it asked for.
    `local` (only the operator chat uses it): tools run by the caller, {name: function(args) -> text}."""
    messages = ([{"role": "system", "content": system}] + list(history or [])
                + [{"role": "user", "content": question}])
    calls, t0, answer = [], time.time(), "(no answer: too many rounds of tools)"
    same = {}                 # chat only (max_same): the same call with the same arguments, how many times
    for _ in range(max_rounds):
        try:
            # in a thread, so that the chat server keeps answering (Stop, Go, gripper) while the model
            # generates, and a question can be stopped
            msg, tcs = await asyncio.to_thread(backend.chat, messages, tools)
        except Exception as e:  # noqa: BLE001
            answer = f"(interrupted: error of the model server: {e})"
            calls.append({"tool": "server_error", "args": {}, "ok": False, "result": str(e)[:300]})
            break
        messages.append(msg)
        if timing is not None:
            timing.append(dict(getattr(backend, "stats", {}) or {}, tools_s=0.0))
        if not tcs:
            answer = (msg.get("content") or "").split("</think>")[-1].strip()
            break
        for call_id, name, args in tcs:
            if isinstance(args, str):
                try:
                    args = json.loads(args or "{}")
                except ValueError:
                    args = {}
            sig = json.dumps([name, {k: v for k, v in args.items() if k != "device"}], sort_keys=True, default=str)
            same[sig] = same.get(sig, 0) + 1
            if max_same and same[sig] > max_same:
                # the model asked 19 times for the same reading (station_running, cycle_count) and ran out of rounds
                result = (f"ERROR: this exact call was already made {same[sig] - 1} times in this answer and its result "
                          "does not change: do not repeat it. Answer the operator now with what you have read.")
            elif local and name in local:
                try:
                    result = str(await asyncio.to_thread(local[name], args))
                except Exception as e:  # noqa: BLE001
                    result = f"ERROR: {e}"
            elif name not in sessions:
                result = f"ERROR: the tool '{name}' does not exist."
            else:
                t_tool = time.time()
                try:
                    result = text_of(await sessions[name].call_tool(name, args))[:6000]
                except Exception as e:  # noqa: BLE001
                    result = f"ERROR: {e!r}"
                if timing is not None:
                    timing[-1]["tools_s"] = round(timing[-1]["tools_s"] + time.time() - t_tool, 2)
            calls.append({"tool": name, "args": args, "ok": not result.startswith("ERROR"), "result": result[:400]})
            print(f"     {'ok ' if not result.startswith('ERROR') else 'ERR'} {name}"
                  f"({', '.join(f'{k}={v!r}' for k, v in args.items() if k != 'device')[:120]})")
            messages.append(backend.tool_message(call_id, name, result))
    return answer, calls, time.time() - t0
