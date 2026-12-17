from __future__ import annotations

from conftest import FIXTURES_DIR, auth_headers, login_token

from app.services.queue_worker import drain_one_job


def test_signup_creates_isolated_firm_and_blocks_existing_firms(test_client):
    ids = test_client.demo_ids
    signup = test_client.post(
        "/api/auth/signup",
        json={
            "full_name": "Solo Tester",
            "email": "solo.tester@example.com",
            "password": "StrongPassword!1",
            "firm_name": "Solo Tester CA",
            "is_solo": True,
        },
    )
    assert signup.status_code == 201, signup.text
    data = signup.json()
    tok = data["access_token"]
    assert data["memberships"][0]["role"] == "owner"
    assert data["memberships"][0]["is_solo"] is True
    new_firm_id = data["memberships"][0]["firm_id"]
    assert new_firm_id not in (ids["firm_a_id"], ids["firm_b_id"])

    # Newly signed-up user MUST NOT access Firm A or Firm B client workspaces
    assert test_client.get(f"/api/clients/{ids['juniper_id']}", headers=auth_headers(tok)).status_code == 403
    assert test_client.get(f"/api/clients/{ids['northstar_id']}", headers=auth_headers(tok)).status_code == 403
    assert test_client.get(f"/api/firms/{ids['firm_a_id']}/clients", headers=auth_headers(tok)).status_code == 403


def test_cross_firm_and_unassigned_member_denied_on_all_endpoints(test_client):
    ids = test_client.demo_ids
    owner_a = login_token(test_client, "owner@patelrao.demo")
    assigned_a = login_token(test_client, "assigned@patelrao.demo")
    unassigned_a = login_token(test_client, "unassigned@patelrao.demo")
    client_juniper = login_token(test_client, "client.juniper@patelrao.demo")
    owner_b = login_token(test_client, "owner@vermaledger.demo")

    # Upload one invoice into Juniper so doc/page/crop/export routes exist
    inv_path = FIXTURES_DIR / "04_OCR_And_Recovery" / "01_text_invoice.pdf"
    up = test_client.post(
        f"/api/clients/{ids['juniper_id']}/documents",
        files=[("files", (inv_path.name, inv_path.read_bytes(), "application/pdf"))],
        headers=auth_headers(owner_a),
    )
    assert up.status_code == 202
    doc_id = up.json()["results"][0]["document_id"]
    drain_one_job("test-rbac")

    # 1. Cross-firm Owner B blocked on every Juniper endpoint
    for method, url in [
        ("GET", f"/api/clients/{ids['juniper_id']}"),
        ("GET", f"/api/clients/{ids['juniper_id']}/documents"),
        ("GET", f"/api/clients/{ids['juniper_id']}/documents/{doc_id}/extraction"),
        ("GET", f"/api/clients/{ids['juniper_id']}/documents/{doc_id}/export"),
        ("GET", f"/api/clients/{ids['juniper_id']}/documents/{doc_id}/pages/1/image"),
        ("GET", f"/api/clients/{ids['juniper_id']}/documents/{doc_id}/pages/1/crop?bbox=0.1,0.1,0.5,0.5"),
        ("POST", f"/api/clients/{ids['juniper_id']}/search"),
        ("DELETE", f"/api/clients/{ids['juniper_id']}/documents/{doc_id}"),
    ]:
        kwargs = {"headers": auth_headers(owner_b)}
        if method == "POST":
            kwargs["json"] = {"query": "dock labels"}
        r = test_client.request(method, url, **kwargs)
        assert r.status_code == 403, f"Expected 403 for Firm B on {method} {url}, got {r.status_code}"

    # 2. Unassigned same-firm accountant blocked on Juniper link & docs
    assert test_client.get(f"/api/clients/{ids['juniper_id']}", headers=auth_headers(unassigned_a)).status_code == 403
    assert test_client.get(f"/api/clients/{ids['juniper_id']}/documents/{doc_id}/extraction", headers=auth_headers(unassigned_a)).status_code == 403
    assert test_client.get(f"/api/firms/{ids['firm_a_id']}/clients", headers=auth_headers(unassigned_a)).json() == []

    # 3. Assigned accountant allowed on Juniper & Meridian, DENIED on Cedar!
    assert test_client.get(f"/api/clients/{ids['juniper_id']}", headers=auth_headers(assigned_a)).status_code == 200
    assert test_client.get(f"/api/clients/{ids['cedar_id']}", headers=auth_headers(assigned_a)).status_code == 403

    # 4. Client user allowed in Juniper (view/search) but DENIED in Meridian and DENIED delete
    assert test_client.get(f"/api/clients/{ids['juniper_id']}/documents", headers=auth_headers(client_juniper)).status_code == 200
    assert test_client.get(f"/api/clients/{ids['meridian_id']}/documents", headers=auth_headers(client_juniper)).status_code == 403
    assert test_client.delete(f"/api/clients/{ids['juniper_id']}/documents/{doc_id}", headers=auth_headers(client_juniper)).status_code == 403

    # 5. Audit log captured denied attempts
    audit = test_client.get(f"/api/firms/{ids['firm_a_id']}/audit", headers=auth_headers(owner_a))
    assert audit.status_code == 200
    denied_rows = [a for a in audit.json() if a["outcome"] == "denied"]
    assert len(denied_rows) >= 3
