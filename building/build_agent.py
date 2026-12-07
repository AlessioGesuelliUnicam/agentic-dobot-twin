"""The building agent (phase 1, category 1): a local LLM builds the DT of the Dobot in ThingsBoard from its documents.

The LLM has two MCP servers and one local tool:
  - documents_mcp.py: search the documents in manuals/ and read their pages, with the source to cite;
  - dt_builder_mcp.py: create the device, document the quantities, add alarm rules and calculated
    fields; every tool checks its input, and a unit or a limit is accepted only if it is on the cited
    page or was given by the operator;
  - ask_operator: when a value is not in the documents, or the documents disagree, the LLM asks the
    operator. The answers are saved and the builder accepts them with source "operator".
At the end the DT is exported to results/ and, if a reference twin building/reference_dt.json is provided,
compared with it (compare_dt.py).

Models: Ollama (default) or any OpenAI-compatible server (--backend openai --base-url ...).

    python building/build_agent.py --model qwen3:30b                          # asks you in the terminal
    python building/build_agent.py --model qwen3:30b --answers my_answers.json   # fixed answers, for repeatable runs
    python building/build_agent.py --backend openai --base-url http://127.0.0.1:8000 --model <name>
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

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

KEYS = ["x", "y", "z", "r", "j1", "j2", "j3", "j4"]
# What the DT must say about each quantity: for the pose only the unit, for the joints also the limits.
# At the end of the run the script checks these fields (end-of-work check, see gaps()).
REQUIRED = {**{k: ["unit"] for k in ("x", "y", "z", "r")},
            **{k: ["unit", "min", "max"] for k in ("j1", "j2", "j3", "j4")}}

SYSTEM = """You are an engineer who builds the digital twin (DT) of a Dobot Magician robotic arm
on ThingsBoard. You work only with the tools; your general knowledge of the Dobot does NOT count as a source.

Device and profile to use: '{device}'.
The bridge script will send these quantities, with these names: x, y, z, r (pose) and j1, j2, j3, j4 (joints 1-4).
Source of the quantities: "bridge script: fields of the pose read from the arm".

Proceed as follows:
1. create_device with device and profile '{device}', the quantities above and their source.
2. For EVERY quantity, none excluded, search the documents (search_manual, short queries in English) for what it
   measures, its unit and its limits, and document it with describe_quantity. Needed: for x, y, z, r meaning and
   unit; for j1, j2, j3, j4 meaning, unit, minimum and maximum. In the source copy title and page
   as the tool gives them. Write a unit, a minimum or a maximum ONLY if the cited page states it
   explicitly for that quantity, and copy into evidence the exact words of the page that state it
   (several pieces separated by " | "): the tool checks them and refuses the values that are not there.
3. If a unit or a limit is not in the documents, or different documents give different values, ask
   the operator with ask_operator: one question at a time, clear, with the values and sources you found
   (the same question can be about several quantities, in keys, if the answer holds for all of them).
   If the operator answers, use the value and write "operator" in the source; if they do not know, leave it empty.
4. For every documented limit add an alarm rule with add_limit_alarm, margin {margin},
   severity MAJOR, source "margin chosen by the operator", and a calculated field with add_margin_field.
5. Call dt_summary: if it warns about undocumented quantities, document them. Then end with a short
   list in English of what the documents do not say and of what the operator decided.
