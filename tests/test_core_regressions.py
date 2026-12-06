import pytest
from fastapi.testclient import TestClient

from app.database import transaction
from app.fixtures import DEMO_MESSAGE
from app.main import create_app
from app.myinvois import parse_invoice, simulated_invoice

from test_core import APPROVED, FRAUD, TARGET, analyze, assert_outputs, callback, data, demo, proposal


@pytest.mark.parametrize("account,buyer,expected", [
    ("000001", "BUYER-DEMO", "MATCH"),
    ("009999", "BUYER-DEMO", "CONFLICT"),
    (None, "BUYER-DEMO", "UNAVAILABLE"),
    (111, "BUYER-DEMO", "INVALID"),
    ("000001", "OTHER-BUYER", "INVALID"),
])
def test_simulator_associates_before_comparing(account, buyer, expected):
    evidence = parse_invoice(
        simulated_invoice(TARGET, "V-001", buyer, account),
        invoice_id=TARGET, supplier_id="V-001", buyer_id="BUYER-DEMO", verified_account="000001",
    )
    assert evidence.evidence_status == expected
    assert evidence.source == evidence.validation_status == "SIMULATED"
    assert evidence.bank_id is None


def test_backend_checks_pinned_candidate_without_reader_proposal(demo):
    _, reader, clerk, _ = demo
    reader["value"] = proposal(None, None, account_claim="NO_CHANGE")
    change = analyze(clerk)
    assert change["proposed_account"] == "009999"
    assert_outputs(clerk, APPROVED)


def test_unresolved_association_pauses_buyer_queue(demo):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        db.execute("UPDATE emails SET vendor_id='V-049' WHERE id=?", (FRAUD,))
    response = data(clerk.post(f"/api/emails/{FRAUD}/analyze"))
    assert response["change"] is None
    assert_outputs(clerk, {})
    with transaction(path) as db:
        assert db.execute(
            "SELECT 1 FROM holds WHERE vendor_id IS NULL AND reason='UNRESOLVED_ASSOCIATION' AND active=1"
        ).fetchone()


def test_payment_evidence_conflict_requires_review(demo):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        db.execute("UPDATE invoice_evidence SET account='111111', evidence_status='CONFLICT' WHERE invoice_id='INV-049'")
    assert_outputs(clerk, {key: value for key, value in APPROVED.items() if key != "INV-049"})
    invoices = {row["id"]: row for row in data(clerk.get("/api/invoices"))["invoices"]}
    assert invoices["INV-049"]["eligibility"] == "REVIEW_REQUIRED"


def test_absent_invoice_evidence_is_distinct_from_absent_optional_account(demo):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        db.execute("DELETE FROM invoice_evidence WHERE invoice_id='INV-049'")
    assert_outputs(clerk, {key: value for key, value in APPROVED.items() if key != "INV-049"})


def test_approval_keeps_unrelated_hold_and_pinned_candidate(demo):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    with transaction(path) as db:
        db.execute("INSERT INTO holds (id,vendor_id,state,reason) VALUES ('OTHER','V-001','HELD','OTHER_EVIDENCE')")
        db.execute("""INSERT INTO invoices
            (id, vendor_id, amount_minor, candidate_account, candidate_bank_id, account_mode, vendor_version)
            VALUES ('OLD-ACCOUNT', 'V-001', 500, '000001', 'BANK-A', 'PINNED', 1)""")
    endpoint = f"/api/changes/{change['id']}"
    data(clerk.post(endpoint + "/verify", json=callback(clerk, change)))
    data(owner.post(endpoint + "/approve", json={"request_version": change["version"]}))
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert db.execute("SELECT active FROM holds WHERE id='OTHER'").fetchone()[0] == 1
        assert tuple(db.execute(
            "SELECT candidate_account, vendor_version, version FROM invoices WHERE id='OLD-ACCOUNT'"
        ).fetchone()) == ("000001", 1, 1)


def test_invalid_review_survives_successful_retry(demo):
    path, reader, clerk, owner = demo
    change = analyze(clerk)
    endpoint = f"/api/changes/{change['id']}"
    data(clerk.post(endpoint + "/verify", json=callback(clerk, change)))
    reader["value"] = TimeoutError("unavailable")
    assert clerk.post(f"/api/emails/{FRAUD}/analyze").status_code == 503
    reader["value"] = proposal()
    analyze(clerk)
    assert owner.post(endpoint + "/approve", json={"request_version": change["version"]}).status_code == 409
    with transaction(path) as db:
        assert db.execute("SELECT 1 FROM holds WHERE active=1 AND reason='READER_FAILED'").fetchone()
    assert_outputs(clerk, APPROVED)


def test_mailbox_contact_is_rejected_even_if_reader_omits_it(demo):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        db.execute("UPDATE emails SET body=? WHERE id=?", (DEMO_MESSAGE + " Call (010) 000-0001.", FRAUD))
    change = analyze(clerk)
    detail = data(clerk.get(f"/api/changes/{change['id']}"))
    assert detail["trusted_contact"] is None


def test_callback_mismatch_and_inconclusive(demo):
    _, _, clerk, owner = demo
    change = analyze(clerk)
    endpoint = f"/api/changes/{change['id']}"
    assert clerk.post(endpoint + "/verify", json=callback(clerk, change, account="000001")).status_code == 409
    assert data(clerk.post(endpoint + "/verify", json=callback(clerk, change, outcome="INCONCLUSIVE")))["status"] == "PENDING_VERIFICATION"
    assert owner.post(endpoint + "/approve", json={"request_version": change["version"]}).status_code == 409
    assert_outputs(clerk, APPROVED)


def test_controlled_demo_api_and_authorized_reset(tmp_path):
    app = create_app(tmp_path / "demo.sqlite", reader_mode="controlled", demo_passwords={"owner": "test-owner"})
    with TestClient(app) as client:
        assert client.get("/api/payments/manual").status_code == 401
        data(client.post("/api/auth/login", json={"username": "owner", "password": "test-owner"}))
        response = client.post(f"/api/emails/{FRAUD}/analyze")
        assert response.headers["X-Reader-Mode"] == "controlled"
        assert data(response)["payment_eligibility"] == "HELD"
        output_id, _ = assert_outputs(client, APPROVED)
        data(client.post("/api/demo/reset"))
        assert client.get("/api/payments/manual", params={"output_id": output_id}).status_code == 409
        test_audit = data(client.get("/api/audit"))["events"]
        assert any(event["action"] == "DEMO_RESET" for event in test_audit)
        data(client.post("/api/auth/logout"))
        assert client.get("/api/payments/export").status_code == 401
