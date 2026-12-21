"""Bounded, local retrieval for inventory answers and document follow-ups."""
from __future__ import annotations

from time import perf_counter

from app.ai.rag.deadline import reads
from app.ai.rag.library import recheck_hits
from app.ai.rag import focus
from app.core.security import UserContext


def lookup(search, query: str, user: UserContext, pinned: tuple[str, ...], deadline: float | None,
           *, supplement: bool = False, manual: bool = False) -> dict:
    start = perf_counter()
    section = focus.topic(query) if manual else None
    expanded = f"{section.topic} {section.headings} {query}" if section else query
    try:
        result = reads.call(lambda: search(expanded, user, top_k=10 if section else 4), deadline)
    except (TimeoutError, ConnectionError, FileNotFoundError):
        return {"found": False, "hits": [], "rag_backend": "unavailable", "unavailable": True,
                "elapsed_ms": round((perf_counter() - start) * 1000)}
    hits = result["hits"]
    unresolved = False
    if pinned:
        hits = [h for h in hits if h["chunk_id"].partition("#")[0] in pinned]
        # A follow-up must establish its original sources first. An empty optional
        # second search says nothing about the validity of the first search.
        unresolved = not supplement and not set(pinned).issubset(h["chunk_id"].partition("#")[0] for h in hits)
    if section:
        hits = focus.rank(hits, section)
    if manual:
        hits = focus.require_subject(query, hits)
    degraded = bool(result["rag_backend"] == "fallback" or result.get("partial_fallback"))
    return {**result, "found": bool(hits), "hits": [{**h, "degraded": degraded} for h in hits],
            "elapsed_ms": round((perf_counter() - start) * 1000),
            "stale": bool(result.get("stale") or unresolved)}


def revalidate(result: dict, user: UserContext, *, joint: bool = False, deadline: float | None = None) -> dict:
    try:
        if any(h.get("document_version") or (joint and h["chunk_id"].startswith("kb_")) for h in result["hits"]):
            result = reads.call(lambda: recheck_hits(result, user), deadline)
    except (TimeoutError, ConnectionError, FileNotFoundError):
        return {**result, "hits": [], "found": False, "unavailable": True}
    if result.get("stale"):
        # No substitution with a different manual or a new version on this turn.
        return {**result, "hits": [], "found": False}
    return result


def merge_hits(first: dict, extra: dict) -> dict:
    # Managed chunk IDs already contain the immutable version key.
    hits = {h["chunk_id"]: h for h in first["hits"]}
    for h in extra["hits"]:
        hits.setdefault(h["chunk_id"], h)
    return {**first, "hits": list(hits.values()), "found": bool(hits),
            "stale": first.get("stale") or extra.get("stale"),
            "supplement_unavailable": extra.get("unavailable", False),
            "partial_fallback": bool(first.get("partial_fallback") or extra.get("partial_fallback")
                                     or extra["rag_backend"] == "fallback")}
