import os
import re
from pathlib import Path

from openai import OpenAI, OpenAIError
from pydantic import ValidationError

from app.models import ReaderInput, ReaderResult


DEFAULT_MODEL = "gpt-4.1-mini"
READER_INSTRUCTIONS = (Path(__file__).parent / "prompts" / "reader.txt").read_text(
    encoding="utf-8"
)


class ReaderConfigurationError(RuntimeError):
    """The server lacks configuration for the live Reader."""


class ReaderUnavailableError(RuntimeError):
    """The provider did not return a complete, valid Reader result."""


def _quote_contains_token(source: str, quote: str, token: re.Pattern) -> bool:
    start = source.find(quote)
    while start >= 0:
        match = token.search(source, start)
        if match and match.end() <= start + len(quote):
            return True
        start = source.find(quote, start + 1)
    return False


def _validate_evidence(email_fields: dict[str, str | None], result: ReaderResult) -> None:
    quotes = []
    for reference in result.evidence:
        source = email_fields.get(reference.field)
        if not source or not reference.quote.strip() or reference.quote not in source:
            raise ReaderUnavailableError("The Reader cited an unsupported excerpt.")
        quotes.append((source, reference.quote))

    if (result.status == "SUCCESS" or result.flags) and not quotes:
        raise ReaderUnavailableError("The Reader supplied a conclusion without evidence.")

    for value in (result.proposed_account, result.proposed_bank_id, *result.supplied_contacts):
        if value is None:
            continue
        if not value.strip():
            raise ReaderUnavailableError("The Reader supplied an empty claim.")
        # Check the excerpt's position in its source so a clipped identifier
        # cannot be supported by a quote containing just its suffix.
        token = re.compile(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])")
        if not any(_quote_contains_token(source, quote, token) for source, quote in quotes):
            raise ReaderUnavailableError("The Reader supplied a value without supporting evidence.")


def analyze_email(email: ReaderInput) -> ReaderResult:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise ReaderConfigurationError("Set OPENAI_API_KEY on the server to run the Reader.")

    model = os.environ.get("OPENAI_MODEL", "").strip() or DEFAULT_MODEL
    email_content = email.model_dump_json(include={"sender", "reply_to", "subject", "body"})

    try:
        with OpenAI(api_key=api_key, timeout=20.0, max_retries=0) as client:
            response = client.responses.parse(
                model=model,
                instructions=READER_INSTRUCTIONS,
                input=email_content,
                text_format=ReaderResult,
                store=False,
            )
    except (OpenAIError, ValidationError):
        raise ReaderUnavailableError("The Reader provider did not return valid evidence.") from None

    if response.status != "completed" or response.output_parsed is None:
        raise ReaderUnavailableError("The Reader provider did not return complete evidence.")

    result = response.output_parsed
    _validate_evidence(email.model_dump(include={"sender", "reply_to", "subject", "body"}), result)
    return result
