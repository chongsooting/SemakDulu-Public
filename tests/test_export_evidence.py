import pytest

from app.database import transaction

from test_approved_replay import FULL_QUEUE
from test_core import APPROVED, FRAUD, TARGET, analyze, assert_outputs, data, demo
from test_security_review import verify_and_approve


@pytest.mark.parametrize(("kind", "mutation"), [
    ("manual", "email"),
    ("export", "email"),
    ("manual", "document"),
    ("export", "invoice"),
])
def test_changed_approval_evidence_blocks_exports_without_reanalysis(demo, kind, mutation):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    data(verify_and_approve(clerk, owner, change))
    manual_id, csv_id = assert_outputs(clerk, FULL_QUEUE)
    updates = {
        "email": "UPDATE emails SET body='Corrected evidence' WHERE id='MAIL-001'",
        "document": "UPDATE invoice_evidence SET evidence_status='MATCH',account='009999' WHERE invoice_id='SD-DEMO-001'",
        "invoice": "UPDATE invoices SET amount_minor=amount_minor+1,version=version+1 WHERE id='SD-DEMO-001'",
    }
    with transaction(path) as db:
        db.execute(updates[mutation])

    saved_id = manual_id if kind == "manual" else csv_id
    stale = clerk.get(f"/api/payments/{kind}", params={"output_id": saved_id})
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "STALE_OUTPUT"
    assert_outputs(clerk, APPROVED)

    with transaction(path) as db:
        for output_id in (manual_id, csv_id):
            assert db.execute("SELECT status FROM payment_outputs WHERE id=?", (output_id,)).fetchone()[0] == "STALE"
        assert db.execute("""SELECT 1 FROM holds WHERE email_id=? AND vendor_id='V-001'
                             AND active=1 AND reason='APPROVED_EVIDENCE_CHANGED'""", (FRAUD,)).fetchone()
        assert db.execute("SELECT COUNT(*) FROM analysis_revisions").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM analysis_outcomes").fetchone()[0] == 1


@pytest.mark.parametrize("mutation", ["email", "invoice", "document"])
def test_reassociation_blocks_both_supplier_scopes_and_preserves_other_holds(demo, mutation):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    data(verify_and_approve(clerk, owner, change))
    with transaction(path) as db:
        db.execute("""INSERT INTO invoices (id,vendor_id,amount_minor,account_mode)
                      VALUES ('RELATED','V-001',500,'VERIFIED_REFERENCE')""")
        db.execute("""INSERT INTO invoice_evidence VALUES
                      ('DOC-RELATED','RELATED','RELATED','V-001','BUYER-DEMO',
                       NULL,NULL,'SIMULATED','SIMULATED','UNAVAILABLE')""")
        db.execute("INSERT INTO holds (id,vendor_id,state,reason) VALUES ('OTHER','V-050','HELD','OTHER_EVIDENCE')")
        if mutation == "email":
            db.execute("UPDATE emails SET vendor_id='V-049',invoice_id='INV-049' WHERE id=?", (FRAUD,))
        elif mutation == "invoice":
            db.execute("UPDATE invoices SET vendor_id='V-049' WHERE id=?", (TARGET,))
        else:
            db.execute("DELETE FROM invoice_evidence WHERE invoice_id='INV-049'")
            db.execute("""UPDATE invoice_evidence
                          SET invoice_id='INV-049',document_id='INV-049',supplier_id='V-049',
                              account='001049',evidence_status='MATCH'
                          WHERE invoice_id=?""", (TARGET,))

    assert_outputs(clerk, {"INV-051": APPROVED["INV-051"]})
    with transaction(path) as db:
        scopes = {row[0] for row in db.execute(
            "SELECT vendor_id FROM holds WHERE reason='APPROVED_EVIDENCE_CHANGED' AND active=1"
        )}
        assert scopes == {"V-001", "V-049"}
        assert db.execute("SELECT active FROM holds WHERE id='OTHER'").fetchone()[0] == 1


def test_unchanged_approval_allows_new_and_saved_outputs(demo):
    _, _, clerk, owner = demo
    change = analyze(clerk)
    data(verify_and_approve(clerk, owner, change))
    manual_id, csv_id = assert_outputs(clerk, FULL_QUEUE)
    assert clerk.get("/api/payments/manual", params={"output_id": manual_id}).status_code == 200
    assert clerk.get("/api/payments/export", params={"output_id": csv_id}).status_code == 200


def test_restoring_approval_evidence_does_not_release_observed_hold(demo):
    path, _, clerk, owner = demo
    data(verify_and_approve(clerk, owner, analyze(clerk)))
    with transaction(path) as db:
        original = db.execute("SELECT body FROM emails WHERE id=?", (FRAUD,)).fetchone()[0]
        db.execute("UPDATE emails SET body='Changed evidence' WHERE id=?", (FRAUD,))
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        db.execute("UPDATE emails SET body=? WHERE id=?", (original, FRAUD))
    assert_outputs(clerk, APPROVED)


def test_obsolete_approval_does_not_reopen_review_for_current_account(demo):
    path, _, clerk, owner = demo
    with transaction(path) as db:
        db.execute("""UPDATE invoices SET account_mode='VERIFIED_REFERENCE',
                      candidate_account=NULL,candidate_bank_id=NULL,vendor_version=NULL WHERE id=?""", (TARGET,))
    change = analyze(clerk)
    data(verify_and_approve(clerk, owner, change))
    with transaction(path) as db:
        # Model a later vendor master version with normal version-bound eligibility.
        db.execute("UPDATE vendors SET version=version+1 WHERE id='V-001'")
        db.execute("UPDATE emails SET body='Obsolete evidence' WHERE id=?", (FRAUD,))

    assert_outputs(clerk, FULL_QUEUE)
    with transaction(path) as db:
        assert not db.execute("SELECT 1 FROM holds WHERE active=1 AND reason='APPROVED_EVIDENCE_CHANGED'").fetchone()
