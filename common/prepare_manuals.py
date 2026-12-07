"""Extracts the text of a document page by page, for the search tool of documents_mcp.py.

Keeps for every page both the PDF page number and the number printed at the bottom of the page,
so that every value the LLM takes from a document can be cited with its page. One JSON file per
document in manuals/: the search tool reads all of them.

    pip install pypdf
    python common/prepare_manuals.py manuals/Dobot-Magician-User-Manual-V1.2.4.pdf --title "Dobot Magician User Manual V1.2.4"
    -> manuals/Dobot-Magician-User-Manual-V1.2.4.json
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "experiments", "chat", "bridge")]
import argparse
import json
import os
import re

from pypdf import PdfReader


def printed_number(text):
    """The page number printed in the footer: the last line made only of digits, if any."""
    for line in reversed([l.strip() for l in text.splitlines() if l.strip()]):
        if re.fullmatch(r"\d{1,4}", line):
            return int(line)
    return None


def numbering_reliable(pages):
    """True if the printed numbers found follow the PDF pages with one fixed offset (most of them) and are found
    on enough pages: so it is for the five Dobot documents (99-100% with one offset)."""
    found = [(x["pdf"], x["page"]) for x in pages if x["page"] is not None]
    if not found or len(found) < 0.3 * len(pages):
        return False
    offsets = {}
    for a, b in found:
        offsets[b - a] = offsets.get(b - a, 0) + 1
    return max(offsets.values()) >= 0.6 * len(found)


def extract(pdf, title, out):
    """Writes `out` (the pages of `pdf` with their numbers) and returns (pages, nearly empty pages).
    Also used by the operator chat when a document is uploaded."""
    pages = []
    for i, page in enumerate(PdfReader(pdf).pages, start=1):
        text = page.extract_text() or ""
        pages.append({"pdf": i, "page": printed_number(text), "text": text})
    if not numbering_reliable(pages):
        # 24 Nov, Festo catalogues: the footer is "7/C0232", not a line with the number alone, and the digit-only
        # lines found are table cells; the wrong numbers made right quotes fail. Then the page is the PDF page.
        for x in pages:
            x["page"] = x["pdf"]
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"title": title, "file": os.path.basename(pdf), "pages": pages}, f, ensure_ascii=False)
    return len(pages), sum(1 for x in pages if len(x["text"].strip()) < 20)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("pdf")
    p.add_argument("--title", required=True)
    p.add_argument("--out", help="default: manuals/<name of the PDF>.json")
    a = p.parse_args()
    a.out = a.out or os.path.join("manuals", os.path.splitext(os.path.basename(a.pdf))[0] + ".json")
    n, empty = extract(a.pdf, a.title, a.out)
    print(f"Written {a.out}: {n} pages, {empty} almost empty (images?).")


if __name__ == "__main__":
    main()
