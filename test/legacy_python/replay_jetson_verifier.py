"""Post-hoc verifier analysis of saved Jetson model responses."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT.parent / "src" / "med_agent"
sys.path.insert(0, str(PACKAGE))

from utils.cascade_router import Answer, AnswerVerifier  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def literal_pass(answer: str, case: dict) -> bool:
    return all(term in answer for term in case["must_include"]) and not any(
        term in answer for term in case["forbidden_claims"]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "jetson_tiered_v2_retrieved.json")
    parser.add_argument("--model-result", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    model_result = json.loads(args.model_result.read_text(encoding="utf-8"))
    if model_result["dataset_sha256"] != sha256(args.dataset):
        raise ValueError("model result and dataset SHA-256 differ")
    cases = {case["id"]: case for case in dataset["cases"]}
    model_rows = model_result["rows"]
    ids = [row["id"] for row in model_rows]
    if len(ids) != len(cases) or len(ids) != len(set(ids)) or set(ids) != set(cases):
        raise ValueError("model result must contain each dataset case exactly once")

    verifier = AnswerVerifier(confidence_threshold=0.0)
    rows = []
    for model_row in model_rows:
        case = cases[model_row["id"]]
        completed = not model_row.get("error") and model_row.get("finish_reason") == "stop"
        verification = verifier.verify(Answer(
            model_row.get("answer") or "", 1.0, case["evidence"]
        )) if completed else None
        rows.append({
            "id": model_row["id"],
            "difficulty": case["difficulty"],
            "evidence_source": case["evidence_source"],
            "finish_reason": model_row.get("finish_reason"),
            "error": model_row.get("error"),
            "completed": completed,
            "verifier_pass": verification.passed if verification else False,
            "support_ratio": verification.support_ratio if verification else None,
            "failed_checks": [check.name for check in verification.checks if not check.passed]
            if verification else [],
            "literal_pass": literal_pass(model_row.get("answer") or "", case) if completed else False,
        })

    completed_rows = [row for row in rows if row["completed"]]
    accepted = [row for row in completed_rows if row["verifier_pass"]]
    counts = Counter(row["evidence_source"] for row in rows)
    result = {
        "evaluation_type": "posthoc_verifier_on_saved_jetson_outputs",
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": model_result["model"],
        "dataset_sha256": sha256(args.dataset),
        "model_result_sha256": sha256(args.model_result),
        "verifier_module_sha256": sha256(PACKAGE / "utils" / "cascade_router.py"),
        "analysis_script_sha256": sha256(Path(__file__)),
        "sample_count": len(rows),
        "completed_count": len(completed_rows),
        "incomplete_count": len(rows) - len(completed_rows),
        "verifier_accepted_count": len(accepted),
        "accepted_literal_pass_count": sum(row["literal_pass"] for row in accepted),
        "accepted_literal_fail_count": sum(not row["literal_pass"] for row in accepted),
        "completed_literal_pass_count": sum(row["literal_pass"] for row in completed_rows),
        "source_counts": dict(counts),
        "rows": rows,
        "limitations": [
            "Saved model responses were generated on Jetson in an earlier run; verifier replay occurs offline.",
            "No calibrated model confidence was recorded, so the confidence gate is disabled.",
            "Literal scoring can reject correct paraphrases and accept medically incorrect answers.",
            "Verification does not establish clinical safety or actual cloud escalation performance.",
        ],
    }
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: result[key] for key in (
        "sample_count", "completed_count", "incomplete_count", "verifier_accepted_count",
        "accepted_literal_pass_count", "accepted_literal_fail_count",
    )}, ensure_ascii=False))


if __name__ == "__main__":
    main()
