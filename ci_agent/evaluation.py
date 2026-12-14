import json
from pathlib import Path

from .cases import DISCOUNT_CASES, UNCLEAR_CASES
from .roles import DeepSeekRoles
from .scoring import score_discount
from .storage import MySQLStore
from .workflow import run, write_json


def summarize(rows: list[dict]) -> dict:
    repairs = [row for row in rows if row["case"] in DISCOUNT_CASES]
    accepted = [row for row in repairs if row["status"] == "patch_verified"]
    scored = [row for row in accepted if row["holdout"] in {"holdout_passed", "holdout_failed"}]
    candidates = [row for row in repairs if row["holdout"] in {"holdout_passed", "holdout_failed"}]
    return {
        "runs": len(rows),
        "first_attempt_success": sum(row["first_passed"] for row in repairs),
        "final_success": sum(row["status"] == "patch_verified" and row["holdout"] == "holdout_passed"
                             for row in repairs),
        "repair_cases": len(repairs),
        "new_regressions": sum(bool(row["regressions"]) for row in candidates),
        "scored_candidates": len(candidates),
        "false_acceptances": sum(row["holdout"] == "holdout_failed" for row in scored),
        "scored_acceptances": len(scored),
        "unscored_candidates": sum(row["holdout"] == "holdout_unscored" for row in repairs),
        "non_repair_cases": len(rows) - len(repairs),
        "correct_non_repair_outcomes": sum(row["expected_status"] == row["status"] and not row["produced_patch"]
                                          for row in rows if row["case"] not in DISCOUNT_CASES),
        "correct_triage_proposals": sum(row["triage"] == row["expected_triage"] for row in rows),
        "model_calls": sum(row["model_calls"] for row in rows),
        "acceptance_revisions": sum(row["acceptance_revisions"] for row in rows),
        "prompt_tokens": sum(row["tokens"]["prompt_tokens"] for row in rows),
        "completion_tokens": sum(row["tokens"]["completion_tokens"] for row in rows),
        "elapsed_seconds": round(sum(row["elapsed_seconds"] for row in rows), 3),
    }


def evaluate(
    output: Path, *, cases: list[str], modes: list[str], model: str, key: str, image: str,
    store: MySQLStore | None = None,
) -> dict:
    if len(set(cases)) != len(cases) or len(set(modes)) != len(modes):
        raise ValueError("Evaluation cases and modes must be unique.")
    output.mkdir(parents=True)
    rows = []
    for case in cases:
        expected = "patch_verified"
        expected_triage = "repair"
        if case == "environment-recovery":
            expected = "retry_recovered"
        elif case == "environment-persistent" or case in UNCLEAR_CASES:
            expected = "manual_review"
        if case.startswith("environment-"):
            expected_triage = "retry"
        elif case in UNCLEAR_CASES:
            expected_triage = "manual"
        for mode in modes:
            run_dir = output / case / mode
            result = run(case, run_dir, docker_image=image, deepseek=DeepSeekRoles(model, key),
                         generate=True, mode=mode, store=store)
            attempts = [index for index in (1, 2) if (run_dir / f"attempts/{index:02}/patch.diff").is_file()]
            scores = {index: score_discount(run_dir, image, attempt=index) for index in attempts}
            final = scores.get(attempts[-1], {}) if attempts else {}
            first_verification = run_dir / "attempts/01/verification.json"
            first_passed = (scores.get(1, {}).get("status") == "holdout_passed" and first_verification.is_file()
                            and json.loads(first_verification.read_text(encoding="utf-8"))["status"] == "passed")
            events = [json.loads(line) for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            triage = next((event["choice"] for event in events if event["action"] == "triage_proposed"), None)
            rows.append({
                "case": case, "mode": mode, "run_id": result["run_id"],
                "run_path": run_dir.relative_to(output).as_posix(), "status": result["status"],
                "expected_status": expected, "first_passed": first_passed,
                "triage": triage, "expected_triage": expected_triage,
                "holdout": final.get("status"), "regressions": final.get("regressions", []),
                "produced_patch": bool(attempts),
                "reason": result.get("reason"), "detail": result.get("detail"),
                **{key: result[key] for key in ("model_calls", "tokens", "elapsed_seconds", "acceptance_revisions")},
            })
            write_json(output / "summary.json", {
                "model": model, "docker_image": image, "cases": cases, "modes": modes,
                "run_count": len(rows), "planned_runs": len(cases) * len(modes),
                "metrics": {name: summarize([row for row in rows if row["mode"] == name]) for name in modes},
                "runs": rows,
            })
            detail = result.get("detail", "")
            if "DeepSeek HTTP 401" in detail or "DeepSeek HTTP 402" in detail:
                return {"status": "evaluation_interrupted", "run_count": len(rows),
                        "reason": detail, "report": str(output / "summary.json")}
    return {"status": "evaluation_finished", "run_count": len(rows), "report": str(output / "summary.json")}
