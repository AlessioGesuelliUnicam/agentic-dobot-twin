"""Building the DT from the operator chat (category 1 inside ThingsBoard), and the documents it is built from.

The agent and the tools are those of phase 1 (building/build_agent.py, mcp_servers/dt_builder_mcp.py and
documents_mcp.py), with the same checks on the sources. What changes is only the interface:
  - the operator describes the DT in the chat and chooses the documents; the agent's questions
    (ask_operator) appear in the chat and wait for the answer there;
  - every step of the agent is shown while it works; at the end the chat shows the card of the DT;
  - the documents are uploaded from the chat into "collections", folders in documents/, separate from
    manuals/ (the five Dobot documents, offered as a fixed collection that cannot change).
The builds are saved in results/chat_builds/.
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import argparse
import asyncio
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime

DOCS = "documents"                                 # one folder per collection uploaded from the chat
OUT = os.path.join("results", "chat_builds")  # the DTs built from the chat
THESIS = ("Dobot Magician (thesis documents)", "manuals")
DEFAULT_KEYS = "x, y, z, r, j1, j2, j3, j4"
DEFAULT_LIMITED = "j1, j2, j3, j4"
_indexing = {}                                     # collection folder -> "running" | "ready" | "error: ..."

SYSTEM_CHAT = """You are an engineer who builds the digital twin (DT) of a device on ThingsBoard, starting
from the documents chosen by the operator. You work only with the tools; your general knowledge does NOT count as a source.

Request of the operator: {request}

Device and profile to use: '{device}'.
The device will send these quantities, with these names: {keys}.
Source of the quantities: "{keys_source}".

Proceed as follows:
1. create_device with device and profile '{device}', the quantities above and their source.
2. For EVERY quantity, none excluded, search the documents (search_manual, short queries in English) for what it
   measures, its unit and its limits, and document it with describe_quantity. Needed: {needs}. In the source copy title
   and page as the tool gives them. Write a unit, a minimum or a maximum ONLY if the cited page states it
   explicitly for that quantity, and copy into evidence the exact words of the page that state it
   (several pieces separated by " | "): the tool checks them and refuses the values that are not there.
3. If a unit or a limit is not in the documents, or different documents give different values, ask
   the operator with ask_operator: one question at a time, clear, with the values and sources you found
   (the same question can be about several quantities, in keys, if the answer holds for all of them).
   Ask for the value ("What is the unit of r?"); if you propose a value to confirm, write only one
   ("Is the unit of r °?"), so that a "yes" is clear. For a limit on which the documents disagree ask for
   the number ("What is the minimum of j4: -135, -150, or don't you know?").
   If the operator answers, use the value and write "operator" in the source; if they do not know, leave it empty.
4. For every documented limit add an alarm rule with add_limit_alarm, margin {margin},
   severity MAJOR, source "margin chosen by the operator", and a calculated field with add_margin_field.
5. Call dt_summary: if it warns about undocumented quantities, document them. Then end with a short
   list in English of what the documents do not say and of what the operator decided.
If you have a doubt or something is ambiguous, do not choose yourself: ask the operator with ask_operator, citing the
possible values and the page. For example: several values in the same row of a table and it is not clear which column
or variant holds for this device; a code of the product name that you cannot interpret with certainty; documents that
disagree; a table that you cannot read with certainty from the text. That the check accepts a value does not mean it is
the right one for this device: check also what it refers to.
If a tool answers ERROR, read the reason and correct the call."""


SYSTEM_UPDATE = """You are an engineer who updates the digital twin (DT) of a device on ThingsBoard. The DT of
'{device}' already exists, with the source of every value. You work only with the tools; your general knowledge does
NOT count as a source.

What the operator asks: {request}
Quantities concerned: {keys}.

