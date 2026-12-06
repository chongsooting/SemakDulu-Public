from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app import reader
from app.main import create_app
from app.models import ReaderResult
from test_core import APPROVED, FRAUD, TARGET, assert_outputs, callback, data, proposal
from workspace import mount_workspace


def test_workspace_live_reader_and_held_payments(tmp_path, monkeypatch):
    backend = create_app(
        tmp_path / "workspace.sqlite", reader_mode="live",
        demo_passwords={"clerk": "workspace-test-clerk", "owner": "workspace-test-owner"},
    )
    mount_workspace(backend)
    mock_openai = MagicMock()
    parse = mock_openai.return_value.__enter__.return_value.responses.parse
    parse.return_value = SimpleNamespace(
        status="completed",
        output_parsed=ReaderResult.model_validate(proposal(
            evidence=[{"field": "body", "quote": "please use account 009999 at BANK-A"}],
        )),
    )
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-workspace-test-key")
    monkeypatch.setattr(reader, "OpenAI", mock_openai)

    with TestClient(backend) as clerk, TestClient(backend) as owner:
        home = clerk.get("/")
        assert home.url.path == "/workspace/"
        assert 'name="username"' in home.text
        assert clerk.get("/workspace/app.js").status_code == 200
        assert clerk.get("/workspace/style.css").status_code == 200
        assert clerk.get("/api/payments/manual").status_code == 401

        for client, username in ((clerk, "clerk"), (owner, "owner")):
            identity = data(client.post("/api/auth/login", json={
                "username": username, "password": f"workspace-test-{username}",
            }))
            assert identity["role"] == username.upper()

        analysis = clerk.post(f"/api/emails/{FRAUD}/analyze")
        assert analysis.headers["X-Reader-Mode"] == "live"
        parse.assert_called_once()
        result = data(analysis)
        assert result["payment_eligibility"] == "HELD"
        change = result["change"]
        assert change["invoice_id"] == TARGET
        assert_outputs(clerk, APPROVED)

        endpoint = f"/api/changes/{change['id']}"
        denied = callback(clerk, change, account=None, outcome="DENIED")
        denied["confirmed_bank_id"] = None
        assert data(clerk.post(f"{endpoint}/verify", json=denied))["status"] == "REJECTED"
        assert owner.post(f"{endpoint}/approve", json={"request_version": change["version"]}).status_code == 409
        assert_outputs(owner, APPROVED)
