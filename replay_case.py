"""Replay the bundled discount regression and its two hand-written patches."""

import json
import runpy
from difflib import unified_diff
from pathlib import Path


CASE = Path(__file__).resolve().parent / "cases" / "discount_regression"
CHECKS = (
    ("explicit_zero_keeps_full_price", 0, 10_000),
    ("missing_discount_keeps_default", None, 9_000),
    ("explicit_discount_is_applied", 25, 7_500),
)


def check_version(version: str) -> dict:
    source = CASE / f"{version}.py"
    discounted_total = runpy.run_path(str(source))["discounted_total"]
    checks = []
    for name, discount, expected in CHECKS:
        actual = discounted_total(10_000, discount)
        checks.append(
            {
                "check": name,
                "expected_cents": expected,
                "actual_cents": actual,
                "passed": actual == expected,
            }
        )

    base_lines = (CASE / "base.py").read_text(encoding="utf-8").splitlines(True)
    source_lines = source.read_text(encoding="utf-8").splitlines(True)
    patch = "".join(
        unified_diff(base_lines, source_lines, "a/discount.py", "b/discount.py")
    )
    return {"version": version, "patch": patch, "checks": checks}


if __name__ == "__main__":
    report = {
        "case": CASE.name,
        "candidate_origin": "manual_fixture",
        "versions": [
            check_version(version)
            for version in ("base", "first_candidate", "revised_candidate")
        ],
    }
    print(json.dumps(report, indent=2))