If a tool answers ERROR, read the reason and correct the call."""

ASK_TOOL = {"type": "function", "function": {
    "name": "ask_operator",
    "description": ("Ask the operator of the arm about one item (field) of one or more quantities, when the "
                    "documents do not give it or give different values. keys: the telemetry keys the question is "
                    "about (e.g. [\"x\", \"y\", \"z\"] if the answer is the same for all). field: meaning, unit, "
                    "min, max or other. Put in the question the values and sources you found, if any. "
                    "Returns the operator's answer, which then counts for every key listed."),
    "parameters": {"type": "object", "required": ["keys", "field", "question"], "properties": {
        "keys": {"type": "array", "items": {"type": "string"}, "description": "telemetry keys, e.g. [\"j1\"]"},
        "field": {"type": "string", "enum": ["meaning", "unit", "min", "max", "other"]},
        "question": {"type": "string", "description": "the question, in English"}}}}}


# what counts as "I don't know" in an operator's answer (Italian answers are recognised too)
DONT_KNOW = ("i don't know", "i dont know", "don't know", "dont know", "unknown", "not known", "no idea", "-", "?",
             "non lo so", "non so", "boh")


class Operator:
    """Answers ask_operator: from a file of fixed answers (repeatable runs) or from the terminal.
    Every answer is appended to `log`, the file the builder reads to accept the operator's values."""

    def __init__(self, answers_file, log):
        self.fixed = json.load(open(answers_file, encoding="utf-8")) if answers_file else None
        self.log, self.rows = log, []
        json.dump([], open(log, "w"))

    @staticmethod
    def fields_of(field):
        """The fields a question is about. Small models write 'min_value', 'max_value' or
        'min_value,max_value' instead of the enum: they are mapped to min and max."""
        f = str(field or "").lower()
        out = [n for n in ("unit", "min", "max") if n in f]
        if "mean" in f:
            out.append("meaning")
        return out or ["other"]

    def interactive(self, keys, field, question):
        """The operator's answer to one field, in the terminal. The operator chat replaces this method."""
        print(f"\n  ?  The agent asks [{','.join(keys)}.{field}]: {question}")
        return input(f"     Answer for {field} (enter = I don't know): ").strip() or "I don't know"

    def ask(self, keys, field, question):
        """One question about one or more fields of one or more quantities; each answer is logged for
        every key, so that the builder and the end-of-work check find it."""
        keys = [keys] if isinstance(keys, str) else [k for k in keys if isinstance(k, str)]
        if not keys:
            return "ERROR: give at least one quantity in keys."
        fields = self.fields_of(field)
        said, known = [], set()
        for f in fields:
            if self.fixed is not None:
                answers = ["I don't know" if (self.fixed.get(k) or {}).get(f) is None else str(self.fixed[k][f])
                           for k in keys]
                answer = answers[0] if len(set(answers)) == 1 else "; ".join(f"{k}: {a}" for k, a in zip(keys, answers))
                print(f"  ?  [{','.join(keys)}.{f}] {question}\n     fixed answer: {answer}")
            else:
                answer = self.interactive(keys, f, question)
                answers = [answer] * len(keys)
            for k, a in zip(keys, answers):
                value = None if a.strip().lower().rstrip(".") in DONT_KNOW else a
                if value is not None and f in ("min", "max"):
                    m = re.search(r"-?\d+(?:[.,]\d+)?", value)
                    value = float(m.group().replace(",", ".")) if m else None
                if value is not None:
                    known.add(k)
                self.rows.append({"key": k, "field": f, "field_asked": field, "question": question, "answer": a,
                                  "value": value, "keys_asked": keys,
                                  "time": datetime.now().isoformat(timespec="seconds")})
            said.append(answer if len(fields) == 1 else f"{f}: {answer}")
        json.dump(self.rows, open(self.log, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        if not known:
            return "The operator does not know: leave the field empty and report it at the end."
        return (f"The operator answers: {'; '.join(said)} (holds for: {', '.join(k for k in keys if k in known)}). "
                "If you use this value, write \"operator\" in the source of describe_quantity.")


# 2 Dec 2026: a model in the cloud (Gemini, free tier) answers 429 when the requests per minute are used up: wait
# and ask again, at most RATE_RETRY times (the local servers never answer 429)
RATE_RETRY, RATE_WAIT_S = 4, 20


class ServerError500(RuntimeError):
    """HTTP 500 from the model server. With qwen3.8:27b on Ollama it means the model wrote a tool call that the
    server cannot parse ("qwen3.5 tool call parsing failed: XML syntax error", Ollama log, 27-29 Nov)."""


RETRY_NOTE = ("(note from the script, not from the operator) Your last answer could not be read: the server could "
              "not parse the tool call, probably written in an invalid format. "
              "Write the call again correctly or, if you do not need a tool, answer directly.")
MAX_RETRY = 2   # 29 Nov: before, the first HTTP 500 stopped the run


class Backend:
    """One chat turn with tools, on Ollama or on an OpenAI-compatible server."""

    def __init__(self, a):
        self.a, self.http = a, httpx.Client(trust_env=False, timeout=1800)
        self.stats = {}   # times of the last turn, as reported by Ollama (only read by the chat)
        self.retries = 0  # HTTP 500 answers retried so far, in this run

    def chat(self, messages, tools):
        """One turn. On HTTP 500 (a tool call the server cannot parse) the same turn is asked again, at most
        MAX_RETRY times, with a note that the last answer was not readable: at temperature 0 the same request
        would give the same broken answer, the note changes the request. The note is not kept in the history."""
        for attempt in range(MAX_RETRY + 1):
            try:
                return self._chat(messages if attempt == 0 else messages + [{"role": "user", "content": RETRY_NOTE}],
                                  tools)
            except ServerError500 as e:
                if attempt == MAX_RETRY:
                    raise
                self.retries += 1
                print(f"\n  !! answer of the model not readable by the server (500): retrying with a note "
                      f"({attempt + 1}/{MAX_RETRY}) [{str(e)[:150]}]")

    def _chat(self, messages, tools):
        a = self.a
        if a.backend == "ollama":
            body = {"model": a.model, "messages": messages, "stream": False,
                    "options": {"temperature": 0, "seed": 42, "num_ctx": a.num_ctx,
                                "num_predict": a.max_answer_tokens}}
            if tools:
                body["tools"] = tools
            if a.think != "default":
                body["think"] = a.think == "on"
            r = self.http.post(f"{a.base_url}/api/chat", json=body)
            if r.status_code == 500:
                raise ServerError500(f"the server answered 500: {r.text[:300]}")
            r.raise_for_status()
            j = r.json()
            ns = 1e9
            self.stats = {"load_s": round(j.get("load_duration", 0) / ns, 2),
                          "prompt_tokens": j.get("prompt_eval_count", 0),
                          "prompt_s": round(j.get("prompt_eval_duration", 0) / ns, 2),
                          "output_tokens": j.get("eval_count", 0),
                          "output_s": round(j.get("eval_duration", 0) / ns, 2)}
            msg = j["message"]
            calls = [(None, tc["function"]["name"], tc["function"].get("arguments") or {})
                     for tc in msg.get("tool_calls") or []]
            return msg, calls
        body = {"model": a.model, "messages": messages, "temperature": 0, "seed": 42,
                "max_tokens": a.max_answer_tokens}
        if getattr(a, "no_seed", False):   # 2 Dec: Gemini, through its OpenAI-compatible endpoint
            body.pop("seed")
        if tools:   # no tools at all (phase 2 without the DT): the key is left out
            body["tools"] = tools
        url = getattr(a, "chat_url", None) or f"{a.base_url}/v1/chat/completions"
        key = getattr(a, "api_key", None)
        for attempt in range(RATE_RETRY + 1):
            r = (self.http.post(url, json=body, headers={"Authorization": f"Bearer {key}"}) if key
                 else self.http.post(url, json=body))
            if r.status_code != 429 or attempt == RATE_RETRY:
                break
            print(f"\n  !! the model server answered 429 (rate limit): waiting {RATE_WAIT_S * (attempt + 1)} s")
            time.sleep(RATE_WAIT_S * (attempt + 1))
        if r.status_code == 500:
            raise ServerError500(f"the server answered 500: {r.text[:300]}")
        if r.status_code >= 400:
            raise RuntimeError(f"the server answered {r.status_code}: {r.text[:500]}")
        msg = r.json()["choices"][0]["message"]
        msg["content"] = msg.get("content") or ""
        # The reasoning is not sent back in the history: a server that renders it again (ds4 does)
        # would fill the context with old reasoning. The model keeps what it decided in its tool calls.
        for k in ("reasoning_content", "reasoning"):
            msg.pop(k, None)
        calls = [(tc.get("id"), tc["function"]["name"], tc["function"].get("arguments") or "{}")
                 for tc in msg.get("tool_calls") or []]
        return msg, calls

    def tool_message(self, call_id, name, result):
        if self.a.backend == "ollama":
            return {"role": "tool", "content": result, "tool_name": name}
        return {"role": "tool", "tool_call_id": call_id, "content": result}


def to_tool(t):
    schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {"type": "object"}
    return {"type": "function", "function": {"name": t.name, "description": t.description or "",
                                             "parameters": schema}}


def text_of(result):
    return "".join(getattr(c, "text", "") for c in (result.content or []))


def gaps(device, operator, required=None):
    """End-of-work check: the required fields that are still empty in the DT on ThingsBoard and that the
    operator was not asked about, or that the operator answered but the LLM did not write."""
    import export_dt  # noqa: E402  (logs in to ThingsBoard only when needed)
    q = export_dt.export(device)["quantities"]
    asked = {(r["key"], r["field"]): r for r in operator.rows}
    out = []
    for key, fields in (required or REQUIRED).items():
        for f in fields:
            if (q.get(key) or {}).get(f) not in (None, ""):
                continue
            r = asked.get((key, f))
            if r is None:
                out.append(f"{key} {f}: not written and not asked to the operator")
            elif r["value"] is not None:
                out.append(f"{key} {f}: the operator answered '{r['answer']}' but it was not written with describe_quantity")
    return out


async def run(a, device, operator, system=None, request=None, required=None, env_extra=None, report=None):
    """The building agent. The command line uses only the first three arguments. The operator chat
    (chat/build_job.py) passes its own system prompt and request, the quantities required, the folder
    of the documents (env_extra) and `report`, called with every step so that the chat can show it."""
    def tell(**event):
        if report:
            report(event)
    env = {**os.environ, "OPERATOR_FILE": operator.log, "SEARCH_MODE": a.search_mode, **(env_extra or {})}
    async with AsyncExitStack() as stack:
        route, tools = {}, [ASK_TOOL]
        for script in ("documents_mcp.py", "dt_builder_mcp.py"):
            r, w = await stack.enter_async_context(
                stdio_client(StdioServerParameters(command=sys.executable, args=[_os.path.join(_ROOT, "mcp_servers", script)], env=env)))
            s = await stack.enter_async_context(ClientSession(r, w))
            await s.initialize()
            for t in (await s.list_tools()).tools:
                route[t.name] = s
                tools.append(to_tool(t))
        print(f"{a.model} ({a.backend}): {len(tools)} tool\n")
        backend = Backend(a)
        messages = [{"role": "system", "content": system or SYSTEM.format(device=device, margin=a.margin)},
                    {"role": "user", "content": request or f"Build the DT of the device '{device}' from the documents."}]
        calls, t0, answer = [], time.time(), "(no answer: too many rounds of tools)"
        reminders = 0
        for _ in range(a.max_rounds):
            try:
                msg, tcs = backend.chat(messages, tools)
            except Exception as e:  # noqa: BLE001  (model server error: stop, but keep what was done)
                print(f"\n  !! error of the model server: {e}")
                tell(kind="error", text=f"error of the model server: {e}")
                calls.append({"tool": "server_error", "args": {}, "ok": False, "result": f"ERROR: {e}"[:300]})
                answer = f"(interrupted: error of the model server: {e})"
                break
            messages.append(msg)
            if not tcs:
                answer = (msg.get("content") or "").split("</think>")[-1].strip()
                try:
                    missing = gaps(device, operator, required) if reminders < a.max_reminders else []
                except (Exception, SystemExit) as e:  # noqa: BLE001  (TB down or device missing: keep the run)
                    print(f"\n  !! end-of-work check failed: {e!r}")
                    calls.append({"tool": "end_check", "args": {"n": reminders + 1}, "ok": False,
                                  "result": f"ERROR: {e!r}"[:300]})
                    missing = []
                if not missing:
                    break
                reminders += 1
                text = ("End-of-work check (from the script, not from the operator). The DT still lacks:\n- "
                        + "\n- ".join(missing) + "\nFor each one: search for it in the documents; if it is not there or the documents "
                        "give different values, ask the operator with ask_operator; if the operator answers, "
                        "write it with describe_quantity; if they do not know, leave it empty. Then finish.")
                print(f"\n  >> end-of-work check {reminders}: {len(missing)} missing fields")
                tell(kind="check", text=f"end-of-work check: {len(missing)} fields missing", details=missing)
                calls.append({"tool": "end_check", "args": {"n": reminders}, "ok": True,
                              "result": "; ".join(missing)[:300]})
                messages.append({"role": "user", "content": text})
                continue
            for call_id, name, args in tcs:
                if isinstance(args, str):
                    try:
                        args = json.loads(args or "{}")
                    except ValueError:
                        args = {}
                if name == "ask_operator":
                    asked = sum(c["tool"] == "ask_operator" for c in calls)
                    result = ("ERROR: too many questions to the operator; decide with what you have." if asked >= a.max_questions
                              else operator.ask(args.get("keys") or args.get("key") or [], args.get("field", "other"),
                                             args.get("question", "")))
                elif name not in route:
                    result = f"ERROR: the tool '{name}' does not exist."
                else:
                    try:
                        result = text_of(await route[name].call_tool(name, args))[:6000]
                    except Exception as e:  # noqa: BLE001
                        result = f"ERROR: {e!r}"
                ok = not result.startswith("ERROR")
                calls.append({"tool": name, "args": args, "ok": ok, "result": result[:300]})
                shown = ", ".join(f"{k}={v!r}" for k, v in args.items() if k != "device")[:160]
                print(f"  {'ok ' if ok else 'ERR'} {name}({shown})")
                tell(kind="tool", tool=name, args={k: v for k, v in args.items() if k != "device"}, ok=ok,
                     result=result[:400])
                messages.append(backend.tool_message(call_id, name, result))
        if backend.retries:   # 29 Nov: the turns asked again after an HTTP 500, saved with the calls
            calls.append({"tool": "server_retry", "args": {"n": backend.retries}, "ok": True,
                          "result": f"{backend.retries} turns asked again after an error 500 of the server"})
        return answer, calls, time.time() - t0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model", default="qwen3:30b")
    p.add_argument("--backend", choices=["ollama", "openai"], default="ollama")
    p.add_argument("--base-url", help="default: http://localhost:11434 (ollama) or http://127.0.0.1:8000 (openai)")
    p.add_argument("--device", help="default: 'Dobot Magician (LLM <model> <HHMM>)'")
    p.add_argument("--answers", help="JSON file with the operator's fixed answers (no questions in the terminal)")
    p.add_argument("--margin", type=float, default=10, help="margin of the alarms, in the unit of the quantity")
    p.add_argument("--num-ctx", type=int, default=65536)
    p.add_argument("--max-rounds", type=int, default=60)
    p.add_argument("--max-questions", type=int, default=20)
    p.add_argument("--max-answer-tokens", type=int, default=8192,
                   help="cap on the tokens of one answer (reasoning included): stops a reasoning that loops")
    p.add_argument("--search-mode", choices=["bm25", "hybrid", "semantic"], default="hybrid",
                   help="search of the manual server: bm25 (lexical) or hybrid (bm25 + embeddings via Ollama)")
    p.add_argument("--max-reminders", type=int, default=2,
                   help="how many times the end-of-work check can send the LLM back (0 = no check)")
    p.add_argument("--think", choices=["default", "off", "on"], default="default")
    p.add_argument("--label", default="", help="free label saved with the run, e.g. 'run 2 of 3'")
    a = p.parse_args()
    if not a.base_url:
        a.base_url = (os.environ.get("OLLAMA_URL", "http://localhost:11434") if a.backend == "ollama"
                      else "http://127.0.0.1:8000")
    stamp = datetime.now().strftime("%H%M%S")
    tag = re.sub(r"\W+", "_", a.model).strip("_")
    device = a.device or f"Dobot Magician (LLM {tag} {stamp})"

    os.makedirs("results", exist_ok=True)
    operator = Operator(a.answers, os.path.join("results", f"operator_{tag}_{stamp}.json"))
    answer, calls, sec = asyncio.run(run(a, device, operator))
    refused = sum(not c["ok"] for c in calls)
    asked = sum(c["tool"] == "ask_operator" for c in calls)
    rem = sum(c["tool"] in ("end_check", "controllo_fine") for c in calls)
    print(f"\nFinal answer:\n{answer}\n\n{len(calls) - rem} calls, {refused} refused, "
          f"{asked} questions to the operator, {rem} end-of-work checks, {sec:.0f} s")

    out = os.path.join("results", f"dt_{tag}_{stamp}.json")
    try:
        import export_dt  # noqa: E402  (logs in to ThingsBoard only now)
        json.dump(export_dt.export(device), open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    except (Exception, SystemExit) as e:  # noqa: BLE001  (the run is saved anyway; export later with export_dt.py)
        print(f"\nExport of the DT failed ({e!r}). When ThingsBoard is on: "
              f"python building/export_dt.py \"{device}\" --out {out}")
    with open(f"results/building_{tag}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"model": a.model, "backend": a.backend, "think": a.think, "device": device,
                            "label": a.label, "fixed_answers": a.answers, "margin": a.margin,
                            "max_reminders": a.max_reminders, "max_tokens_answer": a.max_answer_tokens,
                            "search": a.search_mode if a.search_mode == "bm25" else
                            f"{a.search_mode}:{os.environ.get('EMBED_MODEL', 'bge-m3')}:c{os.environ.get('EMBED_CHUNK', '500')}",
                            "reminders": rem,
                            "answer": answer, "calls": calls, "operator": operator.rows, "dt_file": out,
                            "seconds": round(sec, 1)}, ensure_ascii=False) + "\n")
    if not os.path.exists(out):
        return
    print("DT exported to", out)
    if os.path.exists(os.path.join("building", "reference_dt.json")):
        import compare_dt  # noqa: E402
        sys.argv = ["compare_dt.py", os.path.join("building", "reference_dt.json"), out, "--operator-log", operator.log]
        compare_dt.main()


if __name__ == "__main__":
    main()
