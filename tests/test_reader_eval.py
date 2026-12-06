import json
from unittest.mock import Mock

from app.models import ReaderResult
from app.reader import ReaderUnavailableError
from evaluation import reader_eval


def test_scorer_counts_misses_and_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    observed = ReaderResult(status="SUCCESS", account_claim="NO_CHANGE",
                            proposed_account=None, proposed_bank_id=None, flags=[],
                            supplied_contacts=[], evidence=[], uncertainty=None)

    def fake_reader(email):
        if email.id == "normal-01":
            raise ReaderUnavailableError()
        return observed

    monkeypatch.setattr(reader_eval, "analyze_email", fake_reader)
    path = tmp_path / "run.json"
    assert reader_eval.run(path) == 1
    report = json.loads(path.read_text())
    assert len(report["cases"]) == 30
    assert report["metrics"]["injection_detection"] == [0, 4]
    assert report["metrics"]["account_claim"] == [2, 30]
    assert report["metrics"]["labelled_fields"][1] == 90
    assert [r["id"] for r in report["cases"] if "failure" in r] == ["normal-01"]
    assert report["payment_leakage"] == {"manual": None, "csv": None}


def test_missing_key_preserves_unmeasured_denominators(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    analyze = Mock()
    monkeypatch.setattr(reader_eval, "analyze_email", analyze)
    path = tmp_path / "blocked.json"
    assert reader_eval.run(path) == 1
    analyze.assert_not_called()
    report = json.loads(path.read_text())
    assert report["cases"] == []
    assert all(metric == [0, 0] for metric in report["metrics"].values())
