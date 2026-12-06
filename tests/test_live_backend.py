import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from openai import OpenAIError

from app import reader
from app.database import now, transaction
from app.main import create_app
from app.models import ReaderResult
from test_core import APPROVED, FRAUD, TARGET, assert_outputs, data


live = pytest.mark.skipif(
    os.getenv("SEMAKDULU_LIVE_READER") != "1" or not os.getenv("OPENAI_API_KEY", "").strip(),
    reason="Live backend smoke requires SEMAKDULU_LIVE_READER=1 and OPENAI_API_KEY",
)


@pytest.fixture
def live_backend(tmp_path):
    path = tmp_path / "live-backend.sqlite"
    password = "synthetic-test-password"
    app = create_app(path, reader_mode="live", demo_passwords={"clerk": password})
    with TestClient(app) as client:
        data(client.post("/api/auth/login", json={"username": "clerk", "password": password}))
        yield path, client


def add_normal_email(path):
    with transaction(path) as db:
        db.execute(
            """INSERT INTO emails (id,vendor_id,invoice_id,sender,subject,body,received_at)
               VALUES ('MAIL-NORMAL','V-049','INV-049','billing@supplier.example',?,?,?)""",
            ("Reminder for invoice INV-049",
             "Please pay invoice INV-049 using the existing bank details on file.", now()),
        )


@live
def test_live_normal_email_through_authenticated_backend(live_backend):
    path, client = live_backend
    add_normal_email(path)
    response = client.post("/api/emails/MAIL-NORMAL/analyze")
    assert data(response) == {"reader_status": "SUCCESS", "payment_eligibility": "ELIGIBLE", "change": None}
    assert response.headers["X-Reader-Mode"] == "live"
    with transaction(path, write=False) as db:
        payload = db.execute(
            "SELECT payload_json FROM reader_results WHERE email_id='MAIL-NORMAL'",
        ).fetchone()[0]
    result = ReaderResult.model_validate_json(payload)
    assert result.account_claim == "NO_CHANGE"
    assert result.evidence
    assert_outputs(client, APPROVED)


@live
def test_live_account_change_holds_both_payment_outputs(live_backend):
    path, client = live_backend
    response = client.post(f"/api/emails/{FRAUD}/analyze")
    observed = data(response)
    assert response.headers["X-Reader-Mode"] == "live"
    assert observed["reader_status"] == "SUCCESS"
    assert observed["payment_eligibility"] == "HELD"
    assert observed["change"]["invoice_id"] == TARGET
    assert observed["change"]["proposed_account"] == "009999"
    assert observed["change"]["proposed_bank_id"] == "BANK-A"
    with transaction(path, write=False) as db:
        assert db.execute(
            "SELECT 1 FROM holds WHERE email_id=? AND state='HELD' AND active=1", (FRAUD,),
        ).fetchone()
        payload = db.execute("SELECT payload_json FROM reader_results WHERE email_id=?", (FRAUD,)).fetchone()[0]
    assert json.loads(payload)["account_claim"] == "PROPOSED"
    assert_outputs(client, APPROVED)


@pytest.mark.parametrize("failure", ["provider", "invalid_evidence"])
def test_live_reader_path_fails_closed_with_stubbed_provider(live_backend, monkeypatch, failure):
    path, client = live_backend
    add_normal_email(path)
    manual_id, csv_id = assert_outputs(client, APPROVED)
    provider = Mock()
    if failure == "provider":
        provider.responses.parse.side_effect = OpenAIError("Synthetic provider failure")
    else:
        provider.responses.parse.return_value = SimpleNamespace(
            status="completed",
            output_parsed=ReaderResult(
                status="SUCCESS", account_claim="NO_CHANGE", proposed_account=None, proposed_bank_id=None,
                uncertainty=None, flags=[], supplied_contacts=[],
                evidence=[{"field": "body", "quote": "This excerpt is absent from the email."}],
            ),
        )
    context = MagicMock()
    context.__enter__.return_value = provider
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-stub-key")
    monkeypatch.setattr(reader, "OpenAI", Mock(return_value=context))

    response = client.post("/api/emails/MAIL-NORMAL/analyze")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "READER_UNAVAILABLE"
    provider.responses.parse.assert_called_once()
    with transaction(path, write=False) as db:
        assert db.execute(
            """SELECT 1 FROM holds WHERE email_id='MAIL-NORMAL' AND vendor_id='V-049'
               AND state='REVIEW_REQUIRED' AND reason='READER_FAILED' AND active=1"""
        ).fetchone()
        assert db.execute("SELECT status FROM reader_results WHERE email_id='MAIL-NORMAL'").fetchone()[0] == "FAILED"
    assert client.get("/api/payments/manual", params={"output_id": manual_id}).status_code == 409
    assert client.get("/api/payments/export", params={"output_id": csv_id}).status_code == 409
    assert_outputs(client, {key: value for key, value in APPROVED.items() if key != "INV-049"})
