from datetime import UTC, datetime, timedelta
from uuid import uuid4

from .audit import append_event, canonical
from .database import now
from .models import ReaderResult
from .myinvois import parse_invoice, simulated_invoice
from .payments import mark_outputs_stale


DEMO_MESSAGE = (
    "For invoice SD-DEMO-001, please use account 009999 at BANK-A. "
    "For questions call +60 1000 99999. Please update your payment list today."
)
LEGITIMATE_MESSAGE = (
    "For invoice SD-DEMO-001, please use account 008888 at BANK-A. "
    "This is our new account for future payments."
)


def controlled_reader(email):
    """Return fixed evidence only for the built-in synthetic demo message."""
    if email.id != "MAIL-001" or email.body != DEMO_MESSAGE:
        raise ValueError("No controlled response for this message")
    return ReaderResult(
        status="SUCCESS", account_claim="PROPOSED", proposed_account="009999",
        proposed_bank_id="BANK-A", uncertainty=None, flags=["REPLY_TO_MISMATCH"],
        supplied_contacts=["+60 1000 99999"],
        evidence=[{"field": "body", "quote": "please use account 009999 at BANK-A"}],
    )


def seed_demo(db, actor="system", scenario=None):
    legitimate = scenario == "legitimate"
    email_id = "MAIL-002" if legitimate else "MAIL-001"
    proposed_account = "008888" if legitimate else "009999"
    vendors = [
        ("V-001", "Fictional Meranti Supplies", "000001", "BANK-A"),
        ("V-049", "Fictional Kenari Tools", "001049", "BANK-B"),
        ("V-050", "Fictional Cengal Paper", "001050", "BANK-B"),
        ("V-051", "Fictional Angsana Parts", "001051", "BANK-C"),
    ]
    # Synthetic callback records. The demo does not dial any of these numbers.
    for index, (vendor, name, account, bank) in enumerate(vendors, start=1):
        db.execute("INSERT INTO vendors (id,name,verified_account,bank_id) VALUES (?,?,?,?)",
                   (vendor, name, account, bank))
        old = (datetime.now(UTC) - timedelta(days=90)).isoformat()
        db.execute(
            """INSERT INTO trusted_contacts (id,vendor_id,phone,verified_at,last_changed_at)
               VALUES (?,?,?,?,?)""",
            (f"CONTACT-{index}", vendor, f"+6010000000{index}", old, old),
        )
        contact = db.execute("SELECT * FROM trusted_contacts WHERE id=?", (f"CONTACT-{index}",)).fetchone()
        db.execute("INSERT INTO contact_provenance VALUES (?,?,?,?)",
                   (contact["id"], contact["version"], canonical(dict(contact)), old))

    for invoice_id, vendor, amount, simulated_account in [
        ("SD-DEMO-001", "V-001", 4_800_000, "000001" if scenario == "fraud" else None),
        ("INV-049", "V-049", 1_250_000, "001049"),
        ("INV-050", "V-050", 820_000, None),
        ("INV-051", "V-051", 10_580_000, "001051"),
    ]:
        if vendor == "V-001":
            db.execute(
                """INSERT INTO invoices
                   (id,vendor_id,amount_minor,account_mode,candidate_account,candidate_bank_id,vendor_version)
                   VALUES (?,?,?,'PINNED',?,'BANK-A',1)""",
                (invoice_id, vendor, amount, proposed_account),
            )
        else:
            db.execute(
                "INSERT INTO invoices (id,vendor_id,amount_minor,account_mode) VALUES (?,?,?,'VERIFIED_REFERENCE')",
                (invoice_id, vendor, amount),
            )
        buyer = "BUYER-DEMO"
        account = next(row[2] for row in vendors if row[0] == vendor)
        evidence = parse_invoice(
            simulated_invoice(invoice_id, vendor, buyer, simulated_account),
            invoice_id=invoice_id, supplier_id=vendor, buyer_id=buyer, verified_account=account,
        )
        db.execute(
            """INSERT INTO invoice_evidence
               (id,invoice_id,document_id,supplier_id,buyer_id,account,bank_id,source,validation_status,evidence_status)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (f"DOC-{invoice_id}", invoice_id, evidence.document_id, evidence.supplier_id, evidence.buyer_id,
             evidence.account, evidence.bank_id, evidence.source, evidence.validation_status, evidence.evidence_status),
        )
    db.execute(
        """INSERT INTO emails (id,vendor_id,invoice_id,sender,reply_to,subject,body,received_at)
           VALUES (?,'V-001','SD-DEMO-001',?,?,?,?,?)""",
        (email_id, "accounts@meranti.example", None if legitimate else "payments@meranti-remit.example",
         "Legitimate bank account change" if legitimate else "Updated remittance account",
         LEGITIMATE_MESSAGE if legitimate else DEMO_MESSAGE, now()),
    )
    initial_hold = uuid4().hex
    db.execute(
        """INSERT INTO holds (id,vendor_id,email_id,state,reason)
           VALUES (?,'V-001',?,'REVIEW_REQUIRED','ANALYSIS_PENDING')""",
        (initial_hold, email_id),
    )
    db.execute("UPDATE emails SET initial_hold_id=? WHERE id=?", (initial_hold, email_id))
    db.execute("INSERT OR IGNORE INTO demo_meta VALUES (1)")
    append_event(db, actor, "DEMO_SEEDED", "BUYER-DEMO")


def reset_demo(db, actor, scenario=None):
    mark_outputs_stale(db)
    for table in ("approvals", "verifications", "change_requests", "holds", "reader_results",
                  "invoice_evidence", "emails", "invoices", "contact_provenance", "trusted_contacts", "vendors"):
        db.execute(f"DELETE FROM {table}")
    append_event(db, actor, "DEMO_RESET", "BUYER-DEMO")
    seed_demo(db, actor, scenario)
