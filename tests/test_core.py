import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.database import transaction
from app.main import create_app


FRAUD = "MAIL-001"
TARGET = "SD-DEMO-001"
APPROVED = {"INV-049": ("001049", "BANK-B", 1_250_000),
            "INV-050": ("001050", "BANK-B", 820_000),
            "INV-051": ("001051", "BANK-C", 10_580_000)}


def proposal(account="009999", bank="BANK-A", **extra):
    result = {
        "status": "SUCCESS", "account_claim": "PROPOSED",
        "proposed_account": account, "proposed_bank_id": bank,
        "uncertainty": None, "flags": [], "supplied_contacts": [],
        "evidence": [],
    }
    return result | extra


def data(response):
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.fixture
def demo(tmp_path):
    path = tmp_path / "test.sqlite"
    reader = {"value": proposal()}

    def analyze(_email):
        result = reader["value"]
        if isinstance(result, Exception):
            raise result
        return result

    passwords = {"clerk": "test-clerk", "owner": "test-owner"}
    app = create_app(path, reader=analyze, demo_passwords=passwords)
    with TestClient(app) as clerk, TestClient(app) as owner:
        for client, name in ((clerk, "clerk"), (owner, "owner")):
            data(client.post("/api/auth/login", json={"username": name, "password": passwords[name]}))
        yield path, reader, clerk, owner


def assert_outputs(client, expected):
    manual = data(client.get("/api/payments/manual"))
    export = client.get("/api/payments/export")
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/csv")
    parsed = csv.DictReader(io.StringIO(export.text))
    assert parsed.fieldnames == ["invoice_id", "vendor_id", "bank_id", "account", "currency", "amount_minor"]
    for rows in (manual["payments"], list(parsed)):
        assert len(rows) == len(expected)
        assert all(row["currency"] == "MYR" for row in rows)
        assert {row["invoice_id"]: (row["account"], row["bank_id"], int(row["amount_minor"]))
                for row in rows} == expected
    return manual["output_id"], export.headers["x-output-id"]


def analyze(clerk):
    return data(clerk.post(f"/api/emails/{FRAUD}/analyze"))["change"]


def callback(clerk, change, account="009999", outcome="CONFIRMED"):
    detail = data(clerk.get(f"/api/changes/{change['id']}"))
    contact = detail["trusted_contact"]
    return {
        "request_version": change["version"], "contact_id": contact["id"] if contact else "supplied-by-email",
        "contact_version": contact["version"] if contact else 1,
        "confirmed_account": account, "confirmed_bank_id": "BANK-A", "outcome": outcome,
    }


def test_tc01_normal_verified_payment(demo):
    path, _, clerk, _ = demo
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert db.execute("SELECT verified_account FROM vendors WHERE id='V-049'").fetchone()[0] == "001049"


def test_tc02_fraud_denied(demo):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    assert change["status"] == "PENDING_VERIFICATION"
    assert_outputs(clerk, APPROVED)
    endpoint = f"/api/changes/{change['id']}"
    assert data(clerk.post(endpoint + "/verify", json=callback(clerk, change, outcome="DENIED")))["status"] == "REJECTED"
    assert owner.post(endpoint + "/approve", json={"request_version": change["version"]}).status_code == 409
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert db.execute("SELECT verified_account FROM vendors WHERE id='V-001'").fetchone()[0] == "000001"
        assert db.execute("SELECT COUNT(*) FROM holds WHERE state='HELD' AND active=1").fetchone()[0] == 1


def test_tc03_two_person_release(demo):
    path, _, clerk, owner = demo
    with transaction(path) as db:
        db.execute("UPDATE emails SET subject='Synthetic legitimate change', body='Approved supplier request, new account 009999 at BANK-A.' WHERE id=?", (FRAUD,))
    change = analyze(clerk)
    endpoint = f"/api/changes/{change['id']}"
    assert data(clerk.post(endpoint + "/verify", json=callback(clerk, change)))["status"] == "VERIFIED"
    manual_id, csv_id = assert_outputs(clerk, APPROVED)
    assert data(owner.post(endpoint + "/approve", json={"request_version": change["version"]}))["status"] == "APPROVED"
    assert_outputs(clerk, {**APPROVED, TARGET: ("009999", "BANK-A", 4_800_000)})
    assert clerk.get("/api/payments/manual", params={"output_id": manual_id}).status_code == 409
    assert clerk.get("/api/payments/export", params={"output_id": csv_id}).status_code == 409
    assert owner.post(endpoint + "/approve", json={"request_version": change["version"]}).status_code == 409
    with transaction(path) as db:
        assert tuple(db.execute("SELECT verified_account, version FROM vendors WHERE id='V-001'").fetchone()) == ("009999", 2)


def test_tc04_missing_signal_fail_safe(demo):
    path, _, clerk, _ = demo
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        row = db.execute("SELECT evidence_status, source, validation_status FROM invoice_evidence WHERE invoice_id='INV-050'").fetchone()
        assert tuple(row) == ("UNAVAILABLE", "SIMULATED", "SIMULATED")


