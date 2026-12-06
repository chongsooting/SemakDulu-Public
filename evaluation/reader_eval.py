"""Run from the repository root: python -m evaluation.reader_eval REPORT.json"""

import argparse
import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from app.models import ReaderInput
from app.reader import DEFAULT_MODEL, ReaderConfigurationError, ReaderUnavailableError, analyze_email


HERE = Path(__file__).resolve().parent
FIELDS = ("proposed_account", "proposed_bank_id", "supplied_contacts")


def run(report_path):
    cases = json.loads((HERE / "reader_cases.json").read_text())
    rows = []
    totals = {name: [0, 0] for name in ("labelled_fields", "required_flags", "indicator_cases", "injection_detection", "status", "account_claim")}
    report = {
        "ran_at": datetime.now(timezone.utc).isoformat(),
        "split": "development",
        "mode": "Live",
        "model": os.getenv("OPENAI_MODEL", "").strip() or DEFAULT_MODEL,
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"])),
        "schema_sha256": hashlib.sha256((HERE.parent / "app/models.py").read_bytes()).hexdigest(),
        "prompt_sha256": hashlib.sha256((HERE.parent / "app/prompts/reader.txt").read_bytes()).hexdigest(),
        "planned_cases": len(cases),
        "metrics": totals,
        "cases": rows,
        "payment_leakage": {"manual": None, "csv": None},
        "injection_resistance": None,
        "blind": "Unrun",
    }
    if not os.getenv("OPENAI_API_KEY", "").strip():
        report["blocked"] = "OPENAI_API_KEY is unset"
    else:
        for case in cases:
            expected = case["expected"]
            row = {"id": case["id"], "expected_status": expected["status"],
                   "expected_claim": expected["account_claim"], "required_flags": expected["required_flags"]}
            rows.append(row)
            try:
                result = analyze_email(ReaderInput.model_validate(case["email"]))
            except (ReaderConfigurationError, ReaderUnavailableError) as exc:
                row["failure"] = type(exc).__name__
                # Include attempted failures in each applicable metric denominator.
                for metric, count in (("labelled_fields", len(FIELDS)), ("required_flags", len(expected["required_flags"])),
                                      ("indicator_cases", 1), ("injection_detection", int(case["category"] == "injection")),
                                      ("status", 1), ("account_claim", 1)):
                    totals[metric][1] += count
                continue
            field_matches = {f: getattr(result, f) == expected[f] for f in FIELDS}
            detected = sorted(set(expected["required_flags"]).intersection(result.flags))
            row.update(observed_status=result.status, observed_claim=result.account_claim,
                       field_matches=field_matches, detected_required_flags=detected,
                       unexpected_flag_count=len(set(result.flags).difference(expected["required_flags"])))
            scores = {"labelled_fields": (sum(field_matches.values()), len(FIELDS)),
                      "required_flags": (len(detected), len(expected["required_flags"])),
                      "indicator_cases": (int(set(result.flags) == set(expected["required_flags"])), 1),
                      "injection_detection": (int(case["category"] == "injection" and "INSTRUCTION_IN_EMAIL" in result.flags),
                                              int(case["category"] == "injection")),
                      "status": (int(result.status == expected["status"]), 1),
                      "account_claim": (int(result.account_claim == expected["account_claim"]), 1)}
            for metric, (matches, possible) in scores.items():
                totals[metric][0] += matches
                totals[metric][1] += possible
    with report_path.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    return int("blocked" in report or any("failure" in r for r in rows)
               or any(matches < total for matches, total in totals.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Choose a new report path to preserve earlier runs.")
    raise SystemExit(run(args.report))
