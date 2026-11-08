import uuid

import pytest

from video_studio.document_corpus import chunk_pages, search_passages


def test_page_offsets_preserve_exact_source_and_tenant_isolation():
    tenant, other, document = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    pages = ["First paragraph about solar energy. " * 10, "Second page: moonlight."]
    passages = chunk_pages(tenant, document, pages, chunk_size=100)
    assert all(pages[p.page - 1][p.start : p.end] == p.text for p in passages)
    assert [p.page for p in search_passages(tenant, passages, "moonlight")] == [2]
    assert search_passages(other, passages, "moonlight") == ()
    assert search_passages(tenant, passages, "absent") == ()


def test_limits_and_invalid_parameters_are_rejected():
    tenant, document = uuid.uuid4(), uuid.uuid4()
    with pytest.raises(ValueError):
        chunk_pages(tenant, document, ["x" * 100_001])
    with pytest.raises(ValueError):
        chunk_pages(tenant, document, ["text"], chunk_size=0)
    with pytest.raises(ValueError):
        search_passages(tenant, (), "x", limit=21)


def test_diagnostics_omit_document_and_query_text(caplog):
    import logging

    tenant, document = uuid.uuid4(), uuid.uuid4()
    with caplog.at_level(logging.INFO, logger="video_studio.document_corpus"):
        passages = chunk_pages(tenant, document, ["private passage about galaxies"])
        assert search_passages(tenant, passages, "galaxies")
    assert "passages=1" in caplog.text
    assert "matches=1" in caplog.text
    assert "private passage" not in caplog.text
    assert "galaxies" not in caplog.text
