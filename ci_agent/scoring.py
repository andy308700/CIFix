import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_pytest import prepare_fixture, replay_version

from .cases import DISCOUNT_CASES


HOLDOUT = Path(__file__).resolve().parent.parent / "eval" / "pytest_discount_holdout.py"
EXPECTED_TESTS = 6


def score_discount(run_dir: Path, docker_image: str, attempt: int | None = None) -> dict:
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    if result["case"] not in DISCOUNT_CASES or (attempt is None and result["status"] != "patch_verified"):
        raise ValueError("Holdout scoring requires a verified discount repair.")
    patch_ref = result.get("patch", "")
    if attempt is not None:
        patch_ref = f"attempts/{attempt:02}/patch.diff"
    if not re.fullmatch(r"attempts/\d{2}/patch\.diff", patch_ref):
        raise ValueError("The run doesn't reference a CIFix candidate patch.")
    patch = (run_dir / patch_ref).resolve()
    if not patch.is_relative_to(run_dir.resolve()) or not patch.is_file():
        raise ValueError("The candidate patch must be a file in the run directory.")

    output = run_dir / ("holdout" if attempt is None else f"holdout-{attempt:02}")
    output.mkdir()
    with TemporaryDirectory(prefix="cifix-holdout-") as directory:
        root = Path(directory)
        archive = root / "baseline.zip"
        if result.get("candidate_origin") == "model_generated":
            source = root / "baseline.py"
            source.write_bytes(DISCOUNT_CASES[result["case"]].source.encode("utf-8"))
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            if result.get("baseline_content_sha256", digest) != digest:
                raise ValueError("The fixture source differs from the original run.")
            prepare_fixture(root / "fixture", archive, source)
        else:
            prepare_fixture(root / "fixture", archive)
        baseline_dir = output / "baseline"
        baseline_dir.mkdir()
        baseline = replay_version(archive, root / "baseline", baseline_dir, None, 60, HOLDOUT, docker_image=docker_image)
        report = replay_version(archive, root / "candidate", output, patch, 60, HOLDOUT, docker_image=docker_image)

    prior = {test["name"]: test["status"] for test in baseline["tests"]}
    after = {test["name"]: test["status"] for test in report["tests"]}
    scoreable = (prior.keys() == after.keys() and len(prior) == EXPECTED_TESTS
                 and baseline["status"] in {"passed", "test_failed"}
                 and report["status"] in {"passed", "test_failed"})
    status = "holdout_unscored"
    if scoreable:
        status = "holdout_passed" if report["status"] == "passed" else "holdout_failed"
    regressions = sorted(name for name, value in prior.items() if value == "passed" and after.get(name) == "failed")
    record = {"status": status, "candidate": patch_ref, "candidate_origin": result.get("candidate_origin"),
              "regressions": regressions, "baseline": baseline, "report": report}
    (output / "result.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record
