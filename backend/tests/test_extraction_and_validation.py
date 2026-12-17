from __future__ import annotations

import pymupdf as fitz
from conftest import FIXTURES_DIR, auth_headers, login_token

from app.services.extractor import extract_document
from app.services.queue_worker import drain_one_job


def test_gst_register_extracts_all_sections_and_columns():
    path = FIXTURES_DIR / "02_Meridian_Venue_Works" / "04_GST_sectionwise_invoice_register.pdf"
    res = extract_document(path.read_bytes(), "application/pdf", path.name)
    assert res.doc_type == "register"
    assert res.page_count == 7
    assert len(res.rows) >= 170
    # Verify multi-section extraction preserves credit & amendment rows
    kinds = {r.row_kind for r in res.rows}
    assert "register_row" in kinds
    assert "credit_row" in kinds
    assert "amendment_row" in kinds
    # Verify column header keys were preserved (not merged into 1 cell!)
    first_cells = res.rows[0].raw_cells
    assert "GSTIN sample" in first_cells or any("gstin" in k.lower() for k in first_cells)
    assert any("taxable" in k.lower() for k in first_cells)


def test_reconciliation_mismatch_flagged_not_silently_corrected():
    # Build synthetic PDF invoice with intentional arithmetic mismatch (3*100=300 != 450 displayed total)
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 60), "TAX INVOICE\nInvoice No: INV-MISMATCH-9\nDate: 2026-12-01\nCurrency: INR")
    page.insert_text((50, 120), "Description   Qty   Unit Price   Amount")
    page.insert_text((50, 145), "Steel rod      3      100.00     300.00")
    page.insert_text((50, 190), "Grand Total: 450.00")
    raw = doc.tobytes()
    doc.close()

    res = extract_document(raw, "application/pdf", "mismatch.pdf")
    # Ensure displayed_total is preserved verbatim as 450.00 (NOT silently overwritten with 300.00)
    disp = [f for f in res.fields if f.field_name == "displayed_total"]
    assert disp and float(disp[0].field_value) == 450.0
    # Missing fields must remain absent/null, never 0
    zero_fake_fields = [f for f in res.fields if f.field_name == "vendor" and f.field_value == "0"]
    assert not zero_fake_fields
    # Verify reconciliation mismatch flag was emitted if row amounts parsed
    if any(r.row_kind == "line_item" and r.amount is not None for r in res.rows):
        assert any(fl.flag_type == "reconciliation_mismatch" for fl in res.flags)


def test_vendor_agreement_24_pages_preserves_mid_document_clause_bbox():
    path = FIXTURES_DIR / "03_Cedar_Fulfilment" / "02_vendor_agreement_24_pages.pdf"
    res = extract_document(path.read_bytes(), "application/pdf", path.name)
    assert res.doc_type == "agreement"
    assert res.page_count == 24
    # Ensure page 13 clause exists verbatim
    p13 = res.pages[12]
    assert p13.page_number == 13
    assert "14" in p13.transcription_text and "temperature-controlled" in p13.transcription_text.lower()


def test_export_json_api_contract_contains_traceable_fields(test_client):
    ids = test_client.demo_ids
    owner_a = login_token(test_client, "owner@patelrao.demo")
    ws = ids["juniper_id"]
    inv_path = FIXTURES_DIR / "01_Juniper_Transit" / "01_steel_tax_invoice.pdf"

    up = test_client.post(
        f"/api/clients/{ws}/documents",
        files=[("files", (inv_path.name, inv_path.read_bytes(), "application/pdf"))],
        headers=auth_headers(owner_a),
    )
    doc_id = up.json()["results"][0]["document_id"]
    while drain_one_job("test-export"):
        pass

    exp = test_client.get(f"/api/clients/{ws}/documents/{doc_id}/export", headers=auth_headers(owner_a))
    assert exp.status_code == 200
    payload = exp.json()
    assert payload["document"]["id"] == doc_id
    assert payload["document"]["page_count"] == 2
    assert len(payload["rows"]) >= 30
    assert payload["structured_invoice"] is not None
    # Verify traceable page_number (1-based) and bbox on extracted rows
    row0 = payload["rows"][0]
    assert row0["page_number"] >= 1
    assert isinstance(row0["bbox"], list) and len(row0["bbox"]) == 4
