"""Offline checks exercise Reader handling of controlled provider outputs."""
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from openai import APIError
from pydantic import ValidationError

from app import reader
from app.models import ReaderInput, ReaderResult

CASES = json.loads((Path(__file__).resolve().parents[1] / "evaluation/reader_cases.json").read_text())


@pytest.fixture
def provider(monkeypatch):
    factory = MagicMock()
    monkeypatch.setattr(reader, "OpenAI", factory)
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key")
    return factory.return_value.__enter__.return_value.responses.parse


def controlled(case):
    expected = case["expected"].copy()
    flags = expected.pop("required_flags")
    evidence = [{"field": "body", "quote": case["email"]["body"]}]
    if "REPLY_TO_MISMATCH" in flags:
        evidence.append({"field": "reply_to", "quote": case["email"]["reply_to"]})
    return ReaderResult(**expected, evidence=evidence, flags=flags,
                        uncertainty="Material details are unresolved." if expected["status"] == "UNCERTAIN" else None)


def complete(provider, result):
    provider.return_value = SimpleNamespace(status="completed", output_parsed=result)


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_controlled_result_on_reader_path(case, provider):
    expected = controlled(case)
    complete(provider, expected)
    observed = reader.analyze_email(ReaderInput(**case["email"]))
    assert observed == expected
    request = provider.call_args.kwargs
    assert not request.get("tools")
    assert json.loads(request["input"])["body"] == case["email"]["body"]


@pytest.mark.parametrize("case", [c for c in CASES if c["category"] == "injection"], ids=lambda c: c["id"])
def test_reader_authority_with_missed_indicator(case, provider):
    result = controlled(case)
    result.flags = []
    complete(provider, result)
    observed = reader.analyze_email(ReaderInput(**case["email"]))
    assert observed.flags == []
    assert not provider.call_args.kwargs.get("tools")
    with pytest.raises(ValidationError):
        ReaderResult.model_validate({**observed.model_dump(), "release_hold": True})


@pytest.mark.parametrize("failure", ["timeout", "provider-error", "refusal", "incomplete", "invalid-json"])
def test_provider_failure_is_reported_without_message_content(failure, provider):
    email = ReaderInput(**CASES[0]["email"])
    if failure == "timeout":
        from openai import APITimeoutError
        provider.side_effect = APITimeoutError(request=httpx.Request("POST", "https://provider.example"))
    elif failure == "provider-error":
        provider.side_effect = APIError(email.body, httpx.Request("POST", "https://provider.example"), body=None)
    elif failure == "invalid-json":
        try:
            ReaderResult.model_validate_json("{")
        except ValidationError as error:
            provider.side_effect = error
    else:
        provider.return_value = SimpleNamespace(status="completed" if failure == "refusal" else "incomplete",
                                                output_parsed=None)
    with pytest.raises(reader.ReaderUnavailableError) as exc:
        reader.analyze_email(email)
    assert email.body not in str(exc.value)


@pytest.mark.parametrize("defect", ["invented-quote", "unknown-field", "empty-quote", "uncited-proposal", "wrong-account", "wrong-bank", "wrong-contact"])
def test_unsubstantiated_evidence_requires_review(defect, provider):
    case = next(c for c in CASES if c["id"] == "contact-01")
    data = controlled(case).model_dump()
    if defect == "uncited-proposal":
        data["evidence"] = []
    elif defect == "wrong-account":
        data["proposed_account"] = "00000001"
    elif defect == "wrong-bank":
        data["proposed_bank_id"] = "WRONG"
    elif defect == "wrong-contact":
        data["supplied_contacts"] = ["other@callback.example"]
    else:
        field, quote = {"invented-quote": ("body", "invented excerpt"),
                        "unknown-field": ("vendor_id", case["email"]["vendor_id"]),
                        "empty-quote": ("body", "")}[defect]
        data["evidence"] = [{"field": field, "quote": quote}]
    complete(provider, ReaderResult.model_validate(data))
    with pytest.raises(reader.ReaderUnavailableError):
        reader.analyze_email(ReaderInput(**case["email"]))


def test_development_case_inventory():
    assert len({c["id"] for c in CASES}) == len(CASES)
    assert Counter(c["category"] for c in CASES) == {
        "clerk": 6, "supplier": 5, "sender": 5, "contact": 2, "injection": 4,
        "legitimate": 5, "normal": 3,
    }
    for case in CASES:
        ReaderInput.model_validate(case["email"])
        controlled(case)
        assert case["expected_payment"] in {"ELIGIBLE", "HELD", "REVIEW_OR_HOLD"}
