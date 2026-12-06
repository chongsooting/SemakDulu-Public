import json
from datetime import UTC, datetime, timedelta

from .audit import append_event, canonical
from .database import now
from .evidence import open_hold
from .models import ApiError
from .payments import consistent_invoice_evidence, mark_outputs_stale, queue_rows, unresolved_discrepancy
from .policy import bound_analysis, change_data, denied_account, get_change, normalize_phone, supplied_contacts


def invalid(message):
    raise ApiError(409, "INVALID_STATE", message)


def trusted_contact(db, change):
    bound = bound_analysis(db, change)
    if bound is None:
        return None
    snapshot, result = bound
    email = snapshot["email"]
    supplied = set(json.loads(change["supplied_contacts_json"]))
    supplied.update(supplied_contacts(email, result))
    received = datetime.fromisoformat(email["received_at"])
    for duplicate in equivalent_requests(db, change):
        related = bound_analysis(db, duplicate)
        if related:
            duplicate_snapshot, duplicate_result = related
            supplied.update(json.loads(duplicate["supplied_contacts_json"]))
            supplied.update(supplied_contacts(duplicate_snapshot["email"], duplicate_result))
            received = min(received, datetime.fromisoformat(duplicate_snapshot["email"]["received_at"]))
    oldest_allowed_change = min(received, datetime.now(UTC)) - timedelta(days=30)
    contacts = db.execute(
        """SELECT * FROM trusted_contacts WHERE vendor_id=? AND active=1
           ORDER BY verified_at DESC, version DESC, id""",
        (change["vendor_id"],),
    )
    for contact in contacts:
        provenance = db.execute(
            "SELECT * FROM contact_provenance WHERE contact_id=? AND contact_version=?",
            (contact["id"], contact["version"]),
        ).fetchone()
        if not provenance or provenance["contact_json"] != canonical(dict(contact)):
            continue
        try:
            verified = datetime.fromisoformat(contact["verified_at"])
            changed = datetime.fromisoformat(contact["last_changed_at"])
            registered = datetime.fromisoformat(provenance["recorded_at"])
            if (changed <= oldest_allowed_change and changed <= verified <= registered < received
                    and normalize_phone(contact["phone"]) not in supplied):
                return contact
        except (TypeError, ValueError):
            continue
    return None


def owns_active_hold(db, change):
    return db.execute(
        """SELECT 1 FROM holds WHERE id=? AND vendor_id=? AND email_id=? AND state='HELD'
           AND reason='UNVERIFIED_ACCOUNT_CHANGE' AND active=1""",
        (change["hold_id"], change["vendor_id"], change["email_id"]),
    ).fetchone() is not None


def active_change(db, change_id, version, expected_states):
    change = get_change(db, change_id)
    if change["version"] != version or change["status"] not in expected_states:
        invalid("The change request is stale or in the wrong state.")
    vendor = db.execute("SELECT version FROM vendors WHERE id=?", (change["vendor_id"],)).fetchone()
    if vendor["version"] != change["vendor_version"]:
        invalid("The supplier account version changed.")
    if not owns_active_hold(db, change):
        invalid("No matching active hold belongs to this request.")
    return change


def supports_request(db, change):
    bound = bound_analysis(db, change)
    if bound is None:
        return False
    sticky_review = db.execute(
        """SELECT 1 FROM holds WHERE email_id=? AND state='REVIEW_REQUIRED' AND active=1""",
        (change["email_id"],),
    ).fetchone()
    if sticky_review:
        return False
    snapshot, result = bound
    invoice = next((row for row in queue_rows(db, change["vendor_id"]) if row["id"] == change["invoice_id"]), None)
    if invoice is None or not consistent_invoice_evidence(invoice):
        return False
    expected = (change["proposed_account"], change["proposed_bank_id"])
    proposed = (result.proposed_account, result.proposed_bank_id)
    if proposed == expected:
        return True
    return ((invoice["candidate_account"], invoice["candidate_bank_id"]) == expected
            and invoice["vendor_version"] == change["vendor_version"]
            and proposed in ((None, None), (snapshot["vendor"]["verified_account"], snapshot["vendor"]["bank_id"])))


def equivalent_requests(db, change):
    return db.execute(
        """SELECT * FROM change_requests WHERE id<>? AND vendor_id=? AND invoice_id IS ?
           AND vendor_version=? AND proposed_account=? AND proposed_bank_id=?
           AND status IN ('PENDING_VERIFICATION','VERIFIED') ORDER BY id""",
        (change["id"], change["vendor_id"], change["invoice_id"], change["vendor_version"],
         change["proposed_account"], change["proposed_bank_id"]),
    ).fetchall()


def preserve_discrepancies(db, change, actor):
    discrepancies = []
    for row in queue_rows(db, change["vendor_id"]):
        if not unresolved_discrepancy(row):
            continue
        matches_approved_candidate = (
            row["candidate_account"], row["candidate_bank_id"], row["vendor_version"]
        ) == (change["proposed_account"], change["proposed_bank_id"], change["vendor_version"])
        if (row["id"] == change["invoice_id"] and matches_approved_candidate
                and row["evidence_status"] in ("MATCH", "UNAVAILABLE")):
            continue
        discrepancies.append(row["id"])
    if discrepancies:
        hold_id = open_hold(db, change["email_id"], change["vendor_id"], "HELD", "UNRESOLVED_ACCOUNT_DISCREPANCY")
        append_event(db, actor, "ACCOUNT_DISCREPANCIES_RETAINED", hold_id,
                     invoice_ids=discrepancies, request_id=change["id"], revision_id=change["revision_id"])


