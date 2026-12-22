"""Shared helpers for the documents of the device and for the operator's answers.

- load_documents(): all the pages of the documents in manuals/ (one JSON per document, made by
  prepare_manuals.py), each tagged with its title.
- cited_pages(source): the pages a source string points to, e.g.
  "Dobot Magician User Manual V1.2.4, p. 17 (PDF 14)".
- value_on_page(field, value, text): whether a unit or a limit appears in a text.
- quotes_on_pages(evidence, pages): which pieces of a quote copied by the LLM are really on the pages.
- operator_answers(key): what the operator answered about a quantity (written by the agent's
  ask_operator tool to the file OPERATOR_FILE).

dt_builder_mcp.py uses them to accept a unit or a limit only if it is on the cited page or was given
by the operator.
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import glob
import json
import os
import re

FOLDER = os.environ.get("MANUALS_DIR", "manuals")
OPERATOR_FILE = os.environ.get("OPERATOR_FILE", os.path.join("results", "operator_session.json"))


def load_documents(folder=FOLDER):
    """Read all the documents extracted in folder (one JSON file per PDF, made by prepare_manuals.py) and
    return their pages as one list.

    Each page keeps the title of its document. Files that are not valid JSON, or do not have pages, are
    skipped, and so are almost empty pages (fewer than 20 characters, usually images).
    """
    pages = []
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        try:
            doc = json.load(open(path, encoding="utf-8"))
        except ValueError:
            continue
        if not isinstance(doc, dict) or "pages" not in doc:
            continue
        for p in doc["pages"]:
            if len(p["text"].strip()) >= 20:
                pages.append({**p, "title": doc["title"]})
    return pages


def _page_numbers(text):
    """Page numbers in a piece of citation: "p. 23", "pp. 15-16", "p. 20-21, 23", "pp. 16 e 17"."""
    printed, pdf = set(), set()
    for m in re.finditer(r"(pp?\.|pag(?:ine|ina|\.)?|pages?)\s*((?:\d+\s*(?:[-–]\s*\d+)?\s*(?:,|e|and|&)?\s*)+)",
                         text, flags=re.I):
        for a, b in re.findall(r"(\d+)(?:\s*[-–]\s*(\d+))?", m.group(2)):
            printed.update(range(int(a), int(b or a) + 1))
    for m in re.finditer(r"PDF\s*((?:\d+\s*(?:[-–]\s*\d+)?\s*(?:,|e|and|&)?\s*)+)", text, flags=re.I):
        for a, b in re.findall(r"(\d+)(?:\s*[-–]\s*(\d+))?", m.group(1)):
            pdf.update(range(int(a), int(b or a) + 1))
    return printed, pdf


def cited_pages(source, pages):
    """Pages a source string points to. The source can cite several documents, e.g.
    "User Guide V1.5.1, p. 20-21, 23; User Manual V1.2.4, p. 17": each document title is followed by its
    own pages (printed numbers, or "PDF n"), up to the next title."""
    low = source.lower()
    titles = sorted({p["title"] for p in pages}, key=len, reverse=True)
    found = []  # (start, end, title), longest titles first so that a title inside another is not counted
    for t in titles:
        for m in re.finditer(re.escape(t.lower()), low):
            if not any(a <= m.start() < b for a, b, _ in found):
                found.append((m.start(), m.end(), t))
    found.sort()
    out = []
    for i, (a, b, t) in enumerate(found):
        segment = source[b: found[i + 1][0] if i + 1 < len(found) else len(source)]
        printed, pdf = _page_numbers(segment)
        out += [p for p in pages if p["title"] == t and (p["page"] in printed or p["pdf"] in pdf)]
    return out


def describe_pages(found):
    """'User Guide V1.5.1 p. 20, 21, 23' for the error messages."""
    by = {}
    for p in found:
        by.setdefault(p["title"], []).append(str(p["page"] if p["page"] is not None else f"PDF {p['pdf']}"))
    return "; ".join(f"{t} p. {', '.join(v)}" for t, v in by.items()) or "none"


UNIT_WORDS = {"°": ("°", "degree", "deg"), "deg": ("°", "degree", "deg"), "mm": ("mm", "millimet"),
              "rad": ("rad",), "s": ("second",), "%": ("%",)}


def _num(v):
    """Turn a value into a float, or return None if it is not a number (for example a unit like '°')."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _unit_pattern(w):
    """A unit word is found only as a word of its own ("v" not inside "valve"); the long words are prefixes
    ("degree" also finds "degrees"). Symbols ("°", "%") are found anywhere. Before, "m" or "v" matched any
    letter m or v of the quote; not followed by a digit either ("V1.2.4", "M1H")."""
    if not any(c.isalpha() for c in w):
        return re.escape(w)
    if w.isalpha() and len(w) >= 5:
        return rf"(?<![a-z]){re.escape(w)}"
    return rf"(?<![a-z]){re.escape(w)}(?![a-z0-9])"   # not the v of "V1.2.4" or the m of "M1H"; "320mm" is mm


