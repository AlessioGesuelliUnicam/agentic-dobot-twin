"""The reading agent (phase 2, category 2): the LLM answers the operator's questions reading the DT.

The operator chat uses its function ask(). From the command line it runs the questions of questions.py:

Each question of questions.py is asked in a new conversation, in one of three conditions:
  --condition dt     the agent has the reading tools of dt_reader_mcp.py (DT in ThingsBoard) and the
                      search tools of documents_mcp.py (documents of the manufacturer);
  --condition documents  only the tools of the manufacturer's documents (documents_mcp.py): a RAG without the DT
  --condition none  the same model, with the same instructions, but no tools: it can answer only
                      from what it knows in general about the Dobot.
The answers are saved in results/reading_<model>_<condition>.jsonl, next to the right answers, which are read from
results/reading_truth.json (computed from the twin and the simulated shift; not part of this repository).

    python reading/read_agent.py --model qwen3:30b --condition dt
    python reading/read_agent.py --backend openai --base-url http://127.0.0.1:8000 --model qwen3.8-flash-next --condition none
    python reading/read_agent.py --model qwen3:30b --questions H1,L3          # only some questions
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import argparse
import asyncio
import json
import os
import re
import sys
import time
from contextlib import AsyncExitStack
from datetime import datetime
from zoneinfo import ZoneInfo

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from build_agent import Backend, text_of, to_tool
from questions import truth_file

TZ = ZoneInfo("Europe/Rome")

COMMON = ("You are the assistant of the operator of a Dobot Magician robotic arm in the laboratory. "
          "Answer in English, briefly. If you do not have a piece of data, say so: do not estimate it and do not make it up. "
          "Never change data or configurations. It is now {now} (Italian time).")
WITH_DT = (" The digital twin (DT) of the arm is on ThingsBoard as the device '{device}': use the tools "
           "to read its values, limits, alarms and rules, and to search the manufacturer's documents. "
           "Answer only with what the tools give you, not with your general knowledge of the Dobot. "
           "For every number say where it comes from: data of the DT (with its time) or document and page. "
           "The telemetry keys are x, y, z, r (pose) and j1, j2, j3, j4 (angles of joints 1-4).")


# 26 Nov: third condition, only the manufacturer's documents (a plain RAG on the manuals, no DT), to see what the DT adds
WITH_DOCS = (" You have the manufacturer's documents of the Dobot Magician: use the tools to search them and read their pages. "
             "Answer only with what the tools give you, not with your general knowledge of the Dobot. "
             "For every number say which document and page it comes from.")


def system_prompt(condition, device):
    now = datetime.now(TZ).strftime("%H:%M on %d/%m/%Y")
    extra = {"dt": WITH_DT.format(device=device), "documents": WITH_DOCS}.get(condition, "")
    return COMMON.format(now=now) + extra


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
    same = {}                 # 2 Dec (chat only, max_same): the same call with the same arguments, how many times
    for _ in range(max_rounds):
        try:
            # 2 Dec 2026: in a thread, so that the chat server keeps answering (Stop, Go, gripper) while the model
            # generates, and a question can be stopped; for the test runs nothing changes (one question at a time)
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
                # 2 Dec: the model asked 19 times for the same reading (station_running, cycle_count) and ran out of rounds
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


async def run(a, truth):
    device = truth["device"]
    qs = truth["questions"]
    ids = [x.strip() for x in a.questions.split(",")] if a.questions else list(qs)
    tag = re.sub(r"\W+", "_", a.model).strip("_")
    os.makedirs(a.folder, exist_ok=True)
    out = os.path.join(a.folder, f"reading_{tag}_{a.condition}.jsonl")
    env = {**os.environ, "SEARCH_MODE": a.search_mode, "EMBED_MODEL": a.embed}
    async with AsyncExitStack() as stack:
        sessions, tools = {}, []
        scripts = {"dt": ("dt_reader_mcp.py", "documents_mcp.py"), "documents": ("documents_mcp.py",)}.get(a.condition, ())
        if scripts:
            for script in scripts:
                r, w = await stack.enter_async_context(
                    stdio_client(StdioServerParameters(command=sys.executable, args=[_os.path.join(_ROOT, "mcp_servers", script)], env=env)))
                s = await stack.enter_async_context(ClientSession(r, w))
                await s.initialize()
                for t in (await s.list_tools()).tools:
                    sessions[t.name] = s
                    tools.append(to_tool(t))
        print(f"{a.model} ({a.backend}), condition '{a.condition}': {len(tools)} tools, "
              f"{len(ids)} questions -> {out}\n")
        backend = Backend(a)
        for qid in ids:
            q = qs[qid]
            print(f"[{qid}] {q['text']}")
            before = backend.retries
            answer, calls, sec = await ask(backend, sessions, tools, system_prompt(a.condition, device),
                                           q["text"], a.max_rounds)
            if backend.retries > before:   # 29 Nov: turns asked again after an HTTP 500 (see Backend.chat)
                calls.append({"tool": "server_retry", "args": {"n": backend.retries - before}, "ok": True,
                              "result": "turns asked again after an error 500 of the server"})
            print(f"  A: {answer[:600]}\n  ({len(calls)} calls, {sec:.0f} s)\n  right: {truth['truth'][qid]['expected']}\n")
            with open(out, "a", encoding="utf-8") as f:
                f.write(json.dumps({"model": a.model, "backend": a.backend, "condition": a.condition,
                                    "label": a.label, "search": f"{a.search_mode}:{a.embed}", "id": qid, "kind": q["kind"],
                                    "question": q["text"], "answer": answer, "calls": calls,
                                    "seconds": round(sec, 1), "truth": truth["truth"][qid],
                                    "day": truth["day"], "device": device,
                                    "time": datetime.now(TZ).isoformat(timespec="seconds")},
                                   ensure_ascii=False) + "\n")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model", default="qwen3:30b")
    p.add_argument("--backend", choices=["ollama", "openai"], default="ollama")
    p.add_argument("--base-url")
    p.add_argument("--condition", choices=["dt", "documents", "none"], default="dt")
    p.add_argument("--questions", help="comma-separated ids (default: all), e.g. H1,L3")
    p.add_argument("--search-mode", choices=["bm25", "hybrid", "semantic"], default="hybrid")
    p.add_argument("--embed", default=os.environ.get("EMBED_MODEL", "bge-m3"),
                   help="embedding model of the hybrid search (as in series B)")
    p.add_argument("--num-ctx", type=int, default=65536)
    p.add_argument("--max-rounds", type=int, default=20)
    p.add_argument("--max-answer-tokens", type=int, default=8192)
    p.add_argument("--think", choices=["default", "off", "on"], default="default")
    p.add_argument("--label", default="")
    p.add_argument("--folder", default="results",
                   help="output folder; e.g. results/exploratory to keep exploratory runs apart")
    a = p.parse_args()
    if not a.base_url:
        a.base_url = (os.environ.get("OLLAMA_URL", "http://localhost:11434") if a.backend == "ollama"
                      else "http://127.0.0.1:8000")
    path = truth_file()
    if not os.path.exists(path):
        sys.exit(f"{path} is missing: it holds the right answers of the questions (see questions.py).")
    truth = json.load(open(path, encoding="utf-8"))
    asyncio.run(run(a, truth))


if __name__ == "__main__":
    main()