Proceed as follows:
1. Call dt_summary to see what the DT contains now.
2. Do ONLY what the operator asks, on the quantities concerned: the rest of the DT must not be touched.
3. To complete or correct a quantity use describe_quantity rewriting ALL its fields: copy the ones that do not
   change from the current DT below, with the same source and the same evidence (the values given earlier by the
   operator are already in their log and are accepted). A new value must come from the documents
   (search_manual, then evidence with the exact words of the page) or from the operator: if the operator already wrote
   it in the request, ask them to confirm it with ask_operator, one field per question and a single proposed value
   (e.g. "Is the minimum of j4 -90?"): only so does the tool accept it. If different documents give different values,
   ask the operator which one to use.
4. If you add or change a limit, update the alarm rule with add_limit_alarm (margin {margin}, severity MAJOR,
   source "margin chosen by the operator") and the calculated field with add_margin_field.
5. If the operator adds a new quantity, call create_device with device and profile '{profile}' and ALL the
   quantities: those of before ({all_keys}) plus the new ones; then document it as in step 3.
6. Call dt_summary and end with a short list in English of what changed and where every new value comes from.
If you have a doubt or something is ambiguous, do not choose yourself: ask the operator with ask_operator, citing the
possible values and the page. For example: several values in the same row of a table and it is not clear which column
or variant holds for this device; a code of the product name that you cannot interpret with certainty; documents that
disagree; a table that you cannot read with certainty from the text. That the check accepts a value does not mean it is
the right one for this device: check also what it refers to.
If a tool answers ERROR, read the reason and correct the call.