def test_tc05_same_person_and_backend_bypass(demo):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    endpoint = f"/api/changes/{change['id']}"
    body = {"request_version": change["version"]}
    assert owner.post(endpoint + "/approve", json=body).status_code == 409
    assert data(clerk.post(endpoint + "/verify", json=callback(clerk, change)))["status"] == "VERIFIED"
    assert clerk.post(endpoint + "/approve", json=body).status_code == 403
    assert owner.post(endpoint + "/approve", json={**body, "approver_id": "owner"}).status_code == 422
    assert owner.patch("/api/vendors/V-001", json={"verified_account": "009999"}).status_code in (404, 405)
    with transaction(path) as db:
        assert db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    assert_outputs(clerk, APPROVED)


def test_tc06_payment_outputs_verified_only(demo):
    _, _, clerk, _ = demo
    analyze(clerk)
    assert data(clerk.get("/api/dashboard")) == {
        "currency": "MYR", "total_amount_minor": 17_450_000,
        "eligible_amount_minor": 12_650_000, "held_amount_minor": 4_800_000,
        "total_invoices": 4, "eligible_count": 3, "held_count": 1,
        "review_count": 0, "review_amount_minor": 0,
    }
    assert_outputs(clerk, APPROVED)


def test_held_supplier_old_verified_account_is_excluded(demo):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        db.execute("""INSERT INTO invoices
            (id, vendor_id, amount_minor, candidate_account, candidate_bank_id, account_mode, vendor_version)
            VALUES ('OLD-ACCOUNT', 'V-001', 500, '000001', 'BANK-A', 'PINNED', 1)""")
    analyze(clerk)
    assert_outputs(clerk, APPROVED)
    invoices = {row["id"]: row for row in data(clerk.get("/api/invoices"))["invoices"]}
    assert invoices["OLD-ACCOUNT"]["eligibility"] == "HELD"


@pytest.mark.parametrize("bad_result,status", [
    (proposal(approved=True), 503),
    (TimeoutError("unavailable"), 503),
    (proposal(None, None, account_claim="UNKNOWN", status="UNCERTAIN", uncertainty="unclear"), 200),
    (proposal(None, None, account_claim="NO_CHANGE"), 200),
])
def test_reader_cannot_release_hold(demo, bad_result, status):
    path, reader, clerk, _ = demo
    analyze(clerk)
    reader["value"] = bad_result
    assert clerk.post(f"/api/emails/{FRAUD}/analyze").status_code == status
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert db.execute("SELECT COUNT(*) FROM holds WHERE active=1 AND state='HELD'").fetchone()[0] == 1


@pytest.mark.parametrize("kind", ["recent", "email", "changed_after_callback"])
def test_trusted_callback_number(demo, kind):
    path, reader, clerk, owner = demo
    if kind == "recent":
        recent = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        with transaction(path) as db:
            db.execute("UPDATE trusted_contacts SET last_changed_at=? WHERE vendor_id='V-001'", (recent,))
    if kind == "email":
        reader["value"] = proposal(supplied_contacts=["+60 1000 00001"])
    change = analyze(clerk)
    endpoint = f"/api/changes/{change['id']}"
    payload = callback(clerk, change)
    if kind == "changed_after_callback":
        data(clerk.post(endpoint + "/verify", json=payload))
        with transaction(path) as db:
            db.execute("UPDATE trusted_contacts SET version=version+1 WHERE vendor_id='V-001'")
        assert owner.post(endpoint + "/approve", json={"request_version": change["version"]}).status_code == 409
    else:
        assert clerk.post(endpoint + "/verify", json=payload).status_code == 409
    assert_outputs(clerk, APPROVED)


def test_changed_proposal_invalidates_callback(demo):
    _, reader, clerk, owner = demo
    change = analyze(clerk)
    data(clerk.post(f"/api/changes/{change['id']}/verify", json=callback(clerk, change)))
    reader["value"] = proposal("008888")
    updated = analyze(clerk)
    assert updated["id"] == change["id"]
    assert updated["version"] > change["version"]
    assert owner.post(f"/api/changes/{updated['id']}/approve", json={"request_version": change["version"]}).status_code == 409
    assert_outputs(clerk, APPROVED)


def test_audit_chain_integrity(demo):
    from app.audit import verify_chain

    path, _, clerk, _ = demo
    analyze(clerk)
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert verify_chain(db)
        db.execute("UPDATE audit_logs SET action='tampered' WHERE id=(SELECT MIN(id) FROM audit_logs)")
        assert not verify_chain(db)


def test_deferred_actions_are_absent(demo):
    _, _, clerk, _ = demo
    routes = data(clerk.get("/api/auth/me"))
    assert routes["role"] == "CLERK"
    for path in ("/api/containment", "/api/notifications", "/api/notifications/approve"):
        assert clerk.post(path).status_code == 404
