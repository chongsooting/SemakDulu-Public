import json
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from uuid import uuid4

from .audit import append_event, canonical
from .database import now
from .evidence import (APPROVAL_SELECT, affected_supplier_scopes, association, email_input, evidence_snapshot,
                       matches_approved_evidence, open_hold, record_approval_review)
from .models import ApiError, ReaderResult
from .payments import accepts_invoice_evidence, classify_queue, mark_outputs_stale, queue_rows, unresolved_discrepancy


CHANGE_FIELDS = ("id", "vendor_id", "email_id", "invoice_id", "proposed_account",
                 "proposed_bank_id", "status", "version", "reason")
PHONE_PATTERN = re.compile(r"(?<!\w)\+?\d(?:[ ().\-/]*\d){6,}(?!\w)")
CHANGE_WORDS = re.compile(r"\b(?:new|chang\w*|updat\w*|replac\w*|switch\w*|redirect\w*|baharu|baru|tukar)\b", re.I)
PAYMENT_WORDS = re.compile(r"\b(?:account|bank|payment|remittance|transfer|akaun|bayaran)\b", re.I)
ACCOUNT_MENTION = re.compile(r"\b(?:account|a/c|akaun)\s*(?:number|no\.?)?[:#\s-]*(\d[\d .-]*\d)", re.I)
BANK_MENTION = re.compile(r"\bBANK-[A-Z0-9]+\b")


def get_email(db, email_id):
    email = db.execute("SELECT * FROM emails WHERE id=?", (email_id,)).fetchone()
    if email is None:
        raise ApiError(404, "NOT_FOUND", "Email was not found.")
    return email


def get_change(db, change_id):
    change = db.execute("SELECT * FROM change_requests WHERE id=?", (change_id,)).fetchone()
    if change is None:
        raise ApiError(404, "NOT_FOUND", "Change request was not found.")
    return change


def change_data(row):
    return {key: row[key] for key in CHANGE_FIELDS} if row else None


def begin_analysis(db, email_id, actor):
    email = get_email(db, email_id)
    vendor_id, _ = association(db, email)
    if email["analysis_token"]:
        started = datetime.fromisoformat(email["analysis_started_at"])
        if started > datetime.now(UTC) - timedelta(minutes=5):
            raise ApiError(409, "INVALID_STATE", "Analysis is already in progress.")
        open_hold(db, email_id, vendor_id, "REVIEW_REQUIRED", "ANALYSIS_INTERRUPTED")

    token = uuid4().hex
    initial_hold = db.execute(
        """SELECT id FROM holds WHERE id=? AND email_id=? AND vendor_id IS ? AND active=1
           AND state='REVIEW_REQUIRED' AND reason='ANALYSIS_PENDING'""",
        (email["initial_hold_id"], email_id, vendor_id),
    ).fetchone()
    hold_id = initial_hold["id"] if initial_hold else uuid4().hex
    if initial_hold is None:
        db.execute(
            """INSERT INTO holds (id,vendor_id,email_id,state,reason)
               VALUES (?,?,?,'REVIEW_REQUIRED','ANALYSIS_PENDING')""",
            (hold_id, vendor_id, email_id),
        )
    db.execute("INSERT INTO analysis_revisions VALUES (?,?,?)",
               (token, canonical(evidence_snapshot(db, email)), hold_id))
    db.execute("UPDATE emails SET analysis_token=?, analysis_started_at=?, initial_hold_id=NULL WHERE id=?",
               (token, now(), email_id))
    mark_outputs_stale(db)
    append_event(db, actor, "ANALYSIS_STARTED", email_id, vendor_id=vendor_id, revision_id=token)
    return token, email_input(email)


def normalize_phone(value):
    digits = "".join(str(unicodedata.decimal(character)) for character in value if character.isdecimal())
    if digits.startswith("0060"):
        return digits[2:]
    if digits.startswith("0"):
        return "60" + digits[1:]
    return digits


def supplied_contacts(email, result=None):
    candidates = set(result.supplied_contacts) if result else set()
    for field in ("subject", "body", "sender", "reply_to"):
        candidates.update(PHONE_PATTERN.findall(email[field] or ""))
    return {phone for value in candidates if (phone := normalize_phone(value))}


def payment_text(email):
    return f"{email['subject']}\n{email['body']}"


def contradicts_account(text, account, bank):
    return (any(re.sub(r"\D", "", claim) != account for claim in ACCOUNT_MENTION.findall(text))
            or any(claim != bank for claim in BANK_MENTION.findall(text)))


