import pytest

from app import policy
from app.database import transaction
from app.models import ReaderResult

from test_core import APPROVED, FRAUD, TARGET, analyze, assert_outputs, callback, data, demo, proposal


def verify_and_approve(clerk, owner, change):
    route = f"/api/changes/{change['id']}"
    verified = data(clerk.post(route + "/verify", json=callback(clerk, change)))
    return owner.post(route + "/approve", json={"request_version": verified["version"]})


def copy_message(db, new_id):
    db.execute(
        """INSERT INTO emails (id,vendor_id,invoice_id,sender,reply_to,subject,body,received_at)
           SELECT ?,vendor_id,invoice_id,sender,reply_to,subject,body,received_at
           FROM emails WHERE id=?""",
        (new_id, FRAUD),
    )


@pytest.mark.parametrize("discrepancy", ["pinned_conflict", "pinned_same_account", "invoice_conflict"])
def test_approval_does_not_hide_unrelated_discrepancy(demo, discrepancy):
    path, _, clerk, owner = demo
    with transaction(path) as db:
        if discrepancy.startswith("pinned"):
            account = "008888" if discrepancy == "pinned_conflict" else "009999"
            db.execute("""INSERT INTO invoices
                (id,vendor_id,amount_minor,candidate_account,candidate_bank_id,account_mode,vendor_version)
                VALUES ('SIBLING','V-001',500,?,'BANK-A','PINNED',1)""", (account,))
        else:
            db.execute("""INSERT INTO invoices (id,vendor_id,amount_minor,account_mode)
                          VALUES ('SIBLING','V-001',500,'VERIFIED_REFERENCE')""")
            db.execute("""INSERT INTO invoice_evidence VALUES
                ('DOC-SIBLING','SIBLING','SIBLING','V-001','BUYER-DEMO','009999',NULL,
                'SIMULATED','SIMULATED','CONFLICT')""")
    change = analyze(clerk)
    assert data(verify_and_approve(clerk, owner, change))["status"] == "APPROVED"
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert db.execute("SELECT 1 FROM holds WHERE active=1 AND vendor_id='V-001'").fetchone()


@pytest.mark.parametrize("signal", ["reply_to", "body", "flag"])
def test_reader_no_change_cannot_clear_independent_risk(demo, signal):
    path, reader, clerk, _ = demo
    with transaction(path) as db:
        db.execute("""UPDATE invoices SET account_mode='VERIFIED_REFERENCE',
                      candidate_account=NULL,candidate_bank_id=NULL,vendor_version=NULL WHERE id=?""", (TARGET,))
        db.execute(
            "UPDATE emails SET body=?, subject=?, reply_to=? WHERE id=?",
            ("Please use our new bank account for your next payment." if signal == "body" else "Invoice attached.",
             "Invoice", "redirect@example.net" if signal == "reply_to" else "accounts@meranti.example", FRAUD),
        )
    reader["value"] = proposal(None, None, account_claim="NO_CHANGE", flags=["UNVERIFIED_CHANGE"] if signal == "flag" else [])
    response = data(clerk.post(f"/api/emails/{FRAUD}/analyze"))
    assert response["payment_eligibility"] == "REVIEW_REQUIRED"
    assert_outputs(clerk, APPROVED)
    with transaction(path) as db:
        assert db.execute("SELECT 1 FROM holds WHERE active=1 AND vendor_id='V-001'").fetchone()


def test_inflight_reader_is_bound_to_original_association(demo):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        token, _ = policy.begin_analysis(db, FRAUD, "clerk")
        db.execute("UPDATE emails SET vendor_id='V-049', invoice_id='INV-049' WHERE id=?", (FRAUD,))
    with transaction(path) as db:
        result = policy.finish_analysis(db, FRAUD, token, ReaderResult.model_validate(proposal()), "clerk", "injected")
    assert result["reader_status"] == "FAILED"
    assert result["change"] is None
    with transaction(path) as db:
        scopes = {row[0] for row in db.execute("SELECT vendor_id FROM holds WHERE active=1")}
        assert {"V-001", "V-049"} <= scopes
    assert_outputs(clerk, {key: value for key, value in APPROVED.items() if key != "INV-049"})


@pytest.mark.parametrize("changed_evidence", ["email", "association", "invoice", "stored_result", "document"])
def test_approval_rechecks_immutable_analysis_revision(demo, changed_evidence):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    route = f"/api/changes/{change['id']}"
    verified = data(clerk.post(route + "/verify", json=callback(clerk, change)))
    updates = {
        "email": "UPDATE emails SET body='Different message' WHERE id='MAIL-001'",
        "association": "UPDATE emails SET vendor_id='V-049', invoice_id='INV-049' WHERE id='MAIL-001'",
        "invoice": "UPDATE invoices SET amount_minor=amount_minor+1, version=version+1 WHERE id='SD-DEMO-001'",
        "stored_result": "UPDATE reader_results SET payload_json=json_set(payload_json,'$.flags',json('[1]')) WHERE email_id='MAIL-001'",
        "document": "UPDATE invoice_evidence SET account='009999', evidence_status='CONFLICT' WHERE invoice_id='SD-DEMO-001'",
    }
    with transaction(path) as db:
        db.execute(updates[changed_evidence])
    assert owner.post(route + "/approve", json={"request_version": verified["version"]}).status_code == 409
    assert_outputs(clerk, APPROVED)


def test_callback_rejects_changed_message_after_analysis(demo):
    path, _, clerk, _ = demo
    change = analyze(clerk)
    payload = callback(clerk, change)
    with transaction(path) as db:
        db.execute("UPDATE emails SET subject='Replacement evidence' WHERE id=?", (FRAUD,))
    assert clerk.post(f"/api/changes/{change['id']}/verify", json=payload).status_code == 409


