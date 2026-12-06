import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('CLERK','OWNER')),
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demo_meta (id INTEGER PRIMARY KEY CHECK(id=1));
CREATE TABLE IF NOT EXISTS vendors (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, verified_account TEXT NOT NULL,
    bank_id TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1 CHECK(version>0)
);
CREATE TABLE IF NOT EXISTS trusted_contacts (
    id TEXT PRIMARY KEY, vendor_id TEXT NOT NULL REFERENCES vendors(id), phone TEXT NOT NULL,
    verified_at TEXT NOT NULL, last_changed_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS invoices (
    id TEXT PRIMARY KEY, vendor_id TEXT NOT NULL REFERENCES vendors(id),
    buyer_id TEXT NOT NULL DEFAULT 'BUYER-DEMO', amount_minor INTEGER NOT NULL CHECK(amount_minor>0),
    currency TEXT NOT NULL DEFAULT 'MYR' CHECK(currency='MYR'),
    candidate_account TEXT, candidate_bank_id TEXT, vendor_version INTEGER,
    account_mode TEXT NOT NULL CHECK(account_mode IN ('VERIFIED_REFERENCE','PINNED')),
    version INTEGER NOT NULL DEFAULT 1 CHECK(version>0),
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN','QUEUED','PAID','CANCELLED')),
    CHECK((account_mode='PINNED' AND candidate_account IS NOT NULL AND candidate_bank_id IS NOT NULL
            AND vendor_version IS NOT NULL) OR
          (account_mode='VERIFIED_REFERENCE' AND candidate_account IS NULL AND candidate_bank_id IS NULL
            AND vendor_version IS NULL))
);
CREATE TABLE IF NOT EXISTS emails (
    id TEXT PRIMARY KEY, vendor_id TEXT REFERENCES vendors(id), invoice_id TEXT REFERENCES invoices(id),
    sender TEXT NOT NULL, reply_to TEXT, subject TEXT NOT NULL, body TEXT NOT NULL, received_at TEXT NOT NULL,
    analysis_token TEXT, analysis_started_at TEXT
);
CREATE TABLE IF NOT EXISTS invoice_evidence (
    id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL UNIQUE REFERENCES invoices(id),
    document_id TEXT NOT NULL, supplier_id TEXT, buyer_id TEXT, account TEXT, bank_id TEXT,
    source TEXT NOT NULL, validation_status TEXT NOT NULL, evidence_status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reader_results (
    email_id TEXT PRIMARY KEY REFERENCES emails(id), status TEXT NOT NULL, payload_json TEXT
);
CREATE TABLE IF NOT EXISTS holds (
    id TEXT PRIMARY KEY, vendor_id TEXT REFERENCES vendors(id), email_id TEXT REFERENCES emails(id),
    state TEXT NOT NULL CHECK(state IN ('HELD','REVIEW_REQUIRED')),
    reason TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS holds_scope ON holds(active, vendor_id);
CREATE TABLE IF NOT EXISTS change_requests (
    id TEXT PRIMARY KEY, vendor_id TEXT NOT NULL REFERENCES vendors(id),
    email_id TEXT NOT NULL REFERENCES emails(id), invoice_id TEXT REFERENCES invoices(id),
    hold_id TEXT NOT NULL UNIQUE REFERENCES holds(id), proposed_account TEXT NOT NULL, proposed_bank_id TEXT NOT NULL,
    vendor_version INTEGER NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    reason TEXT NOT NULL, supplied_contacts_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS changes_email ON change_requests(email_id);
CREATE TABLE IF NOT EXISTS verifications (
    id INTEGER PRIMARY KEY, request_id TEXT NOT NULL REFERENCES change_requests(id), request_version INTEGER NOT NULL,
    contact_id TEXT NOT NULL REFERENCES trusted_contacts(id), contact_version INTEGER NOT NULL,
    verifier_id TEXT NOT NULL REFERENCES users(id),
    confirmed_account TEXT, confirmed_bank_id TEXT, outcome TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY, verification_id INTEGER NOT NULL REFERENCES verifications(id),
    request_id TEXT NOT NULL UNIQUE REFERENCES change_requests(id), request_version INTEGER NOT NULL,
    approver_id TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY, actor_id TEXT NOT NULL, action TEXT NOT NULL, entity_id TEXT NOT NULL,
    details_json TEXT NOT NULL, timestamp TEXT NOT NULL, previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS payment_outputs (
    id TEXT PRIMARY KEY, type TEXT NOT NULL, snapshot_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('CURRENT','STALE')), generated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analysis_revisions (
    id TEXT PRIMARY KEY, snapshot_json TEXT NOT NULL, hold_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analysis_outcomes (
    revision_id TEXT PRIMARY KEY REFERENCES analysis_revisions(id),
    status TEXT NOT NULL, payload_json TEXT
);
CREATE TRIGGER IF NOT EXISTS analysis_revision_no_update
    BEFORE UPDATE ON analysis_revisions BEGIN SELECT RAISE(ABORT, 'Immutable analysis revision'); END;
CREATE TRIGGER IF NOT EXISTS analysis_revision_no_delete
    BEFORE DELETE ON analysis_revisions BEGIN SELECT RAISE(ABORT, 'Immutable analysis revision'); END;
CREATE TRIGGER IF NOT EXISTS analysis_outcome_no_update
    BEFORE UPDATE ON analysis_outcomes BEGIN SELECT RAISE(ABORT, 'Immutable analysis outcome'); END;
CREATE TRIGGER IF NOT EXISTS analysis_outcome_no_delete
    BEFORE DELETE ON analysis_outcomes BEGIN SELECT RAISE(ABORT, 'Immutable analysis outcome'); END;
CREATE TABLE IF NOT EXISTS contact_provenance (
    contact_id TEXT NOT NULL REFERENCES trusted_contacts(id), contact_version INTEGER NOT NULL,
    contact_json TEXT NOT NULL, recorded_at TEXT NOT NULL,
    PRIMARY KEY (contact_id, contact_version)
);
"""


REVISION_COLUMNS = {
    "emails": ("initial_hold_id",),
    "reader_results": ("revision_id",),
    "change_requests": ("revision_id",),
    "verifications": ("revision_id", "contact_snapshot"),
    "approvals": ("revision_id",),
}


def now():
    return datetime.now(UTC).isoformat()


def connect(path):
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize(path):
    db = connect(path)
    try:
        db.executescript(SCHEMA)
    finally:
        db.close()
    with transaction(path) as db:
        migrated = False
        for table, columns in REVISION_COLUMNS.items():
            existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            for column in columns:
                if column not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
                    migrated = True
        if migrated:
            db.execute("UPDATE payment_outputs SET status='STALE' WHERE status='CURRENT'")


@contextmanager
def transaction(path, *, write=True):
    db = connect(path)
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