Current DT of the quantities concerned:
{current}"""

FIELDS_IT = {"meaning": "meaning", "unit": "unit", "min": "minimum", "max": "maximum", "source": "source"}


def differences(before, after):
    """What changed in the DT: one row per field, alarm rule or calculated field."""
    out = []
    if before.get("declared_keys") != after.get("declared_keys"):
        out.append({"what": "declared quantities", "before": ", ".join(before.get("declared_keys") or []),
                    "after": ", ".join(after.get("declared_keys") or [])})
    qb, qa = before.get("quantities") or {}, after.get("quantities") or {}
    for k in sorted(set(qb) | set(qa)):
        for f, it in FIELDS_IT.items():
            vb, va = (qb.get(k) or {}).get(f), (qa.get(k) or {}).get(f)
            if vb != va:
                out.append({"what": f"{k}: {it}", "before": vb, "after": va})
    for what, items, val in (("alarm", "alarm_rules", lambda x: f"{x.get('operation')} {x.get('threshold')} ({x.get('severity')})"),
                             ("calculated field", "calculated_fields", lambda x: f"{x.get('output')} = {x.get('expression')}")):
        rb = {x["name"]: val(x) for x in before.get(items) or []}
        ra = {x["name"]: val(x) for x in after.get(items) or []}
        for n in sorted(set(rb) | set(ra)):
            if rb.get(n) != ra.get(n):
                out.append({"what": f"{what} '{n}'", "before": rb.get(n), "after": ra.get(n)})
    return out


def operator_rows_from(dt):
    """The values the operator gave in earlier builds, as the DT records them (provenance 'operator'): they go
    in the log of the update, so that rewriting a quantity keeps them without asking again."""
    rows, now = [], datetime.now().isoformat(timespec="seconds")
    for k, q in (dt.get("quantities") or {}).items():
        for f, who in (q.get("provenance") or {}).items():
            if who in ("operator", "operatore") and q.get(f) not in (None, ""):
                rows.append({"key": k, "field": f, "field_asked": f, "question": "(earlier build)",
                             "answer": str(q[f]), "answer_raw": "(in the DT, given by the operator in an earlier build)",
                             "value": q[f], "keys_asked": [k], "time": now})
    return rows


# ---------------------------------------------------------------- the operator's answers

# A person answers "sì, in gradi" or "Non lo so: dipende dalla versione", not "°" or "non lo so". The check
# of the builder (mcp_servers/dt_builder_mcp.py) accepts a value of the operator only if it is the answer,
# word for word, and it must stay so: it is what keeps invented values out of the DT, and phase 1 was run
# with it. So the chat turns the answer into the value with fixed rules, without an LLM (an LLM could read a
# "sì" as any value): the value must be in the answer, or be the only one written in the question that was
# shown to the operator. When it is not clear, the chat asks the operator again and the agent waits.

UNITS = [("°", [r"°", r"\bgrad[oi]\b", r"\bdegrees?\b", r"\bdeg\b"]),
         ("mm", [r"\bmm\b", r"\bmillimetr[oi]\b", r"\bmillimet(?:er|re)s?\b"]),
         ("cm", [r"\bcm\b", r"\bcentimetr[oi]\b"]),
         ("m", [r"\bm\b", r"\bmetr[oi]\b", r"\bmet(?:er|re)s?\b"]),
         ("rad", [r"\brad\b", r"\bradiant[ei]\b", r"\bradians?\b"])]
UNKNOWN = re.compile(r"^\s*(i\s+do\s*n[o']?t\s+know|do\s*n[o']?t\s+know|no\s+idea|not\s+sure|unknown|not\s+known|"
                     r"non\s+(lo\s+)?so|non\s+saprei|non\s+lo\s+sappiamo|boh|n/?a\b|-+\s*$|\?+\s*$)", re.I)
YES = re.compile(r"^\s*(yes|yeah|yep|ok(ay)?|correct|right|exactly|confirmed?|sure|that's\s+right|"
                 r"s[iìí]|esatto|confermo|certo|giusto|corretto|va\s+bene)\b", re.I)
NO = re.compile(r"^\s*no\b", re.I)
# "no unit" began with "no" and was read as "I don't know"; a quantity without unit is "dimensionless"
NO_UNIT = re.compile(r"^\s*(no\s+units?|none|dimensionless|unitless|without\s+(?:a\s+)?unit|it\s+has\s+no\s+unit|"
                     r"senza\s+unit[àa]|adimensionale|nessuna(?:\s+unit[àa])?)\b", re.I)
NUMBER = re.compile(r"(±|\+/-)?\s*([-−﹣]?)\s*(?<![\w.])(\d+(?:[.,]\d+)?)(?!\w)")   # not the 4 of j4


def _units(text):
    """The units mentioned in an answer of the operator, recognised by the patterns of UNITS (for example
    'degrees', 'deg' and '°' all give '°').
    """
    return [u for u, pats in UNITS if any(re.search(x, text, re.I) for x in pats)]


def _numbers(text):
    """Numbers in the answer; ±150 counts as both -150 and 150."""
    out = []
    for pm, sign, digits in NUMBER.findall(text):
        v = float(digits.replace(",", "."))
        out += [-v, v] if pm else [-v if sign else v]
    return out


def _without_refs(text):
    """The text without page numbers and versions (p. 23, pp. 15-16, pag. 97, V1.5.1): they are not values.
    In an answer too ("10 bar, catalogo p. 52" was read as the range 10 ... 52)."""
    t = re.sub(r"\b(?:pp?|pag(?:ina|ine)?|pages?)\.?\s*\d+(?:\s*[-\u2013]\s*\d+)?", " ", text or "", flags=re.I)
    return re.sub(r"\bV?\d+(?:\.\d+){2,}\b|\bV\d+(?:\.\d+)?\b", " ", t)


def _proposed_numbers(question):
    """The numbers a question proposes, without page numbers and versions (p. 23, V1.5.1): a "sì" can confirm
    a limit only if the question proposes one number, or one range written as ±90.
    If the whole question has more numbers, the sentence with the question mark counts ("You mentioned J4
    limits of -150 to 150 degrees. Is the minimum of j4 -150?": a "yes" was refused, the minimum is -150)."""
    q = _without_refs(question)
    tokens = NUMBER.findall(q)
    if len(tokens) == 1:
        return _numbers(q)
    asked = [x for x in re.split(r"(?<=[.!?])\s+", q) if "?" in x]
    if asked and len(NUMBER.findall(asked[-1])) == 1:
        return _numbers(asked[-1])
    return None


def _fmt(v):
    """A number as short text: 150.0 becomes '150', 12.5 stays '12.5'."""
    return str(int(v)) if v == int(v) else str(v)


def interpret(field, answer, question):
    """(value, None) with the value to record ("I don't know" if the operator does not know), or (None, message)
    when the answer is not clear and the operator must be asked again."""
    a = (answer or "").strip()
    if not a or UNKNOWN.match(a):
        return "I don't know", None
    if field == "unit":
        if NO_UNIT.match(a):
            return "dimensionless", None
        if re.search(r"\w\s*/\s*\w", a):          # mm/s, °/s: written as the operator wrote it
            return a, None
        if re.fullmatch(r"[^\s,;:]+", a) and not YES.match(a) and not NO.match(a):   # one word: "gradi", "N·m"
            exact = [u for u, pats in UNITS if any(re.fullmatch(x, a, re.I) for x in pats)]
            return (exact[0] if exact else a), None
        found = _units(a)
        if len(found) == 1:
            return found[0], None
        if len(found) > 1:
            return None, f"The answer contains several units ({', '.join(found)}): write the right one."
        if YES.match(a):
            asked = _units(question or "")
            if len(asked) == 1:
                return asked[0], None
            # "Is the unit of gripper_grips: no unit (dimensionless)?" -> "yes" was refused
            if not asked and re.search(r"\b(dimensionless|unitless|no\s+units?|without\s+(?:a\s+)?unit)\b", question or "", re.I):
                return "dimensionless", None
            return None, "A yes is not enough here: the question does not propose a single unit. Write the unit (for example mm or °)."
        if NO.match(a):
            if len(_units(question or "")) != 1:   # "Do you know the unit? If not, I leave it empty": "no" = I don't know
                return "I don't know", None
            return None, "Write the right unit (for example mm or °), or I don't know."
        return a, None                              # a unit the rules do not know: as the operator wrote it
    if field in ("min", "max"):
        clean = _without_refs(a).strip()
        nums = _numbers(clean)
        lead = re.match(r"\s*(±|\+/-)?\s*[-−﹣]?\s*\d+(?:[.,]\d+)?\s*(?:[a-z°%]{0,3})\s*(?:[:;]|\(|,\s*[^\W\d_]|\s[^\W\d_]|$)", clean, re.I)
        if lead and len(nums) > 2:          # "2,5: in the PDF the cell is merged…": the number comes first, the rest explains
            nums = _numbers(lead.group(0))
        if len(nums) == 1:
            return _fmt(nums[0]), None
        if len(nums) == 2:                          # a range, e.g. "-135 135" or "±150"
            return _fmt(min(nums) if field == "min" else max(nums)), None
        if len(nums) > 2:
            return None, "The answer contains several numbers: write only the " + ("minimum." if field == "min" else "maximum.")
        if YES.match(a):
            asked = _proposed_numbers(question)
            if asked:
                return _fmt(min(asked) if field == "min" else max(asked)), None
            return None, "A yes is not enough here: the question does not propose a single value. Write the number of the " + (
                "minimum" if field == "min" else "maximum") + ", or I don't know."
        if NO.match(a):
            if not _proposed_numbers(question):  # "Do you know the limits? If not, I leave them empty": "no" = I don't know
                return "I don't know", None
            return None, "Write the number of the " + ("minimum" if field == "min" else "maximum") + ", or I don't know."
        return None, "I cannot find a number in the answer: write the " + ("minimum" if field == "min" else "maximum") + ", or I don't know."
    return a, None


# ---------------------------------------------------------------- collections of documents

def _safe(name):
    """A name made safe for a folder or file name: characters outside letters, digits, '.', '_', '(', ')',
    '-' and space become '_'.
    """
    return re.sub(r"[^A-Za-z0-9._() -]+", "_", str(name)).strip(" ._") or "documents"


def folder_of(name):
    """The folder of a collection: manuals/ for the fixed collection of the thesis documents,
    documents/<name> for the others.
    """
    return THESIS[1] if name == THESIS[0] else os.path.join(DOCS, _safe(name))


def _info(name, folder, fixed):
    """What the chat shows about one collection: its documents (title, file, number of pages, pages without
    text, whether the PDF is there) and the state of its index for the search.

    The embedding caches are JSON files in the same folder but have no pages, so they are skipped.
    """
    files = []
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        try:
            doc = json.load(open(path, encoding="utf-8"))
        except ValueError:
            continue
        if not isinstance(doc, dict) or "pages" not in doc:      # the embedding caches have no pages
            continue
        pdf = doc.get("file") or ""
        files.append({"title": doc.get("title"), "file": pdf, "pages": len(doc["pages"]),
                      "empty": sum(1 for p in doc["pages"] if len(p.get("text", "").strip()) < 20),
                      "pdf": bool(pdf) and os.path.exists(os.path.join(folder, pdf))})
    return {"name": name, "folder": folder, "fixed": fixed, "file": files,
            "indice": _indexing.get(folder, "ready" if fixed else "")}


def collections():
    """All the collections: first the fixed one of the thesis documents, then the folders in documents/ in
    alphabetical order.
    """
    out = [_info(THESIS[0], THESIS[1], True)]
    if os.path.isdir(DOCS):
        out += [_info(d, os.path.join(DOCS, d), False) for d in sorted(os.listdir(DOCS))
                if os.path.isdir(os.path.join(DOCS, d))]
    return out


def new_collection(name):
    """Create an empty collection (a folder in documents/) and return its safe name. The name of the thesis
    collection is reserved.
    """
    name = _safe(name)
    if name == THESIS[0]:
        raise ValueError("name reserved for the thesis documents")
    os.makedirs(os.path.join(DOCS, name), exist_ok=True)
    return name


def add_pdf(name, filename, data, title=""):
    """Saves an uploaded PDF in a collection and extracts its pages; then indexes the collection for the
    hybrid search in the background (embeddings with Ollama), so that the first build does not wait."""
    import prepare_manuals as PM
    if name == THESIS[0]:
        raise ValueError("the thesis documents cannot be changed: create a new collection")
    folder = folder_of(name)
    if not os.path.isdir(folder):
        raise ValueError(f"the collection '{name}' does not exist")
    if not data.startswith(b"%PDF"):
        raise ValueError("the file is not a PDF")
    base = _safe(os.path.splitext(os.path.basename(filename))[0])
    pdf, js = os.path.join(folder, base + ".pdf"), os.path.join(folder, base + ".json")
    with open(pdf, "wb") as f:
        f.write(data)

    def drop():          # a file the agent cannot read must not stay in the collection
        """Remove the PDF and its extracted pages, if they exist."""
        for x in (pdf, js):
            if os.path.exists(x):
                os.remove(x)
    try:
        n, empty = PM.extract(pdf, title.strip() or base, js)
    except Exception as e:  # noqa: BLE001  (pypdf raises many kinds of errors on a damaged file)
        drop()
        raise ValueError(f"the PDF cannot be read, maybe it is damaged ({type(e).__name__}: {e})")
    if n == 0 or empty == n:
        drop()
        raise ValueError("the PDF contains no text (maybe it is a scan): the agent could not read it; "
                         "a PDF with text is needed, for example passed through OCR first")
    index(folder)
    out = {"file": base + ".pdf", "pages": n, "empty": empty}
    if empty > n / 2:
        out["warning"] = f"{empty} pages out of {n} without text (images or scans): the agent cannot read them"
    return out


def index(folder, embed=None):
    """Computes in the background the embeddings of the pages of a collection (cached in the folder)."""
    def work():
        """Compute the embeddings of the pages in a separate process, with the collection as MANUALS_DIR,
        and record the outcome in _indexing (running, ready or the last line of the error).
        """
        _indexing[folder] = "running"
        env = {**os.environ, "MANUALS_DIR": os.path.abspath(folder), "SEARCH_MODE": "hybrid",
               "EMBED_MODEL": embed or os.environ.get("EMBED_MODEL", "bge-m3"), "PYTHONPATH": os.path.join(_ROOT, "common")}
        r = subprocess.run([sys.executable, "-c", "import search; search.page_vectors()"], env=env,
                           capture_output=True, text=True)
        _indexing[folder] = "ready" if r.returncode == 0 else "error: " + (r.stderr.strip().splitlines() or ["?"])[-1][:200]
    threading.Thread(target=work, daemon=True).start()


# ---------------------------------------------------------------- the build

class Stop(Exception):
    """The operator stopped the build."""


class Job:
    """One build, run in its own thread; the chat reads its events and answers its questions."""

    def __init__(self, params):
        """A new build with the parameters chosen in the chat. The id is the start time; the state starts
        as 'running'; _event is what wakes up a question waiting for the answer of the operator.
        """
        self.id = datetime.now().strftime("%Y%m%d%H%M%S")
        self.p, self.state, self.events, self.question = params, "running", [], None
        self.result, self.answer, self.error, self.seconds = None, "", "", 0
        self.differences, self.last_raw = [], ""
        self._answer, self._event, self.stop = None, threading.Event(), False
        self.started = time.time()

    def add(self, **event):
        """Add one event (a step, a question, an answer, the end) with its time to the list the chat
        reads.
        """
        event["time"] = datetime.now().strftime("%H:%M:%S")
        self.events.append(event)

    def report(self, event):          # called by the agent after every step
        """Called by the agent after every step: the step becomes an event of the chat, and if the
        operator pressed Stop the build ends here, by raising Stop.
        """
        self.add(**event)
        if self.stop:
            raise Stop()

    def ask(self, keys, field, question):
        """ask_operator of the agent: the question waits in the chat until the operator answers."""
        self.question = {"keys": keys, "field": field, "text": question}
        self.state = "waiting"
        self.add(kind="question", keys=keys, field=field, text=question)
        while True:
            self._event.clear()
            while not self._event.wait(1):
                if self.stop:
                    raise Stop()
            raw = (self._answer or "").strip()
            value, message = interpret(field, raw, question)
            if message is None:
                break
            self.add(kind="clarification", text=message, answer=raw)   # the question stays open
        self.question, self.state = None, "running"
        self.last_raw = raw
        self.add(kind="answer", text=raw or "I don't know", recorded=value)
        return value

    def give_answer(self, text):
        """The answer of the operator arrives from the chat: store it and wake up the question that is
        waiting (Job.ask).
        """
        self._answer = text
        self._event.set()

    def view(self, since=0):
        """The state of the build for the chat: the events from number 'since' on (the chat asks only for
        the new ones), the open question, the result, the differences and the time.
        """
        return {"id": self.id, "state": self.state, "device": self.p["device"], "question": self.question,
                "events": self.events[since:], "n_events": len(self.events), "result": self.result,
                "answer": self.answer, "error": self.error, "differences": self.differences,
                "seconds": round((self.seconds or time.time() - self.started), 0), "parameters": self.p}


def _keys(text):
    """Read the names of the quantities written by the operator (separated by commas or spaces). Every name
    must be a valid key (letters, digits, '_', not starting with a digit) and no name can be repeated.
    """
    keys = [k.strip() for k in re.split(r"[,\s]+", text or "") if k.strip()]
    bad = [k for k in keys if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)]
    if bad:
        raise ValueError(f"invalid quantity names: {', '.join(bad)} (only letters, digits and _)")
    if len(set(keys)) != len(keys):
        raise ValueError("a quantity is repeated")
    return keys


