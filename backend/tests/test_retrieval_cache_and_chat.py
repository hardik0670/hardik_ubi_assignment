from __future__ import annotations

import pymupdf as fitz
from conftest import FIXTURES_DIR, auth_headers, login_token

from app.services.queue_worker import drain_one_job


def _make_pdf(text: str) -> bytes:
    d = fitz.open()
    p = d.new_page()
    p.insert_text((50, 70), text)
    b = d.tobytes()
    d.close()
    return b


def test_buried_clause_retrieval_honest_not_found_and_cache_invalidation(test_client):
    ids = test_client.demo_ids
    owner_a = login_token(test_client, "owner@patelrao.demo")
    ws = ids["cedar_id"]

    # Upload 24-page agreement into Cedar
    agr_path = FIXTURES_DIR / "03_Cedar_Fulfilment" / "02_vendor_agreement_24_pages.pdf"
    up = test_client.post(
        f"/api/clients/{ws}/documents",
        files=[("files", (agr_path.name, agr_path.read_bytes(), "application/pdf"))],
        headers=auth_headers(owner_a),
    )
    assert up.status_code == 202
    doc_id = up.json()["results"][0]["document_id"]

    # While still QUEUED (before worker drains), search MUST NOT return any incomplete/staging result!
    pre = test_client.post(
        f"/api/clients/{ws}/search",
        json={"query": "delayed temperature-controlled shipment claim deadline"},
        headers=auth_headers(owner_a),
    )
    assert pre.status_code == 200
    assert pre.json()["results"] == []

    # Process agreement to READY
    while drain_one_job("test-search"):
        pass

    # Query buried mid-agreement clause (Page 13 overrides Page 1!)
    s1 = test_client.post(
        f"/api/clients/{ws}/search",
        json={"query": "What is the claim deadline for a delayed temperature-controlled shipment?"},
        headers=auth_headers(owner_a),
    )
    assert s1.status_code == 200
    body1 = s1.json()
    assert body1["cache_status"] == "MISS"
    assert len(body1["results"]) >= 1
    top_pages = [r["page_number"] for r in body1["results"][:3]]
    assert 13 in top_pages, f"Expected page 13 in top 3 citations, got {top_pages}"
    assert any("14 calendar days" in r["snippet"].lower() for r in body1["results"][:3])

    # Create chat session and ask twice -> verify MISS then HIT reuse!
    sess = test_client.post(
        f"/api/clients/{ws}/chat/sessions",
        json={"title": "Cedar test"},
        headers=auth_headers(owner_a),
    ).json()
    q = "What is the claim deadline for a delayed temperature-controlled shipment?"
    m1 = test_client.post(
        f"/api/clients/{ws}/chat/sessions/{sess['id']}/messages",
        json={"question": q},
        headers=auth_headers(owner_a),
    ).json()
    assert m1["cache_status"] == "MISS"

    m2 = test_client.post(
        f"/api/clients/{ws}/chat/sessions/{sess['id']}/messages",
        json={"question": q},
        headers=auth_headers(owner_a),
    ).json()
    assert m2["cache_status"] == "HIT"
    assert m2["cache_key"] == m1["cache_key"]

    # Bypass flag forces fresh computation
    m_bypass = test_client.post(
        f"/api/clients/{ws}/chat/sessions/{sess['id']}/messages",
        json={"question": q, "bypass_cache": True},
        headers=auth_headers(owner_a),
    ).json()
    assert m_bypass["cache_status"] == "BYPASS"

    # Honest "Not found in the indexed documents." on unsupported question
    m_nf = test_client.post(
        f"/api/clients/{ws}/chat/sessions/{sess['id']}/messages",
        json={"question": "What is the CEO personal passport number and home bank PIN?"},
        headers=auth_headers(owner_a),
    ).json()
    assert m_nf["not_found"] is True
    assert "not found" in m_nf["content"].lower()

    # Upload a brand-new document -> bumps index_version -> invalidates old cache!
    old_ver = m1["index_version"]
    extra = _make_pdf("AMENDMENT ADDENDUM\nUpdated cold-chain temperature-controlled shipment deadline is 10 days.")
    test_client.post(
        f"/api/clients/{ws}/documents",
        files=[("files", ("addendum.pdf", extra, "application/pdf"))],
        headers=auth_headers(owner_a),
    )
    while drain_one_job("test-search"):
        pass

    m3 = test_client.post(
        f"/api/clients/{ws}/chat/sessions/{sess['id']}/messages",
        json={"question": q},
        headers=auth_headers(owner_a),
    ).json()
    assert m3["cache_status"] == "MISS", "Cache MUST invalidate after new Ready document bumps index_version"
    assert m3["index_version"] > old_ver
    assert m3["cache_key"] != m1["cache_key"]

    # Verify doc_scope filter returns ONLY citations from scoped document
    s_scoped = test_client.post(
        f"/api/clients/{ws}/search",
        json={"query": "claim deadline", "document_id": doc_id},
        headers=auth_headers(owner_a),
    ).json()
    assert all(r["document_id"] == doc_id for r in s_scoped["results"])
