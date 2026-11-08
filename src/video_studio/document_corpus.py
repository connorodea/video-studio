"""In-memory document passages with page and character-offset provenance.

This module accepts already-extracted text only. It does not parse uploads,
provide durable storage, or connect the passages to video generation.
"""

import logging
import re
import uuid
from dataclasses import dataclass

MAX_PAGES = 500
MAX_PAGE_CHARS = 100_000
MAX_TOTAL_CHARS = 1_000_000
_WORD = re.compile(r"\w+", re.UNICODE)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Passage:
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    page: int
    start: int
    end: int
    text: str


def chunk_pages(
    tenant_id: uuid.UUID, document_id: uuid.UUID, pages: list[str], *, chunk_size: int = 1200
) -> tuple[Passage, ...]:
    """Split extracted pages into exact, non-overlapping source spans."""
    if not isinstance(tenant_id, uuid.UUID) or not isinstance(document_id, uuid.UUID):
        raise ValueError("tenant and document IDs must be UUIDs")
    if type(chunk_size) is not int or not 100 <= chunk_size <= 4000:
        raise ValueError("chunk size must be between 100 and 4000")
    if not isinstance(pages, list) or len(pages) > MAX_PAGES:
        raise ValueError("too many pages")
    if any(not isinstance(page, str) or len(page) > MAX_PAGE_CHARS for page in pages):
        raise ValueError("invalid or oversized page")
    if sum(map(len, pages)) > MAX_TOTAL_CHARS:
        raise ValueError("document text is too large")
    chunks = []
    for number, page in enumerate(pages, 1):
        start = 0
        while start < len(page):
            end = min(start + chunk_size, len(page))
            if end < len(page):
                boundary = page.rfind("\n", start + chunk_size // 2, end)
                if boundary < 0:
                    boundary = page.rfind(" ", start + chunk_size // 2, end)
                if boundary >= 0:
                    end = boundary + 1
            text = page[start:end]
            if text.strip():
                chunks.append(Passage(tenant_id, document_id, number, start, end, text))
            start = end
    logger.info("Document passage preparation completed: pages=%d passages=%d", len(pages), len(chunks))
    return tuple(chunks)


def search_passages(
    tenant_id: uuid.UUID, passages: tuple[Passage, ...], query: str, *, limit: int = 5
) -> tuple[Passage, ...]:
    """Find lexical matches in the caller's tenant only; no semantic ranking."""
    if not isinstance(tenant_id, uuid.UUID) or not isinstance(query, str) or len(query) > 1000:
        raise ValueError("invalid query")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("invalid limit")
    terms = set(_WORD.findall(query.casefold()))
    if not terms:
        return ()
    scored = []
    for index, passage in enumerate(passages):
        if passage.tenant_id != tenant_id:
            continue
        score = len(terms & set(_WORD.findall(passage.text.casefold())))
        if score:
            scored.append((-score, index, passage))
    scored.sort(key=lambda entry: (entry[0], entry[1]))
    results = tuple(entry[2] for entry in scored[:limit])
    logger.info("Document passage search completed: matches=%d", len(results))
    return results