def check(params):
    """Validates the request of the chat before starting; returns the normalized parameters."""
    import thingsboard as C
    device = str(params.get("device") or "").strip()
    if not device:
        raise ValueError("give the device a name")
    keys = _keys(params.get("quantities") or DEFAULT_KEYS)
    limited = _keys(params.get("with_limits") or "")
    if not keys:
        raise ValueError("give at least one quantity")
    if any(k not in keys for k in limited):
        raise ValueError("the quantities with limits must be among those listed")
    try:
        margin = float(str(params.get("margin", 10)).replace(",", "."))
    except ValueError:
        raise ValueError("the margin must be a number")
    coll = params.get("collection") or THESIS[0]
    if not [f for c in collections() if c["name"] == coll for f in c["file"]]:
        raise ValueError(f"the collection '{coll}' has no documents")
    r = C.client().get("/api/tenant/devices", params={"deviceName": device})
    if r.status_code == 200 and r.text:
        raise ValueError(f"a device '{device}' already exists in ThingsBoard: choose another name")
    return {"device": device, "request": str(params.get("request") or "").strip(), "quantities": keys,
            "with_limits": limited, "margin": margin, "collection": coll,
            "model": params.get("model") or "", "backend": params.get("backend") or "ollama"}


def check_update(params):
    """Validates a request to complete or correct a DT that exists."""
    import thingsboard as C
    device = str(params.get("device") or "").strip()
    if not device:
        raise ValueError("the name of the device to update is missing")
    request = str(params.get("request") or "").strip()
    if not request:
        raise ValueError("what to change in the DT is missing")
    r = C.client().get("/api/tenant/devices", params={"deviceName": device})
    if not (r.status_code == 200 and r.text):
        raise ValueError(f"there is no device '{device}' in ThingsBoard")
    keys = _keys(params.get("quantities") or "")
    limited = _keys(params.get("with_limits") or "")
    if not keys:
        raise ValueError("give the quantities to complete or correct")
    try:
        margin = float(str(params.get("margin", 10)).replace(",", "."))
    except ValueError:
        raise ValueError("the margin must be a number")
    coll = params.get("collection") or THESIS[0]
    if not [f for c in collections() if c["name"] == coll for f in c["file"]]:
        raise ValueError(f"the collection '{coll}' has no documents")
    return {"mode": "update", "device": device, "request": request, "quantities": keys,
            "with_limits": [k for k in limited if k in keys], "margin": margin, "collection": coll,
            "model": params.get("model") or "", "backend": params.get("backend") or "ollama"}


