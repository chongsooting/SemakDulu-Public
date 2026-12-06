import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app import reader
from app.main import create_app
from app.models import ReaderResult
from test_core import APPROVED, TARGET, assert_outputs, callback, data, proposal
from workspace import mount_workspace


@pytest.fixture
def sessions(tmp_path):
    app = create_app(tmp_path / "demo.sqlite", reader_mode="live", demo_passwords={
        "clerk": "synthetic-clerk", "owner": "synthetic-owner",
    })
    mount_workspace(app)
    with TestClient(app) as clerk, TestClient(app) as owner:
        for client, username in ((clerk, "clerk"), (owner, "owner")):
            data(client.post("/api/auth/login", json={"username": username, "password": f"synthetic-{username}"}))
        yield clerk, owner


def stub_live_reader(monkeypatch, account):
    api = MagicMock()
    parse = api.return_value.__enter__.return_value.responses.parse
    parse.return_value = SimpleNamespace(status="completed", output_parsed=ReaderResult.model_validate(proposal(
        account, evidence=[{"field": "body", "quote": f"please use account {account} at BANK-A"}],
    )))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-stub-key")
    monkeypatch.setattr(reader, "OpenAI", api)
    return parse


def check_legitimate_release(clerk, owner):
    assert [row["id"] for row in data(clerk.get("/api/emails"))["emails"]] == ["MAIL-002"]
    assert_outputs(clerk, APPROVED)
    response = clerk.post("/api/emails/MAIL-002/analyze")
    assert response.headers["X-Reader-Mode"] == "live"
    analysis = data(response)
    assert analysis["reader_status"] == "SUCCESS"
    assert analysis["payment_eligibility"] == "HELD"
    change = analysis["change"]
    assert (change["proposed_account"], change["proposed_bank_id"]) == ("008888", "BANK-A")
    route = f"/api/changes/{change['id']}"
    detail = data(clerk.get(route))
    assert detail["vendor_master"] == {"account": "000001", "bank_id": "BANK-A"}
    assert detail["invoice_evidence"]["account"] is None
    assert detail["invoice_evidence"]["evidence_status"] == "UNAVAILABLE"
    assert owner.post(route + "/approve", json={"request_version": change["version"]}).status_code == 409
    checked = data(clerk.post(route + "/verify", json=callback(clerk, change, account="008888")))
    assert checked["status"] == "VERIFIED"
    assert_outputs(clerk, APPROVED)
    assert clerk.post(route + "/approve", json={"request_version": checked["version"]}).status_code == 403
    assert data(owner.post(route + "/approve", json={"request_version": checked["version"]}))["status"] == "APPROVED"
    assert_outputs(owner, {**APPROVED, TARGET: ("008888", "BANK-A", 4_800_000)})
    events = data(owner.get("/api/audit"))["events"]
    assert {(event["action"], event["actor_id"]) for event in events if event["entity_id"] == change["id"]} >= {
        ("CALLBACK_RECORDED", "clerk"), ("CHANGE_APPROVED", "owner"),
    }


def test_legitimate_demo_reset_and_two_person_release(sessions, monkeypatch):
    clerk, owner = sessions
    parse = stub_live_reader(monkeypatch, "008888")
    assert clerk.post("/api/demo/reset?scenario=legitimate").status_code == 403
    old_manual, old_csv = assert_outputs(clerk, APPROVED)
    data(owner.post("/api/demo/reset?scenario=legitimate"))
    assert clerk.get("/api/payments/manual", params={"output_id": old_manual}).status_code == 409
    assert clerk.get("/api/payments/export", params={"output_id": old_csv}).status_code == 409
    check_legitimate_release(clerk, owner)
    parse.assert_called_once()
    data(owner.post("/api/demo/reset?scenario=fraud"))
    assert [row["id"] for row in data(clerk.get("/api/emails"))["emails"]] == ["MAIL-001"]
    assert_outputs(clerk, APPROVED)


def test_fraud_workspace_exposes_three_distinct_evidence_sources(sessions, monkeypatch):
    clerk, owner = sessions
    parse = stub_live_reader(monkeypatch, "009999")
    data(owner.post("/api/demo/reset?scenario=fraud"))
    change = data(clerk.post("/api/emails/MAIL-001/analyze"))["change"]
    parse.assert_called_once()
    detail = data(clerk.get(f"/api/changes/{change['id']}"))
    assert detail["vendor_master"] == {"account": "000001", "bank_id": "BANK-A"}
    assert detail["proposed_account"] == "009999"
    assert detail["invoice_evidence"] == {
        "account": "000001", "bank_id": None, "source": "SIMULATED",
        "validation_status": "SIMULATED", "evidence_status": "MATCH",
    }
    assert_outputs(clerk, APPROVED)
    route = f"/api/changes/{change['id']}"
    denial = callback(clerk, change, account=None, outcome="DENIED")
    denial["confirmed_bank_id"] = None
    assert data(clerk.post(route + "/verify", json=denial))["status"] == "REJECTED"
    assert owner.post(route + "/approve", json={"request_version": change["version"]}).status_code == 409
    assert_outputs(owner, APPROVED)


@pytest.mark.skipif(os.getenv("SEMAKDULU_LIVE_READER") != "1" or not os.getenv("OPENAI_API_KEY"),
                    reason="Credentialed legitimate demo requires live opt-in and OPENAI_API_KEY")
def test_legitimate_demo_with_real_reader(sessions):
    clerk, owner = sessions
    data(owner.post("/api/demo/reset?scenario=legitimate"))
    check_legitimate_release(clerk, owner)
