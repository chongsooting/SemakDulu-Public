import csv
import io
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from .audit import append_event, canonical
from .database import now
from .evidence import current_approval_reviews, record_approval_review
from .models import Account, ApiError, Bank, Eligibility


CSV_FIELDS = ("invoice_id", "vendor_id", "bank_id", "account", "currency", "amount_minor")
ACCOUNT = TypeAdapter(Account)
BANK = TypeAdapter(Bank)


def queue_rows(db, vendor_id=None):
    return db.execute(
        """SELECT i.*, v.verified_account, v.bank_id, v.version AS current_vendor_version,
                  e.account AS evidence_account, e.bank_id AS evidence_bank,
                  e.document_id, e.supplier_id AS evidence_supplier, e.buyer_id AS evidence_buyer,
                  e.evidence_status, e.source AS evidence_source, e.validation_status
           FROM invoices i JOIN vendors v ON v.id=i.vendor_id
           LEFT JOIN invoice_evidence e ON e.invoice_id=i.id
           WHERE i.status IN ('OPEN','QUEUED') AND (? IS NULL OR i.vendor_id=?) ORDER BY i.id""",
        (vendor_id, vendor_id),
    ).fetchall()


def classify_queue(db, *, approval_reviews=None):
    """Evaluate the open queue on a single database snapshot."""
    rows = queue_rows(db)
    holds = db.execute("SELECT vendor_id, state FROM holds WHERE active=1").fetchall()
    blocked = {(hold["vendor_id"], hold["state"]) for hold in holds}
    if approval_reviews is None:
        approval_reviews = current_approval_reviews(db)
    blocked.update((scope, "REVIEW_REQUIRED") for _, _, scopes in approval_reviews for scope in scopes)
    mismatched_vendors = {
        row["vendor_id"] for row in rows
        if row["account_mode"] == "PINNED" and row["vendor_version"] == row["current_vendor_version"]
        and not account_matches(row)
    }
    for row in rows:
        yield row, payment_state(row, blocked, mismatched_vendors)


def account_matches(row):
    try:
        ACCOUNT.validate_python(row["verified_account"], strict=True)
        BANK.validate_python(row["bank_id"], strict=True)
    except ValidationError:
        return False
    return row["account_mode"] == "VERIFIED_REFERENCE" or (
        row["candidate_account"], row["candidate_bank_id"]
    ) == (row["verified_account"], row["bank_id"])


def unresolved_discrepancy(row):
    return (not account_matches(row) or row["evidence_status"] == "CONFLICT"
            or (row["evidence_account"] is not None and row["evidence_account"] != row["verified_account"])
            or (row["evidence_bank"] is not None and row["evidence_bank"] != row["bank_id"]))


def consistent_invoice_evidence(row):
    if (row["evidence_source"], row["validation_status"]) != ("SIMULATED", "SIMULATED"):
        return False
    if (row["document_id"], row["evidence_supplier"], row["evidence_buyer"]) != (
        row["id"], row["vendor_id"], row["buyer_id"]
    ):
        return False
    account, bank = row["evidence_account"], row["evidence_bank"]
    if row["evidence_status"] == "UNAVAILABLE":
        return account is None and bank is None
    if row["evidence_status"] not in ("MATCH", "CONFLICT"):
        return False
    try:
        ACCOUNT.validate_python(account, strict=True)
        if bank is not None:
            BANK.validate_python(bank, strict=True)
    except ValidationError:
        return False
    matches = account == row["verified_account"] and bank in (None, row["bank_id"])
    return matches == (row["evidence_status"] == "MATCH")


def accepts_invoice_evidence(row):
    return row["evidence_status"] in ("MATCH", "UNAVAILABLE") and consistent_invoice_evidence(row)


def payment_state(row, blocked, mismatched_vendors):
    vendor = row["vendor_id"]
    if (vendor, "HELD") in blocked or (None, "HELD") in blocked or vendor in mismatched_vendors:
        return Eligibility.HELD
    if (vendor, "REVIEW_REQUIRED") in blocked or (None, "REVIEW_REQUIRED") in blocked:
        return Eligibility.REVIEW_REQUIRED
    if not account_matches(row):
        return Eligibility.HELD
    if row["account_mode"] == "PINNED" and row["vendor_version"] != row["current_vendor_version"]:
        return Eligibility.REVIEW_REQUIRED
    if not accepts_invoice_evidence(row):
        return Eligibility.REVIEW_REQUIRED
    return Eligibility.ELIGIBLE


def get_eligible_payments(db, *, actor=None):
    reviews = list(current_approval_reviews(db))
    if actor is not None:
        # Output routes run this under the same write transaction as snapshot generation or retrieval.
        changed = False
        for approved, current, scopes in reviews:
            if record_approval_review(db, approved, current, scopes, actor):
                changed = True
        if changed:
            mark_outputs_stale(db)
    return [
        {"invoice_id": row["id"], "vendor_id": row["vendor_id"], "bank_id": row["bank_id"],
         "account": row["verified_account"], "currency": row["currency"], "amount_minor": row["amount_minor"],
         "invoice_version": row["version"], "vendor_version": row["current_vendor_version"]}
        for row, state in classify_queue(db, approval_reviews=reviews) if state == Eligibility.ELIGIBLE
    ]


def mark_outputs_stale(db):
    db.execute("UPDATE payment_outputs SET status='STALE' WHERE status='CURRENT'")


def payment_output(db, kind, actor, output_id=None):
    """Return None for stale outputs so reconciliation can commit before HTTP 409."""
    if output_id:
        saved = db.execute("SELECT * FROM payment_outputs WHERE id=? AND type=?", (output_id, kind)).fetchone()
        if saved is None:
            raise ApiError(404, "NOT_FOUND", "Payment output was not found.")
        if saved["status"] != "CURRENT":
            return None
        payments = get_eligible_payments(db, actor=actor)
        current_status = db.execute("SELECT status FROM payment_outputs WHERE id=?", (output_id,)).fetchone()[0]
        if current_status != "CURRENT" or canonical(payments) != saved["snapshot_json"]:
            db.execute("UPDATE payment_outputs SET status='STALE' WHERE id=?", (output_id,))
            return None
        return {"output_id": output_id, "status": saved["status"],
                "generated_at": saved["generated_at"], "payments": payments}

    payments = get_eligible_payments(db, actor=actor)
    output_id = uuid4().hex
    generated_at = now()
    db.execute("INSERT INTO payment_outputs VALUES (?, ?, ?, 'CURRENT', ?)",
               (output_id, kind, canonical(payments), generated_at))
    append_event(db, actor, "PAYMENT_OUTPUT_GENERATED", output_id, type=kind, count=len(payments))
    return {"output_id": output_id, "status": "CURRENT", "generated_at": generated_at, "payments": payments}


def render_csv(payments):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(payments)
    return output.getvalue()
