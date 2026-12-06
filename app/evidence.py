import json
from uuid import uuid4

from .audit import append_event, canonical
from .models import ReaderInput


EMAIL_FIELDS = tuple(ReaderInput.model_fields)
APPROVED_EVIDENCE_CHANGED = "APPROVED_EVIDENCE_CHANGED"
APPROVAL_SELECT = """
    SELECT c.*, r.snapshot_json, v.verified_account AS current_account, v.bank_id AS current_bank
    FROM approvals a
    JOIN change_requests c ON c.id=a.request_id AND c.version=a.request_version
    JOIN vendors v ON v.id=c.vendor_id
    LEFT JOIN analysis_revisions r ON r.id=a.revision_id AND r.id=c.revision_id
    WHERE c.status='APPROVED'
"""


def email_input(row):
    return ReaderInput(**{key: row[key] for key in EMAIL_FIELDS})


def association(db, email):
    candidate = None
    if email["invoice_id"] is not None:
        candidate = db.execute("SELECT * FROM invoices WHERE id=?", (email["invoice_id"],)).fetchone()
        if candidate is None or email["vendor_id"] not in (None, candidate["vendor_id"]):
            return None, None
    vendor_id = email["vendor_id"] or (candidate["vendor_id"] if candidate else None)
    return vendor_id, candidate


def evidence_snapshot(db, email):
    vendor_id, invoice = association(db, email)
    vendor = db.execute("SELECT * FROM vendors WHERE id=?", (vendor_id,)).fetchone()
    document = db.execute("SELECT * FROM invoice_evidence WHERE invoice_id=?",
                          (invoice["id"] if invoice else None,)).fetchone()
    return {
        "email": email_input(email).model_dump(),
        "vendor": dict(vendor) if vendor else None,
        "invoice": dict(invoice) if invoice else None,
        "document": dict(document) if document else None,
    }


def approved_evidence(approved):
    if approved["snapshot_json"] is None:
        return None
    snapshot = json.loads(approved["snapshot_json"])
    invoice = snapshot["invoice"]
    # Account approval itself advances the originating, matching pinned invoice.
    if (invoice and invoice["account_mode"] == "PINNED" and invoice["status"] in ("OPEN", "QUEUED")
            and (invoice["id"], invoice["vendor_id"], invoice["candidate_account"],
                 invoice["candidate_bank_id"], invoice["vendor_version"]) == (
                    approved["invoice_id"], approved["vendor_id"], approved["proposed_account"],
                    approved["proposed_bank_id"], approved["vendor_version"],
                 )):
        invoice["version"] += 1
        invoice["vendor_version"] += 1
    return snapshot


def matches_approved_evidence(approved, current):
    original = approved_evidence(approved)
    vendor = current["vendor"]
    return bool(original and original["vendor"] and vendor and vendor["id"] == approved["vendor_id"]
                and vendor["name"] == original["vendor"]["name"]
                and all(current[key] == original[key] for key in ("email", "invoice", "document")))


def affected_supplier_scopes(db, approved, email):
    scopes = {approved["vendor_id"]}
    if email is None:
        return scopes | {None}

    current = {email["vendor_id"]} if email["vendor_id"] is not None else set()
    linked = db.execute("SELECT vendor_id FROM invoices WHERE id=?", (email["invoice_id"],)).fetchone()
    if linked:
        current.add(linked["vendor_id"])
    scopes.update(current or {None})
    invoice_ids = {email["invoice_id"], approved["invoice_id"]}
    # Follow the approved document's stable ID even if it moved to a different invoice.
    original = approved_evidence(approved)
    document = original["document"] if original else None
    documents = db.execute(
        """SELECT e.invoice_id, e.document_id, v.id AS supplier_scope
           FROM invoice_evidence e LEFT JOIN vendors v ON v.id=e.supplier_id
           WHERE e.invoice_id IN (?,?) OR e.id=?""",
        (email["invoice_id"], approved["invoice_id"], document["id"] if document else None),
    )
    for document in documents:
        invoice_ids.update((document["invoice_id"], document["document_id"]))
        if document["supplier_scope"]:
            scopes.add(document["supplier_scope"])
    for invoice_id in invoice_ids - {None}:
        invoice = db.execute("SELECT vendor_id FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        if invoice:
            scopes.add(invoice["vendor_id"])
    return scopes


def current_approval_reviews(db):
    # A change based on vendor version N only authorizes version N+1.
    approved_requests = db.execute(
        APPROVAL_SELECT + " AND c.vendor_version + 1=v.version ORDER BY a.id DESC"
    ).fetchall()
    checked = set()
    for approved in approved_requests:
        if approved["vendor_id"] in checked:
            continue
        checked.add(approved["vendor_id"])
        email = db.execute("SELECT * FROM emails WHERE id=?", (approved["email_id"],)).fetchone()
        current = evidence_snapshot(db, email) if email is not None else None
        master_matches = (approved["current_account"], approved["current_bank"]) == (
            approved["proposed_account"], approved["proposed_bank_id"],
        )
        if current is None or not master_matches or not matches_approved_evidence(approved, current):
            yield approved, current, affected_supplier_scopes(db, approved, email)


def open_hold(db, email_id, vendor_id, state, reason):
    match = db.execute(
        """SELECT id FROM holds WHERE active=1 AND email_id IS ? AND vendor_id IS ? AND state=? AND reason=?""",
        (email_id, vendor_id, state, reason),
    ).fetchone()
    if match is not None:
        return match["id"]
    hold_id = uuid4().hex
    db.execute("INSERT INTO holds (id,vendor_id,email_id,state,reason) VALUES (?,?,?,?,?)",
               (hold_id, vendor_id, email_id, state, reason))
    return hold_id


def record_approval_review(db, approved, current, scopes, actor):
    email_id = approved["email_id"] if current is not None else None
    reviewed = {
        row["vendor_id"] for row in db.execute(
            """SELECT vendor_id FROM holds WHERE email_id IS ? AND active=1
               AND state='REVIEW_REQUIRED' AND reason=?""",
            (email_id, APPROVED_EVIDENCE_CHANGED),
        )
    }
    new_scopes = scopes - reviewed
    if not new_scopes:
        return False

    # Record the observed evidence without inventing a Reader outcome or modifying the approved revision.
    hold_ids = [open_hold(db, email_id, scope, "REVIEW_REQUIRED", APPROVED_EVIDENCE_CHANGED)
                for scope in sorted(new_scopes, key=lambda value: (value is not None, value or ""))]
    observed_revision = uuid4().hex
    db.execute("INSERT INTO analysis_revisions VALUES (?,?,?)",
               (observed_revision, canonical(current), hold_ids[0]))
    append_event(db, actor, "APPROVED_EVIDENCE_REVIEW_REQUIRED", approved["email_id"],
                 request_id=approved["id"], revision_id=approved["revision_id"],
                 observed_revision_id=observed_revision, hold_ids=hold_ids)
    return True