def start(params, chat_args):
    """Start a build in its own thread and return it at once: the chat follows it by reading its events."""
    job = Job(params)
    threading.Thread(target=_run, args=(job, chat_args), daemon=True).start()
    return job


def _run(job, a):
    """The whole build, run in the thread of the job.

    Steps: prepare the options of the agent as in phase 1 (think left to the default of the model); for an
    update, export the DT as it is now and give the agent the values already given by the operator; write
    the system prompt from the request of the chat (build or update); run the agent of phase 1 with the
    documents of the chosen collection; export the DT, save it in results/chat_builds/ with the
    differences (for an update) and one line in builds.jsonl.

    If the operator pressed Stop the state becomes 'stopped' and what was already written stays in the DT;
    any other error is shown in the chat.
    """
    import export_dt
    import build_agent as F1
    p = job.p
    try:
        ns = argparse.Namespace(model=p["model"] or a.model, backend=p["backend"],
                                base_url=a.ollama_url if p["backend"] == "ollama" else a.ds4_url,
                                num_ctx=65536, max_answer_tokens=8192, think="default", margin=p["margin"],
                                max_rounds=60, max_questions=20, max_reminders=2, search_mode="hybrid")
        os.makedirs(OUT, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        tag = re.sub(r"\W+", "_", ns.model).strip("_")
        operator = ChatOperator(os.path.join(OUT, f"operator_{tag}_{stamp}.json"), job)
        keys, limited = p["quantities"], p["with_limits"]
        update = p.get("mode") == "update"
        if update:
            before = export_dt.export(p["device"])
            json.dump(before, open(os.path.join(OUT, f"prima_{tag}_{stamp}.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
            operator.rows += operator_rows_from(before)
            json.dump(operator.rows, open(operator.log, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        plain = [k for k in keys if k not in limited]
        needs = "; ".join(x for x in (f"for {', '.join(plain)} meaning and unit" if plain else "",
                                     f"for {', '.join(limited)} meaning, unit, minimum and maximum" if limited else "") if x)
        system = SYSTEM_CHAT.format(request=p["request"] or "(no description)", device=p["device"],
                                    keys=", ".join(keys), keys_source="given by the operator in the chat",
                                    needs=needs, margin=p["margin"])
        request = f"Build the DT of the device '{p['device']}' from the documents."
        if update:
            current = {k: before["quantities"].get(k, "not documented yet") for k in keys}
            system = SYSTEM_UPDATE.format(device=p["device"], request=p["request"], keys=", ".join(keys),
                                          margin=p["margin"], profile=before.get("profile") or p["device"],
                                          all_keys=", ".join(before.get("declared_keys") or []),
                                          current=json.dumps(current, ensure_ascii=False, indent=1))
            request = f"Update the DT of the device '{p['device']}': {p['request']}"
        required = {k: (["unit", "min", "max"] if k in limited else ["unit"]) for k in keys}
        env = {"MANUALS_DIR": os.path.abspath(folder_of(p["collection"])), "EMBED_MODEL": a.embed,
               "DT_AMBIGUOUS_RANGES": "1"}   # several ranges in one quote: ask the operator (chat only)
        job.add(kind="start", text=f"{ns.model}: {'updating' if update else 'building'} '{p['device']}' "
                                     f"with the documents of '{p['collection']}'")
        answer, calls, sec = asyncio.run(F1.run(ns, p["device"], operator, system=system, request=request,
                                                required=required, env_extra=env, report=job.report))
        job.answer, job.seconds = answer, round(sec)
        out = os.path.join(OUT, f"dt_{tag}_{stamp}.json")
        dt = export_dt.export(p["device"])
        json.dump(dt, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        job.result = dt
        if update:
            job.differences = differences(before, dt)
        with open(os.path.join(OUT, "builds.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "model": ns.model,
                                "backend": ns.backend, "device": p["device"], "params": p, "answer": answer,
                                "calls": calls, "operator": operator.rows, "dt_file": out, "seconds": round(sec, 1),
                                "mode": p.get("mode") or "create", "differences": job.differences},
                               ensure_ascii=False) + "\n")
        job.state = "ended"
        job.add(kind="end", text=(f"DT updated, {len(job.differences)} changes" if update else "DT built")
                                   + f" in {round(sec / 60, 1)} minutes, {len(calls)} calls")
    except BaseException as e:  # noqa: BLE001  (also SystemExit from common/thingsboard.py: the chat must show it)
        # Stop is raised inside the tasks of the MCP client, which wrap it in an ExceptionGroup (Stop
        # ended as "error: ExceptionGroup"): what counts is that the operator asked to stop
        if isinstance(e, Stop) or job.stop:
            job.state = "stopped"
            job.add(kind="end", text="work stopped by the operator; what was already written stays in the DT")
        else:
            job.state, job.error = "error", f"{type(e).__name__}: {e}"[:500]
            job.add(kind="error", text=job.error)
    finally:
        job.seconds = job.seconds or round(time.time() - job.started)


def _operator_class():
    """Make the operator class of the chat: the Operator of the building agent, with the questions sent to
    the chat.

    The class is made inside a function because build_agent is imported only when a build starts, so the
    chat server can start without it.
    """
    import build_agent as F1

    class _ChatOperator(F1.Operator):
        def __init__(self, log, job):
            """Every answer comes from the chat, through the job."""
            super().__init__(log)
            self.job = job

        def interactive(self, keys, field, question):
            """Ask the question in the chat and wait; keep what the operator wrote (the raw text)
            next to the value read from it.
            """
            value = self.job.ask(keys, field, question)
            self._raw[field] = self.job.last_raw
            return value

        def ask(self, keys, field, question):
            """As in phase 1; the log also keeps what the operator wrote (answer_raw) next to the value."""
            self._raw, n = {}, len(self.rows)
            out = super().ask(keys, field, question)
            for row in self.rows[n:]:
                row["answer_raw"] = self._raw.get(row["field"], row["answer"])
            json.dump(self.rows, open(self.log, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            return out
    return _ChatOperator


def ChatOperator(log, job):  # noqa: N802  (class made on first use: build_agent is imported only when building)
    """Create the operator of the chat for one job (see _operator_class)."""
    return _operator_class()(log, job)