def _sign(t, i):
    """What stands before the number at position i of a normalized text: 'pm' (± 150, +/- 150), 'neg' (a minus
    glued to the number after a space or the start: "J3 -10°"), 'sep' (a dash between two values of a range:
    "0°-85°", "-90°-90°"), otherwise 'pos'."""
    k = i - 1
    while k >= 0 and t[k] == " ":
        k -= 1
    if k >= 0 and t[k] == "\u00b1" or t[max(0, k - 2):k + 1] == "+/-":
        return "pm"
    if i >= 1 and t[i - 1] == "-":
        return "neg" if i < 2 or t[i - 2] in " ([:/,;=" else "sep"
    return "pos"


def value_on_page(field, value, text):
    """Whether a unit or a limit is written in a text (a quote copied by the LLM)."""
    if field == "unit":
        u = str(value).strip().lower()
        words = UNIT_WORDS.get(u, (u,))
        low = normalize(text)
        return any(re.search(_unit_pattern(w), low) for w in words)
    n = _num(value)
    if n is None:
        return False
    t = normalize(text)
    a = abs(n)
    if float(a).is_integer():
        core, tail = str(int(a)), r"(?:[.,]0+)?"       # 85 is also "85.0" or "85,0"
    else:
        core, tail = str(a), r"0*"                     # 2.5 is also "2.50"
    # Festo catalogues: decimal comma ("1,8 ... 8 bar"). The number must end there ("2" is not the
    # 2 of "2,5" or "2.5"), and its sign must agree (-85 is not in "0°-85°", 10 is not in "J3 -10° 90°")
    alt = "|".join(re.escape(x) for x in {core, core.replace(".", ",")})
    signs = {_sign(t, m.start()) for m in re.finditer(rf"(?<![\d.,])(?:{alt}){tail}(?![\d]|[.,]\d)", t)}
    if not signs:
        return False
    if n < 0:
        return bool(signs & {"neg", "pm"})
    if n > 0:
        return bool(signs & {"pos", "sep", "pm"})
    return True


_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d"), "-")


def normalize(text):
    """For comparing a quote with a page: lowercase, one kind of dash and degree sign, single spaces."""
    t = text.translate(_DASHES).replace("\u00ba", "\u00b0").replace("\u2026", "...").lower()
    return re.sub(r"\s+", " ", t).strip()


def split_quotes(evidence):
    """The pieces of an evidence string: separated by " | ", or by "..." / the ellipsis character used to skip
    text. "..." between two numbers is a range ("1,8 ... 8 bar", Festo), not a cut, and is kept."""
    s, out, last = evidence or "", [], 0
    for m in re.finditer(r"\s*\|\s*|\s*(?:\.\.\.|\u2026)\s*", s):
        if "|" not in m.group(0) and s[:m.start()].rstrip()[-1:].isdigit() and \
                re.match(r"[-+\u2212\ufe63]?\d", s[m.end():].lstrip()):
            continue
        out.append(s[last:m.start()])
        last = m.end()
    out.append(s[last:])
    strip = " \"'\u201c\u201d\u00ab\u00bb"
    return [q.strip(strip) for q in out if q.strip(strip)]


def too_short(quote):
    """A piece with no words and at most one number ("85°", "8") says nothing about what the value is: any page
    with that number would contain it."""
    t = normalize(quote)
    return not re.search(r"[a-z]", t) and len(re.findall(r"\d+(?:[.,]\d+)?", t)) <= 1


def quotes_on_pages(evidence, found):
    """(quotes found verbatim on one of the pages, quotes not found). Comparison after normalize()."""
    texts = [normalize(p["text"]) for p in found]
    ok, missing = [], []
    for q in split_quotes(evidence):
        (ok if not too_short(q) and any(normalize(q) in t for t in texts) else missing).append(q)
    return ok, missing


def operator_answers(key, path=OPERATOR_FILE):
    """{field: value} for the quantity `key`, from the answers the operator gave in this session."""
    try:
        rows = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {r["field"]: r["value"] for r in rows if r.get("key") == key and r.get("value") not in (None, "")}


def same_value(a, b):
    """True if two values are the same: compared as numbers when both are numbers (so 90 and '90.0' are
    equal), otherwise as text without spaces and capitals.
    """
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return abs(na - nb) < 1e-9
    return str(a).strip().lower() == str(b).strip().lower()
