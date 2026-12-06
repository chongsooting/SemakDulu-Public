import pytest

from app import policy
from app.database import transaction

from test_core import APPROVED, FRAUD, TARGET, analyze, assert_outputs, data, demo, proposal
from test_security_review import verify_and_approve


FULL_QUEUE = {**APPROVED, TARGET: ("009999", "BANK-A", 4_800_000)}
ANALYZE = f"/api/emails/{FRAUD}/analyze"


@pytest.mark.parametrize(("account", "bank"), [
    ("001-050", "BANK-B"),
    ("١٢٣", "BANK-B"),
    ("0" * 65, "BANK-B"),
    ("001050", "bank-b"),
    ("001050", "BANK B"),
    ("001050", "BANK-" + "B" * 28),
])
def test_unavailable_evidence_does_not_allow_malformed_vendor_formats(demo, account, bank):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        assert db.execute("SELECT evidence_status FROM invoice_evidence WHERE invoice_id='INV-050'").fetchone()[0] == "UNAVAILABLE"
        db.execute("UPDATE vendors SET verified_account=?, bank_id=? WHERE id='V-050'", (account, bank))
    assert_outputs(clerk, {key: value for key, value in APPROVED.items() if key != "INV-050"})


def test_leading_zeroes_at_supported_length_are_preserved_in_both_outputs(demo):
    path, _, clerk, _ = demo
    account, bank = "0" * 63 + "9", "B" * 32
    with transaction(path) as db:
        db.execute("UPDATE vendors SET verified_account=?, bank_id=? WHERE id='V-050'", (account, bank))
    assert_outputs(clerk, {**APPROVED, "INV-050": (account, bank, 820_000)})


@pytest.mark.parametrize("reference", [False, True])
def test_unchanged_approved_email_replay_is_read_only_and_skips_reader(demo, reference):
    path, reader, clerk, owner = demo
    if reference:
        with transaction(path) as db:
            db.execute("""UPDATE invoices SET account_mode='VERIFIED_REFERENCE',
                          candidate_account=NULL,candidate_bank_id=NULL,vendor_version=NULL WHERE id=?""", (TARGET,))
    change = analyze(clerk)
    approved = data(verify_and_approve(clerk, owner, change))
    manual_id, csv_id = assert_outputs(clerk, FULL_QUEUE)
    with transaction(path) as db:
        editions = db.execute("SELECT COUNT(*) FROM analysis_revisions").fetchone()[0]
    reader["value"] = RuntimeError("Approved replay should not call the Reader")

    for _ in range(2):
        response = clerk.post(ANALYZE)
        assert response.headers["X-Reader-Mode"] == "replay"
        assert data(response) == {"reader_status": "SUCCESS", "payment_eligibility": "ELIGIBLE", "change": approved}

    assert clerk.get("/api/payments/manual", params={"output_id": manual_id}).status_code == 200
    assert clerk.get("/api/payments/export", params={"output_id": csv_id}).status_code == 200
    with transaction(path) as db:
        assert db.execute("SELECT COUNT(*) FROM analysis_revisions").fetchone()[0] == editions
        assert db.execute("SELECT COUNT(*) FROM holds WHERE active=1").fetchone()[0] == 0


def test_approved_replay_reports_current_hold_without_clearing_it(demo):
    path, reader, clerk, owner = demo
    change = analyze(clerk)
    approved = data(verify_and_approve(clerk, owner, change))
    with transaction(path) as db:
        db.execute("INSERT INTO holds (id,vendor_id,state,reason) VALUES ('INDEPENDENT','V-001','HELD','OTHER_EVIDENCE')")
    reader["value"] = RuntimeError("Approved replay should not call the Reader")

    assert data(clerk.post(ANALYZE)) == {
        "reader_status": "SUCCESS", "payment_eligibility": "HELD", "change": approved,
    }
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert db.execute("SELECT active FROM holds WHERE id='INDEPENDENT'").fetchone()[0] == 1


@pytest.mark.parametrize("mutation", ["message", "association", "document", "invoice", "supplier_identity"])
def test_changed_approved_evidence_stays_in_review(demo, mutation):
    path, reader, clerk, owner = demo
    change = analyze(clerk)
    data(verify_and_approve(clerk, owner, change))
    updates = {
        "message": "UPDATE emails SET body='Replacement evidence' WHERE id='MAIL-001'",
        "association": "UPDATE emails SET vendor_id='V-049', invoice_id='INV-049' WHERE id='MAIL-001'",
        "document": "UPDATE invoice_evidence SET evidence_status='MATCH', account='009999' WHERE invoice_id='SD-DEMO-001'",
        "invoice": "UPDATE invoices SET amount_minor=amount_minor+1, version=version+1 WHERE id='SD-DEMO-001'",
        "supplier_identity": "UPDATE vendors SET name='Changed supplier record' WHERE id='V-001'",
    }
    with transaction(path) as db:
        db.execute(updates[mutation])
    reader["value"] = proposal(None, None, account_claim="NO_CHANGE")

    response = data(clerk.post(ANALYZE))
    assert response == {"reader_status": "UNCERTAIN", "payment_eligibility": "REVIEW_REQUIRED", "change": None}
    expected = {key: value for key, value in APPROVED.items() if mutation != "association" or key != "INV-049"}
    assert_outputs(clerk, expected)


def test_approved_replay_does_not_bypass_an_interrupted_analysis(demo):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    data(verify_and_approve(clerk, owner, change))
    with transaction(path) as db:
        policy.begin_analysis(db, FRAUD, "clerk")
        db.execute("UPDATE emails SET analysis_started_at='2026-01-01T00:00:00+00:00' WHERE id=?", (FRAUD,))

    assert data(clerk.post(ANALYZE))["payment_eligibility"] == "REVIEW_REQUIRED"
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert db.execute("""SELECT 1 FROM holds WHERE active=1 AND vendor_id='V-001'
                             AND reason='ANALYSIS_INTERRUPTED'""").fetchone()
