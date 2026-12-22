"""Extracts the text of a document page by page, for the search tool of documents_mcp.py.

Keeps for every page both the PDF page number and the number printed at the bottom of the page,
so that every value the LLM takes from a document can be cited with its page. One JSON file per
document in manuals/: the search tool reads all of them.

    python common/prepare_manuals.py            # every PDF in manuals/ (the five Dobot documents get their titles)
    python common/prepare_manuals.py manuals/Dobot-Magician-User-Manual-V1.2.4.pdf --title "Dobot Magician User Manual V1.2.4"
    -> manuals/Dobot-Magician-User-Manual-V1.2.4.json
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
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
        # Festo catalogues: the footer is "7/C0232", not a line with the number alone, and the digit-only
        # lines found are table cells; the wrong numbers made right quotes fail. Then the page is the PDF page.
        for x in pages:
            x["page"] = x["pdf"]
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"title": title, "file": os.path.basename(pdf), "pages": pages}, f, ensure_ascii=False)
    return len(pages), sum(1 for x in pages if len(x["text"].strip()) < 20)


# titles of the five Dobot documents, by the name of the file on the Dobot website (lower case)
TITLES = {
    "dobot-magician-user-guidev1.5.1.pdf": "Dobot Magician User Guide V1.5.1",
    "dobot-magician-user-manual-v1.2.4.pdf": "Dobot Magician User Manual V1.2.4",
    "dobot-magician-alarm-description.pdf": "Dobot Magician ALARM Description V1.0.1",
    "dobot-magician-api-description.pdf": "Dobot Magician API Description V1.2.2",
    "dobot-communication-protocol-v1.1.5.pdf": "Dobot Magician Communication Protocol V1.1.5",
}


def title_of(pdf):
    """The title of a document: the one above for the five Dobot documents, else the name of the file."""
    name = os.path.basename(pdf)
    return TITLES.get(name.lower(), os.path.splitext(name)[0])


def main():
    """Extract the text of one PDF, or of every PDF in manuals/, into a JSON file with one entry per page,
    the format read by the document tools. Prints, for each document, how many pages were written and how
    many are almost empty.
    """
    p = argparse.ArgumentParser()
    p.add_argument("pdf", nargs="?", help="default: every PDF in manuals/")
    p.add_argument("--title", help="default: the title of the Dobot document, or the name of the file")
    p.add_argument("--out", help="default: manuals/<name of the PDF>.json")
    a = p.parse_args()
    if a.pdf is None:
        pdfs = sorted(os.path.join("manuals", f) for f in os.listdir("manuals") if f.lower().endswith(".pdf")) \
            if os.path.isdir("manuals") else []
        if not pdfs:
            raise SystemExit("No PDF in manuals/: download the five Dobot documents and put them there.")
        if a.title or a.out:
            raise SystemExit("--title and --out are for one PDF at a time.")
    else:
        pdfs = [a.pdf]
    for pdf in pdfs:
        out = a.out or os.path.join("manuals", os.path.splitext(os.path.basename(pdf))[0] + ".json")
        title = a.title or title_of(pdf)
        n, empty = extract(pdf, title, out)
        print(f"Written {out} ({title}): {n} pages, {empty} almost empty (images?).")


if __name__ == "__main__":
    main()
