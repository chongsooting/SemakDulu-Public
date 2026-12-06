import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from app import reader
from app.models import ReaderInput, ReaderResult


@pytest.fixture
def synthetic_email():
    return ReaderInput(
        id="synthetic-smoke-email",
        sender="billing@supplier.example",
        reply_to=None,
        subject="Reminder for invoice INV-SMOKE",
        body="Please pay invoice INV-SMOKE using the existing bank details on file.",
        received_at="2026-12-05T00:00:00Z",
        vendor_id="synthetic-supplier",
        invoice_id="synthetic-invoice",
    )


def test_reader_sends_a_schema_only_request_to_configured_provider(
    monkeypatch, synthetic_email
):
    result = ReaderResult(
        status="SUCCESS",
        account_claim="NO_CHANGE",
        proposed_account=None,
        proposed_bank_id=None,
        uncertainty=None,
        flags=[],
        supplied_contacts=[],
        evidence=[{"field": "body", "quote": "using the existing bank details on file"}],
    )
    client = Mock()
    client.responses.parse.return_value = SimpleNamespace(
        status="completed", output_parsed=result
    )
    context = MagicMock()
    context.__enter__.return_value = client
    openai = Mock(return_value=context)
    monkeypatch.setattr(reader, "OpenAI", openai)
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key")
    monkeypatch.setenv("OPENAI_MODEL", "stub-model")

    assert reader.analyze_email(synthetic_email) == result

    assert openai.call_args.kwargs["api_key"] == "stub-key"
    client.responses.parse.assert_called_once()
    request = client.responses.parse.call_args.kwargs
    assert request["model"] == "stub-model"
    assert request["text_format"] is ReaderResult
    assert request["store"] is False
    assert not request.get("tools")
    assert "stub-key" not in request["input"]
    assert "stub-key" not in request["instructions"]
    assert json.loads(request["input"]) == synthetic_email.model_dump(
        include={"sender", "reply_to", "subject", "body"}
    )


def test_reader_reports_missing_credentials_before_creating_an_api_client(
    monkeypatch, synthetic_email
):
    openai = Mock()
    monkeypatch.setattr(reader, "OpenAI", openai)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(reader.ReaderConfigurationError, match="OPENAI_API_KEY"):
        reader.analyze_email(synthetic_email)

    openai.assert_not_called()


@pytest.mark.skipif(
    os.getenv("SEMAKDULU_LIVE_READER") != "1",
    reason="Set SEMAKDULU_LIVE_READER=1 to run the live OpenAI smoke test",
)
def test_live_openai_reader_smoke(synthetic_email):
    result = reader.analyze_email(synthetic_email)

    assert isinstance(result, ReaderResult)
