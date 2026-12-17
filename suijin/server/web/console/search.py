"""console_api · search — moved out of the one file, unchanged.

The shared core, the module state and the re-exports stay in the facade
(console_api.py); this module reads them through ``_facade`` so the state
has ONE home and tests keep ONE override point.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException  # noqa: E402,F401
from fastapi.responses import JSONResponse  # noqa: E402,F401

import suijin.server.web.console_api as _facade  # the shared core + state

router = APIRouter()  # this domain's routes; assembled into the console router

def _search_journal_texts(session: str) -> tuple[list[str], bool]:
    """The chat's message texts, newest last, read tail-first within a byte cap — the newest
    records are the ones recency ordering promises. The flag says whether the cap cut real
    history (the frontend then says the search covered recent history only)."""
    path = _facade._eng_dir(session) / "events.jsonl"
    if not path.exists():
        return [], False
    records = _facade._journal_tail(path, _facade._SEARCH_JOURNAL_BYTES)
    texts = [
        str(r.get("content") or "")
        for r in records
        if r.get("kind") in ("user.message", "assistant.message", "assistant.reasoning")
    ]
    return [t for t in texts if t.strip()], path.stat().st_size > _facade._SEARCH_JOURNAL_BYTES

def _search_snippet(text: str, term: str, width: int = _facade._SEARCH_SNIPPET_CHARS) -> tuple[str, int, int] | None:
    """A bounded window around the term's first occurrence, with the match's offsets
    INSIDE the returned snippet (offsets, never HTML)."""
    idx = text.lower().find(term.lower())
    if idx < 0:
        return None
    start = max(0, min(idx - 60, max(0, len(text) - width)))
    end = min(len(text), start + width)
    snippet = text[start:end]
    match_start = idx - start
    return snippet, match_start, match_start + len(term)

def console_search(q: str = "", limit: int = 30, offset: int = 0) -> dict:
    """CHAT SEARCH (operator 2026-12-13): the palette's chat search over the journals.

    A chat matches when EVERY term appears in its title or its journal's message text
    (case-insensitive). Results order by recency; a hit carries a bounded snippet from the
    newest matching record with matchStart/matchEnd offsets into `preview`. A BLANK query
    is the palette's recent page (its Recent group polls this endpoint while open): a
    bounded, clean, recency listing — never a crash."""
    limit = max(1, min(int(limit or 30), _facade._SEARCH_LIMIT_CAP))
    offset = max(0, int(offset or 0))
    terms = [t.lower() for t in str(q or "").split() if t.strip()]
    sessions = sorted(
        _facade.sessions_list().get("sessions") or [],
        key=lambda s: str(s.get("updatedAt") or ""),
        reverse=True,
    )
    results: list[dict] = []
    has_more = False
    truncated = False
    skip = offset
    for session in sessions:
        if has_more:
            truncated = True
            break
        sid = str(session.get("id") or "")
        title = str(session.get("title") or "")
        texts, capped = _facade._search_journal_texts(sid)
        if capped:
            truncated = True
        if not terms:
            # THE RECENT PAGE: no query, no scanning — recency alone, clean and bounded.
            hit = {
                "id": sid, "title": title, "preview": "", "updatedAt": session.get("updatedAt"),
                "archived": False, "source": "live", "matchStart": None, "matchEnd": None,
                "kind": session.get("kind"),
            }
        else:
            lowered_title = title.lower()
            if not all(term in lowered_title or any(term in text.lower() for text in texts) for term in terms):
                continue
            # THE SNIPPET: the newest record carrying the FIRST term.
            hit = {
                "id": sid, "title": title, "preview": "", "updatedAt": session.get("updatedAt"),
                "archived": False, "source": "live", "matchStart": None, "matchEnd": None,
                "kind": session.get("kind"),
            }
            for text in reversed(texts):
                piece = _facade._search_snippet(text, terms[0])
                if piece is not None:
                    hit["preview"], hit["matchStart"], hit["matchEnd"] = piece
                    break
        if skip > 0:
            skip -= 1
            continue
        if len(results) >= limit:
            has_more = True
            continue
        results.append(hit)
    return {
        "results": results,
        "hasMore": has_more,
        "nextOffset": offset + len(results) if has_more else None,
        "truncated": truncated,
        "limit": limit,
    }

@router.get("/api/console/search")
def console_search_route(q: str = "", limit: int = 30, offset: int = 0):
    return _facade.console_search(q=q, limit=limit, offset=offset)


__all__ = ['_search_journal_texts', '_search_snippet', 'console_search', 'console_search_route']
