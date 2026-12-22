"""MCP server that lets the LLM search the documents of the device and read their pages (to build the DT and to answer).

The retrieval is in search.py: lexical search (BM25) or hybrid search (BM25 + embeddings of bge-m3 with
Ollama, the best pages of the two taken in turn), chosen with SEARCH_MODE=bm25 / SEARCH_MODE=hybrid. Every result carries the
title of the document and the page, so that the LLM can cite the source of each value it writes.

    python mcp_servers/documents_mcp.py          (MCP server over stdio; MANUALS_DIR=<folder> to change folder)
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import re

from mcp.server.mcpserver import MCPServer

import search as R

MAX_CHARS = 3500   # per page returned, to keep the context of a small model under control

mcp = MCPServer("manual-search")
_pages = R.pages
_cite = R.cite


def _show(p):
    """Format one page for the model: a first line with the source to cite, then the text of the page with
    the spaces tidied up, cut at MAX_CHARS characters ('[...]' shows that it was cut).
    """
    text = re.sub(r"[ \t]+", " ", p["text"]).strip()
    cut = " [...]" if len(text) > MAX_CHARS else ""
    return f"[Source: {_cite(p)}]\n{text[:MAX_CHARS]}{cut}"


@mcp.tool()
def list_documents() -> str:
    """List the documents of the device that can be searched, with their number of pages."""
    count = {}
    for p in _pages:
        count[p["title"]] = count.get(p["title"], 0) + 1
    return "\n".join(f"- {t}: {n} pages with text" for t, n in count.items()) or "No document."


@mcp.tool()
def search_manual(query: str, k: int = 3) -> str:
    """Search all the documents of the device and return the k most relevant pages (1-5), each with its
    source (document title and page) to cite. Use short English queries with the words the documents
    would use, e.g. "rotation range Joint4" or "coordinate system X Y Z". Different documents may give
    different values: compare them."""
    k = max(1, min(int(k), 5))
    try:
        hits = R.search(query, k)
    except Exception as e:  # noqa: BLE001  (embedding model not reachable)
        return f"ERROR of the search: {e}"
    if not hits:
        return "No page found: try again with other words."
    return "\n\n".join(_show(_pages[i]) for i in hits)


@mcp.tool()
def read_page(page: int, document: str = "") -> str:
    """Read one page by the number printed at the bottom of the page. With several documents, give
    (part of) the document title, as it appears in the source of a search result."""
    hits = [p for p in _pages if p["page"] == page and document.lower() in p["title"].lower()]
    if not hits:
        return f"Page {page} does not exist or has no text."
    if len({p["title"] for p in hits}) > 1:
        return "Several documents have this page: give the document. " + "; ".join(sorted({p["title"] for p in hits}))
    return _show(hits[0])


if __name__ == "__main__":
    mcp.run()
