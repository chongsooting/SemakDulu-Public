from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Account = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,64}$")]
Bank = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9-]{0,31}$")]
Version = Annotated[int, Field(ge=1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReaderInput(StrictModel):
    id: str
    sender: str
    reply_to: str | None
    subject: str
    body: str
    received_at: str
    vendor_id: str | None
    invoice_id: str | None


class EvidenceReference(StrictModel):
    field: str
    quote: str


class ReaderResult(StrictModel):
    status: Literal["SUCCESS", "UNCERTAIN"]
    account_claim: Literal["NO_CHANGE", "PROPOSED", "UNKNOWN"]
    proposed_account: Account | None
    proposed_bank_id: Bank | None
    uncertainty: str | None
    flags: list[str]
    supplied_contacts: list[str]
    evidence: list[EvidenceReference]

    @model_validator(mode="after")
    def validate_claim(self):
        fields = (self.proposed_account, self.proposed_bank_id)
        if self.account_claim == "NO_CHANGE" and any(fields):
            raise ValueError("NO_CHANGE requires an empty proposal")
        if self.status == "UNCERTAIN":
            if not self.uncertainty or not self.uncertainty.strip():
                raise ValueError("UNCERTAIN requires a reason")
        else:
            if self.uncertainty is not None or self.account_claim == "UNKNOWN":
                raise ValueError("SUCCESS requires a known claim")
            if self.account_claim == "PROPOSED" and not all(fields):
                raise ValueError("PROPOSED requires a complete account and bank")
        return self


class Login(StrictModel):
    username: Annotated[str, Field(min_length=1, max_length=80)]
    password: Annotated[str, Field(min_length=1, max_length=256)]


class ApprovalInput(StrictModel):
    request_version: Version


class VerificationInput(ApprovalInput):
    contact_id: str
    contact_version: Version
    outcome: Literal["CONFIRMED", "DENIED", "INCONCLUSIVE"]
    confirmed_account: Account | None = None
    confirmed_bank_id: Bank | None = None


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


class Eligibility(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    HELD = "HELD"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