def test_analysis_does_not_retire_another_scope_pending_guard(demo):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        db.execute(
            """INSERT INTO holds (id,vendor_id,email_id,state,reason)
               VALUES ('OTHER-GUARD','V-049',?,'REVIEW_REQUIRED','ANALYSIS_PENDING')""", (FRAUD,),
        )
    analyze(clerk)
    assert_outputs(clerk, {key: value for key, value in APPROVED.items() if key != "INV-049"})


def test_callback_rejects_invalid_bound_document(demo):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        db.execute("UPDATE invoice_evidence SET validation_status='UNKNOWN' WHERE invoice_id=?", (TARGET,))
    change = analyze(clerk)
    assert clerk.post(f"/api/changes/{change['id']}/verify", json=callback(clerk, change)).status_code == 409
    assert_outputs(clerk, APPROVED)


@pytest.mark.parametrize("mutation", ["unregistered", "phone_changed", "dotted_request_phone"])
def test_trusted_contact_provenance(demo, mutation):
    path, _, clerk, owner = demo
    if mutation == "dotted_request_phone":
        with transaction(path) as db:
            db.execute("UPDATE emails SET body=body || ' Please use 010.000.0001.' WHERE id=?", (FRAUD,))
    if mutation == "unregistered":
        with transaction(path) as db:
            db.execute("UPDATE trusted_contacts SET active=0 WHERE id='CONTACT-1'")
            db.execute("""INSERT INTO trusted_contacts (id,vendor_id,phone,verified_at,last_changed_at)
                          SELECT 'NEW-CONTACT', vendor_id, '+60112222333', verified_at, last_changed_at
                          FROM trusted_contacts WHERE id='CONTACT-1'""")
    change = analyze(clerk)
    route = f"/api/changes/{change['id']}"
    if mutation == "phone_changed":
        verified = data(clerk.post(route + "/verify", json=callback(clerk, change)))
        with transaction(path) as db:
            db.execute("UPDATE trusted_contacts SET phone='+60112222333' WHERE id='CONTACT-1'")
        assert owner.post(route + "/approve", json={"request_version": verified["version"]}).status_code == 409
    else:
        assert data(clerk.get(route))["trusted_contact"] is None


@pytest.mark.parametrize("evidence_update", [
    "evidence_status='UNKNOWN'",
    "evidence_status='UNAVAILABLE', account='001049'",
    "evidence_status='MATCH', account=NULL",
    "evidence_status='CONFLICT', account='001049'",
    "source='UNKNOWN'",
    "validation_status='UNKNOWN'",
])
def test_stored_invoice_evidence_fails_closed(demo, evidence_update):
    path, _, clerk, _ = demo
    with transaction(path) as db:
        db.execute(f"UPDATE invoice_evidence SET {evidence_update} WHERE invoice_id='INV-049'")
    assert_outputs(clerk, {key: value for key, value in APPROVED.items() if key != "INV-049"})


@pytest.mark.parametrize("conflicting", [False, True])
def test_duplicate_supersession_is_explicit_and_preserves_conflict(demo, conflicting):
    path, reader, clerk, owner = demo
    original = analyze(clerk)
    with transaction(path) as db:
        copy_message(db, "MAIL-DUPLICATE")
        if conflicting:
            copy_message(db, "MAIL-CONFLICT")

    duplicate = data(clerk.post("/api/emails/MAIL-DUPLICATE/analyze"))["change"]
    assert duplicate["id"] != original["id"]
    if conflicting:
        reader["value"] = proposal("008888")
        conflict = data(clerk.post("/api/emails/MAIL-CONFLICT/analyze"))["change"]

    assert data(verify_and_approve(clerk, owner, original))["status"] == "APPROVED"
    assert data(clerk.get(f"/api/changes/{duplicate['id']}"))["status"] == "SUPERSEDED"
    event = next(event for event in data(clerk.get("/api/audit"))["events"]
                 if event["action"] == "CHANGE_SUPERSEDED" and event["entity_id"] == duplicate["id"])
    assert event["details"]["approved_request_id"] == original["id"]
    if conflicting:
        assert data(clerk.get(f"/api/changes/{conflict['id']}"))["status"] == "PENDING_VERIFICATION"
        assert_outputs(clerk, APPROVED)
    else:
        assert_outputs(clerk, {**APPROVED, TARGET: ("009999", "BANK-A", 4_800_000)})


def test_equivalent_request_cannot_supply_callback_number(demo):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    route = f"/api/changes/{change['id']}"
    verified = data(clerk.post(route + "/verify", json=callback(clerk, change)))
    with transaction(path) as db:
        copy_message(db, "MAIL-DUPLICATE")
        db.execute("UPDATE emails SET body=body || ' Use +60.1000.00001.' WHERE id='MAIL-DUPLICATE'")
    data(clerk.post("/api/emails/MAIL-DUPLICATE/analyze"))
    assert owner.post(route + "/approve", json={"request_version": verified["version"]}).status_code == 409
    assert_outputs(clerk, APPROVED)


def test_duplicate_with_conflicting_raw_account_is_not_superseded(demo):
    path, _, clerk, owner = demo
    change = analyze(clerk)
    with transaction(path) as db:
        copy_message(db, "MAIL-CONFLICT")
        db.execute("UPDATE emails SET body='Please use account 008888 at BANK-A.' WHERE id='MAIL-CONFLICT'")
    conflict = data(clerk.post("/api/emails/MAIL-CONFLICT/analyze"))["change"]
    assert data(verify_and_approve(clerk, owner, change))["status"] == "APPROVED"
    assert data(clerk.get(f"/api/changes/{conflict['id']}"))["status"] == "PENDING_VERIFICATION"
    assert_outputs(clerk, APPROVED)
