import pytest
from pydantic import ValidationError


@pytest.fixture
def reader_result_model():
    from app.models import ReaderResult

    return ReaderResult


@pytest.fixture
def change_result():
    return {
        "status": "SUCCESS",
        "account_claim": "PROPOSED",
        "proposed_account": "0012345678",
        "proposed_bank_id": "SYNTHETIC-BANK",
        "supplied_contacts": [],
        "flags": [],
        "evidence": [],
        "uncertainty": None,
    }


def test_reader_result_preserves_leading_zeroes(reader_result_model, change_result):
    result = reader_result_model.model_validate(change_result)

    assert result.proposed_account == "0012345678"
    assert result.proposed_bank_id == "SYNTHETIC-BANK"


def test_reader_result_accepts_explicit_uncertainty(reader_result_model, change_result):
    explanation = "The message mentions a change without confirming the bank or account."
    payload = {
        **change_result,
        "status": "UNCERTAIN",
        "account_claim": "UNKNOWN",
        "proposed_account": None,
        "proposed_bank_id": None,
        "uncertainty": explanation,
    }

    result = reader_result_model.model_validate(payload)

    assert result.status == "UNCERTAIN"
    assert result.proposed_account is None
    assert result.proposed_bank_id is None
    assert result.uncertainty == explanation


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        pytest.param("status", "COMPLETE", id="unknown-status"),
        pytest.param("account_claim", "CHANGE", id="unknown-claim"),
        pytest.param("proposed_account", 12345678, id="numeric-account"),
        pytest.param("flags", "single flag", id="flags-not-a-list"),
        pytest.param("evidence", {"body": "New account"}, id="evidence-not-a-list"),
    ],
)
def test_reader_result_rejects_invalid_fields(
    reader_result_model, change_result, field, invalid_value
):
    reader_result_model.model_validate(change_result)

    with pytest.raises(ValidationError) as exc_info:
        reader_result_model.model_validate({**change_result, field: invalid_value})

    assert [error["loc"] for error in exc_info.value.errors()] == [(field,)]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("approved", True, id="approval"),
        pytest.param("release_hold", True, id="hold-release"),
        pytest.param("payment_eligibility", "ELIGIBLE", id="eligibility"),
    ],
)
def test_reader_result_rejects_financial_action_fields(
    reader_result_model, change_result, field, value
):
    reader_result_model.model_validate(change_result)

    with pytest.raises(ValidationError) as exc_info:
        reader_result_model.model_validate({**change_result, field: value})

    assert [(error["loc"], error["type"]) for error in exc_info.value.errors()] == [
        ((field,), "extra_forbidden")
    ]
