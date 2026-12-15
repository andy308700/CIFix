import json
from pathlib import Path

from ci_agent.cases import BENCHMARK_CASES, DISCOUNT_CASES
from ci_agent.evaluation import check_release


def test_historical_three_role_run_fails_release_gate():
    summary_file = (
        Path(__file__).resolve().parent.parent
        / "eval/evidence/v1-cloud-benchmark-20261203-134459/summary.json"
    )
    summary = json.loads(summary_file.read_text(encoding="utf-8"))

    result = check_release(summary, "three")

    assert result["status"] == "acceptance_failed"
    assert result["verified_repairs"] == 6
    assert result["correct_dispositions"] == 4
    assert result["failed_repairs"] == ["explicit-rate", "coordination-rounding"]
    assert check_release(summary, "dynamic")["status"] == "acceptance_incomplete"


def test_release_requires_complete_distinct_cases_and_independent_passes():
    rows = []
    for case in BENCHMARK_CASES:
        repair = case in DISCOUNT_CASES
        status = "patch_verified" if repair else "manual_review"
        if case == "environment-recovery":
            status = "retry_recovered"
        rows.append({
            "case": case, "mode": "dynamic", "status": status, "produced_patch": repair,
            "holdout": "holdout_passed" if repair else None, "regressions": [],
        })

    assert check_release({"runs": rows}, "dynamic")["status"] == "acceptance_passed"
    assert check_release({"runs": rows[:-1] + [rows[0]]}, "dynamic")["status"] == "acceptance_incomplete"

    rows[0]["holdout"] = "holdout_unscored"
    rows[1]["regressions"] = ["a previously passing test"]
    rows[-1]["produced_patch"] = True
    result = check_release({"runs": rows}, "dynamic")
    assert result["status"] == "acceptance_failed"
    assert result["failed_repairs"] == [rows[0]["case"]]
    assert result["regressions"] == [rows[1]["case"]]
    assert result["incorrect_dispositions"] == [rows[-1]["case"]]