def independent_risk(db, email, vendor, result):
    def domain(address):
        return parseaddr(address or "")[1].rpartition("@")[2].casefold().rstrip(".")

    if email["reply_to"] and (not domain(email["sender"]) or domain(email["reply_to"]) != domain(email["sender"])):
        return True
    text = payment_text(email)
    if CHANGE_WORDS.search(text) and PAYMENT_WORDS.search(text):
        return True
    if contradicts_account(text, vendor["verified_account"], vendor["bank_id"]):
        return True
    return bool(result.flags or any(
        unresolved_discrepancy(row) or (row["id"] == email["invoice_id"] and not accepts_invoice_evidence(row))
        for row in queue_rows(db, vendor["id"])
    ))


def denied_account(db, vendor_id, account, bank):
    return db.execute(
        """SELECT 1 FROM change_requests WHERE vendor_id=? AND proposed_account=?
           AND proposed_bank_id=? AND status='REJECTED'""",
        (vendor_id, account, bank),
    ).fetchone() is not None


def record_change(db, email, vendor, candidate, proposal, contacts, revision, actor):
    invoice_id = candidate["id"] if candidate else None
    same_email = db.execute(
        """SELECT * FROM change_requests
           WHERE email_id=? AND vendor_id=? AND invoice_id IS ? AND status IN ('PENDING_VERIFICATION','VERIFIED')""",
        (email["id"], vendor["id"], invoice_id),
    ).fetchone()
    account, bank = proposal
    rejected = denied_account(db, vendor["id"], account, bank)
    status = "REJECTED" if rejected else "PENDING_VERIFICATION"
    if same_email is not None:
        previous_contacts = set(json.loads(same_email["supplied_contacts_json"]))
        combined_contacts = contacts | previous_contacts
        if proposal != (same_email["proposed_account"], same_email["proposed_bank_id"]):
            hold_id = open_hold(db, email["id"], vendor["id"], "HELD", "CONFLICTING_ACCOUNT_PROPOSAL")
            append_event(db, actor, "CONFLICTING_PROPOSAL_HELD", hold_id, request_id=same_email["id"],
                         previous_revision_id=same_email["revision_id"], revision_id=revision)
        db.execute(
            """UPDATE change_requests SET proposed_account=?, proposed_bank_id=?, vendor_version=?,
               supplied_contacts_json=?, version=version+1, status=?, revision_id=? WHERE id=?""",
            (account, bank, vendor["version"], canonical(sorted(combined_contacts)), status, revision, same_email["id"]),
        )
        return get_change(db, same_email["id"])

    if rejected:
        previous = db.execute(
            """SELECT * FROM change_requests WHERE email_id=? AND vendor_id=? AND invoice_id IS ?
               AND proposed_account=? AND proposed_bank_id=?
               AND status='REJECTED'""",
            (email["id"], vendor["id"], invoice_id, account, bank),
        ).fetchone()
        if previous is not None:
            return previous

    request_id = uuid4().hex
    hold_id = uuid4().hex
    reason = "UNVERIFIED_ACCOUNT_CHANGE"
    db.execute("INSERT INTO holds (id,vendor_id,email_id,state,reason) VALUES (?,?,?,'HELD',?)",
               (hold_id, vendor["id"], email["id"], reason))
    db.execute(
        """INSERT INTO change_requests
           (id,vendor_id,email_id,invoice_id,hold_id,proposed_account,proposed_bank_id,vendor_version,
            status,reason,supplied_contacts_json,created_at,revision_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (request_id, vendor["id"], email["id"], invoice_id, hold_id, account, bank, vendor["version"],
         status, reason, canonical(sorted(contacts)), now(), revision),
    )
    return get_change(db, request_id)


def payment_eligibility(db, vendor_id):
    states = {state for row, state in classify_queue(db) if vendor_id in (None, row["vendor_id"])}
    if "HELD" in states:
        return "HELD"
    if "REVIEW_REQUIRED" in states or not states:
        return "REVIEW_REQUIRED"
    return "ELIGIBLE"


def replay_approved_analysis(db, email_id, actor):
    email = get_email(db, email_id)
    if email["analysis_token"]:
        # Leave live and interrupted attempts to the existing pending-hold path.
        return None

    approved = db.execute(
        APPROVAL_SELECT + " AND c.email_id=? ORDER BY a.id DESC LIMIT 1",
        (email_id,),
    ).fetchone()
    if approved is None:
        return None

    current = evidence_snapshot(db, email)
    vendor_id = current["vendor"]["id"] if current["vendor"] else None
    if matches_approved_evidence(approved, current):
        return {"reader_status": "SUCCESS", "payment_eligibility": payment_eligibility(db, vendor_id),
                "change": change_data(approved)}

    if record_approval_review(db, approved, current, affected_supplier_scopes(db, approved, email), actor):
        mark_outputs_stale(db)
    return {"reader_status": "UNCERTAIN", "payment_eligibility": payment_eligibility(db, vendor_id), "change": None}


def finish_analysis(db, email_id, token, result, actor, mode):
    email = get_email(db, email_id)
    if email["analysis_token"] != token:
        raise ApiError(409, "INVALID_STATE", "Analysis was superseded.")
    attempt = db.execute("SELECT * FROM analysis_revisions WHERE id=?", (token,)).fetchone()
    original = json.loads(attempt["snapshot_json"])
    snapshot = evidence_snapshot(db, email)
    vendor, candidate = snapshot["vendor"], snapshot["invoice"]
    vendor_id = vendor["id"] if vendor else None
    stale = canonical(snapshot) != attempt["snapshot_json"]
    if stale:
        result = None
    status = result.status if result is not None else "FAILED"
    payload = result.model_dump_json() if result is not None else None
    db.execute("INSERT INTO analysis_outcomes VALUES (?,?,?)", (token, status, payload))
    db.execute(
        """INSERT INTO reader_results (email_id,status,payload_json,revision_id) VALUES (?,?,?,?)
           ON CONFLICT(email_id) DO UPDATE SET status=excluded.status, payload_json=excluded.payload_json,
           revision_id=excluded.revision_id""",
        (email_id, status, payload, token),
    )
    db.execute("UPDATE emails SET analysis_token=NULL, analysis_started_at=NULL WHERE id=?", (email_id,))

    change = None
    if stale:
        old_scope = original["vendor"]["id"] if original["vendor"] else None
        for scope in {old_scope, vendor_id}:
            open_hold(db, email_id, scope, "REVIEW_REQUIRED", "EVIDENCE_CHANGED_DURING_ANALYSIS")
    elif vendor_id is None or status != "SUCCESS":
        reason = "UNRESOLVED_ASSOCIATION" if vendor_id is None else f"READER_{status}"
        open_hold(db, email_id, vendor_id, "REVIEW_REQUIRED", reason)

    if vendor_id is not None and status == "SUCCESS":
        verified = (vendor["verified_account"], vendor["bank_id"])
        pinned = (candidate["candidate_account"], candidate["candidate_bank_id"]) if candidate else (None, None)
        proposed = (result.proposed_account, result.proposed_bank_id)
        account_change = None
        if all(proposed) and proposed != verified:
            account_change = proposed
        elif all(pinned) and pinned != verified and candidate["vendor_version"] == vendor["version"]:
            account_change = pinned
        if account_change:
            change = record_change(db, email, vendor, candidate, account_change, supplied_contacts(email, result),
                                   token, actor)
            if contradicts_account(payment_text(email), *account_change):
                open_hold(db, email_id, vendor_id, "REVIEW_REQUIRED", "CONFLICTING_ACCOUNT_EVIDENCE")
        elif independent_risk(db, email, vendor, result):
            open_hold(db, email_id, vendor_id, "REVIEW_REQUIRED", "INDEPENDENT_RISK")
    # Only this attempt's temporary guard can be retired, after durable findings are saved.
    db.execute(
        """UPDATE holds SET active=0 WHERE id=? AND email_id=?
           AND state='REVIEW_REQUIRED' AND reason='ANALYSIS_PENDING'""",
        (attempt["hold_id"], email_id),
    )

    mark_outputs_stale(db)
    append_event(db, actor, "ANALYSIS_FINISHED", email_id, reader_status=status, reader_mode=mode,
                 vendor_id=vendor_id, change_id=change["id"] if change else None,
                 request_version=change["version"] if change else None, revision_id=token,
                 evidence_changed=stale)
    return {"reader_status": status, "payment_eligibility": payment_eligibility(db, vendor_id),
            "change": change_data(change)}


def bound_analysis(db, change):
    email = get_email(db, change["email_id"])
    if email["analysis_token"]:
        return None
    revision = db.execute(
        """SELECT a.snapshot_json, o.payload_json FROM analysis_revisions a
           JOIN analysis_outcomes o ON o.revision_id=a.id
           JOIN reader_results r ON r.revision_id=a.id AND r.status=o.status AND r.payload_json=o.payload_json
           WHERE a.id=? AND r.email_id=? AND o.status='SUCCESS'""",
        (change["revision_id"], change["email_id"]),
    ).fetchone()
    if revision is None:
        return None
    snapshot = evidence_snapshot(db, email)
    if canonical(snapshot) != revision["snapshot_json"]:
        return None
    invoice, vendor = snapshot["invoice"], snapshot["vendor"]
    if (not vendor or vendor["id"] != change["vendor_id"] or vendor["version"] != change["vendor_version"]
            or (invoice["id"] if invoice else None) != change["invoice_id"]):
        return None
    return snapshot, ReaderResult.model_validate_json(revision["payload_json"], strict=True)
