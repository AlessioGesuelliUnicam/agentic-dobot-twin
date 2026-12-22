"""Retrieval over the pages of the documents in manuals/, used by documents_mcp.py.

Two modes, chosen with the environment variable SEARCH_MODE:
  - "bm25" (default): lexical search, BM25 over the words of each page. Fast and exact, but it finds a
    page only if the query uses the same words: "joint 1 range" does not find "Motion range Base".
  - "semantic": embedding model run by Ollama (EMBED_MODEL, default bge-m3), one vector per
    piece of page (EMBED_CHUNK characters, default 500, overlapping by 100); a page counts as much as its best piece.
  - "hybrid": the best pages of the two searches taken in turn, semantic first, without repeats.
  - "hybrid_rrf": first version of the hybrid, Reciprocal Rank Fusion (sum of 1 / (60 + rank)); kept
    for comparison: in our test it pushed the best semantic page out of the first results.

The embeddings are computed once and kept in manuals/embedding_<model>_c<CHUNK>.json.
"""
import os as _os, sys as _sys  # kit_dobot is split in folders: every folder must be importable
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path[:0] = [_os.path.join(_ROOT, _d) for _d in ("common", "mcp_servers", "building", "reading", "chat", "bridge")]
import hashlib
import json
import math
import os
import re
from collections import Counter

import httpx

from documents import FOLDER, load_documents

MODE = os.environ.get("SEARCH_MODE", "bm25")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "bge-m3")   # the model of all the final runs (was nomic-embed-text)
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
RRF_K = 60
CHUNK, OVERLAP = int(os.environ.get("EMBED_CHUNK", "500")), 100   # pieces of a page for the embeddings (characters)
# nomic-embed-text wants these prefixes to tell documents from queries; other models ignore them
DOC_PREFIX, QUERY_PREFIX = ("search_document: ", "search_query: ") if "nomic" in EMBED_MODEL else ("", "")
STOP = set("the a an of to and or in on for is are be by with as at this that it its from into if then "
           "will can you your please click".split())

pages = load_documents()


def _tok(text):
    """Split a text into lowercase words and numbers for BM25, dropping the common words that do not help a
    search (STOP: 'the', 'of', ...).
    """
    return [t for t in re.findall(r"[a-z]+|\d+", text.lower()) if t not in STOP]


_tf = [Counter(_tok(p["text"])) for p in pages]
_len = [sum(c.values()) for c in _tf]
_avg = sum(_len) / max(len(_len), 1)
_df = Counter(t for c in _tf for t in c)


def bm25(query, k):
    """Indexes of the k best pages for BM25 (only pages that share at least one word with the query)."""
    q = _tok(query)
    n = len(pages)
    scores = []
    for i, tf in enumerate(_tf):
        s = 0.0
        for t in q:
            if t in tf:
                idf = math.log(1 + (n - _df[t] + 0.5) / (_df[t] + 0.5))
                s += idf * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * _len[i] / _avg))
        scores.append((s, i))
    return [i for s, i in sorted(scores, reverse=True)[:k] if s > 0]


_http = httpx.Client(trust_env=False, timeout=600)
_vectors = None


def _embed(texts):
    """Ask Ollama the embeddings of a list of texts with the embedding model (bge-m3 by default): one vector
    of numbers per text, so that texts with a similar meaning have similar vectors.
    """
    r = _http.post(f"{OLLAMA_URL}/api/embed", json={"model": EMBED_MODEL, "input": texts})
    if r.status_code >= 400:
        raise RuntimeError(f"Ollama answered {r.status_code} for the embeddings ({EMBED_MODEL}): {r.text[:300]}")
    return r.json()["embeddings"]


def _norm(v):
    """Scale a vector to length 1. After that, the similarity of two vectors is simply the sum of the
    products of their values (the cosine).
    """
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _chunks(text):
    """Pieces of a page for the embeddings: windows of CHUNK characters overlapping by OVERLAP. A page
    often mixes topics (e.g. motion modes and the table of technical parameters): one vector for the
    whole page blurs them, a vector per piece keeps the table findable."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= CHUNK:
        return [text]
    return [text[i:i + CHUNK] for i in range(0, max(len(text) - OVERLAP, 1), CHUNK - OVERLAP)]


def page_vectors():
    """For every page, the normalized embeddings of its pieces, from the cache file or computed with Ollama."""
    global _vectors
    if _vectors is not None:
        return _vectors
    path = os.path.join(FOLDER, f"embedding_{re.sub(r'[^A-Za-z0-9]+', '_', EMBED_MODEL)}_c{CHUNK}.json")
    try:
        cache = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    items = [(i, p["title"] + "\n" + c) for i, p in enumerate(pages) for c in _chunks(p["text"])]
    keys = [hashlib.sha1(t.encode()).hexdigest() for _, t in items]
    todo = [j for j, h in enumerate(keys) if h not in cache]
    for start in range(0, len(todo), 16):
        batch = todo[start:start + 16]
        for j, v in zip(batch, _embed([DOC_PREFIX + items[j][1] for j in batch])):
            cache[keys[j]] = v
    if todo:
        json.dump(cache, open(path, "w", encoding="utf-8"))
    _vectors = [[] for _ in pages]
    for (i, _), h in zip(items, keys):
        _vectors[i].append(_norm(cache[h]))
    return _vectors


def semantic(query, k):
    """Pages ranked by their best piece (cosine similarity with the query)."""
    vecs = page_vectors()
    q = _norm(_embed([QUERY_PREFIX + query])[0])
    scores = sorted(((max(sum(a * b for a, b in zip(q, v)) for v in vs), i) for i, vs in enumerate(vecs) if vs),
                    reverse=True)
    return [i for s, i in scores[:k]]


def hybrid(query, k):
    """The best pages of the two searches taken in turn (semantic first), without repeats. Unlike
    Reciprocal Rank Fusion, which rewards pages found by both and pushed the best semantic page out of
    the first 3 in our test, this keeps the top page of each search in the first results."""
    sem, lex = semantic(query, k), bm25(query, k)
    out = []
    for pair in zip(sem + [None] * k, lex + [None] * k):
        for i in pair:
            if i is not None and i not in out:
                out.append(i)
    return out[:k]


def hybrid_rrf(query, k, depth=50):
    """Reciprocal Rank Fusion of BM25 and semantic search (first version, kept for comparison)."""
    fused = Counter()
    for ranking in (bm25(query, depth), semantic(query, depth)):
        for rank, i in enumerate(ranking, start=1):
            fused[i] += 1.0 / (RRF_K + rank)
    return [i for i, s in fused.most_common(k)]


def search(query, k, mode=None):
    """Search the documents with the chosen method and return the best k pages: bm25 (words), semantic
    (embeddings), hybrid (the two lists taken in turn, the default) or hybrid_rrf (reciprocal rank fusion,
    kept only for comparison). The old Italian names of the methods are still accepted.
    """
    mode = mode or MODE
    if mode == "bm25":
        return bm25(query, k)
    if mode == "semantic":
        return semantic(query, k)
    if mode == "hybrid":
        return hybrid(query, k)
    if mode == "hybrid_rrf":
        return hybrid_rrf(query, k)
    raise ValueError(f"unknown SEARCH_MODE: {mode} (bm25, hybrid or semantic)")


def cite(p):
    """Write the citation of a page as the tools give it, for example 'Dobot Magician User Guide V1.5.1, p.
    23 (PDF 28)': the page printed on the document, and the position in the PDF.
    """
    printed = f"p. {p['page']}" if p["page"] is not None else "unnumbered page"
    return f"{p['title']}, {printed} (PDF {p['pdf']})"