def verify(db, change_id, payload, actor):
    change = active_change(db, change_id, payload.request_version, ("PENDING_VERIFICATION", "VERIFIED"))
    if not supports_request(db, change):
        invalid("The current evidence does not support this request revision.")
    contact = trusted_contact(db, change)
    if not contact or (contact["id"], contact["version"]) != (payload.contact_id, payload.contact_version):
        invalid("No matching current trusted callback contact is available.")

    expected = (change["proposed_account"], change["proposed_bank_id"])
    supplied = (payload.confirmed_account, payload.confirmed_bank_id)
    if supplied != (None, None) and supplied != expected:
        invalid("Callback confirmation must match the exact proposed account and bank.")
    if payload.outcome == "CONFIRMED":
        if supplied != expected or denied_account(db, change["vendor_id"], *expected):
            invalid("The exact account and bank could not be confirmed.")
    # Each callback attempt invalidates any approval form based on an earlier outcome,
    # while the first callback stays on the request version presented to the clerk.
    prior = db.execute("SELECT 1 FROM verifications WHERE request_id=? AND request_version=?",
                       (change_id, change["version"])).fetchone()
    version = change["version"] + (1 if prior else 0)
    db.execute(
        """INSERT INTO verifications (request_id,request_version,contact_id,contact_version,verifier_id,
           confirmed_account,confirmed_bank_id,outcome,created_at,revision_id,contact_snapshot)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (change_id, version, contact["id"], contact["version"], actor,
         payload.confirmed_account, payload.confirmed_bank_id, payload.outcome, now(),
         change["revision_id"], canonical(dict(contact))),
    )
    state = {"CONFIRMED": "VERIFIED", "DENIED": "REJECTED", "INCONCLUSIVE": "PENDING_VERIFICATION"}[payload.outcome]
    db.execute("UPDATE change_requests SET status=?, version=? WHERE id=?", (state, version, change_id))
    append_event(db, actor, "CALLBACK_RECORDED", change_id, request_version=version,
                 outcome=payload.outcome, contact_id=contact["id"], contact_version=contact["version"],
                 revision_id=change["revision_id"])
    return change_data(get_change(db, change_id))


def approve(db, change_id, payload, actor):
    change = active_change(db, change_id, payload.request_version, ("VERIFIED",))
    if not supports_request(db, change):
        invalid("The current evidence does not support this request revision.")
    verification = db.execute(
        """SELECT * FROM verifications WHERE request_id=? AND request_version=? ORDER BY id DESC LIMIT 1""",
        (change_id, change["version"]),
    ).fetchone()
    if (not verification or verification["outcome"] != "CONFIRMED"
            or verification["revision_id"] != change["revision_id"]):
        invalid("A successful callback is required.")
    if verification["verifier_id"] == actor:
        raise ApiError(403, "APPROVAL_FORBIDDEN", "A different authorised user must approve.")
    contact = trusted_contact(db, change)
    if (not contact or (contact["id"], contact["version"]) != (verification["contact_id"], verification["contact_version"])
            or canonical(dict(contact)) != verification["contact_snapshot"]):
        invalid("The verified contact changed. Record a new callback.")
    account, bank = change["proposed_account"], change["proposed_bank_id"]
    if (verification["confirmed_account"], verification["confirmed_bank_id"]) != (account, bank):
        invalid("The verified account differs from the request.")
    if denied_account(db, change["vendor_id"], account, bank):
        invalid("This account was previously denied.")

    duplicates = [row for row in equivalent_requests(db, change) if owns_active_hold(db, row) and supports_request(db, row)]
    preserve_discrepancies(db, change, actor)
    db.execute(
        "UPDATE vendors SET verified_account=?, bank_id=?, version=version+1 WHERE id=?",
        (account, bank, change["vendor_id"]),
    )
    db.execute(
        """UPDATE invoices SET vendor_version=?, version=version+1 WHERE id=? AND vendor_id=?
           AND account_mode='PINNED' AND candidate_account=? AND candidate_bank_id=?
           AND vendor_version=? AND status IN ('OPEN','QUEUED')""",
        (change["vendor_version"] + 1, change["invoice_id"], change["vendor_id"],
         account, bank, change["vendor_version"]),
    )
    db.execute(
        """INSERT INTO approvals (verification_id,request_id,request_version,approver_id,created_at,revision_id)
           VALUES (?,?,?,?,?,?)""",
        (verification["id"], change_id, change["version"], actor, now(), change["revision_id"]),
    )
    db.execute("UPDATE change_requests SET status='APPROVED' WHERE id=?", (change_id,))
    db.execute("UPDATE holds SET active=0 WHERE id=?", (change["hold_id"],))
    mark_outputs_stale(db)
    append_event(db, actor, "CHANGE_APPROVED", change_id, request_version=change["version"],
                 verification_id=verification["id"], vendor_id=change["vendor_id"],
                 vendor_version=change["vendor_version"] + 1, revision_id=change["revision_id"])
    for duplicate in duplicates:
        db.execute("UPDATE change_requests SET status='SUPERSEDED', version=version+1 WHERE id=?", (duplicate["id"],))
        db.execute("UPDATE holds SET active=0 WHERE id=?", (duplicate["hold_id"],))
        append_event(db, actor, "CHANGE_SUPERSEDED", duplicate["id"], approved_request_id=change_id,
                     revision_id=duplicate["revision_id"], approved_revision_id=change["revision_id"])
    return change_data(get_change(db, change_id))
