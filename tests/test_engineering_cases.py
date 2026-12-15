import json

import pytest

from ci_agent import workflow
from ci_agent.cases import ENGINEERING_CASES


@pytest.mark.parametrize("case_name", ENGINEERING_CASES)
def test_engineering_case_reproduces_failure_before_accepting_patch(tmp_path, case_name):
    case = ENGINEERING_CASES[case_name]
    output = tmp_path / "run"

    result = workflow.run(case_name, output)

    assert result["status"] == "patch_verified"
    assert result["model_calls"] == 0
    baseline = json.loads((output / "baseline" / "result.json").read_text(encoding="utf-8"))
    assert workflow.test_outcomes(baseline) == {
        case.target: "failed", **dict.fromkeys(case.protections, case.baseline_protection_status),
    }
    verification = json.loads((output / result["verification"]).read_text(encoding="utf-8"))
    assert workflow.test_outcomes(verification) == dict.fromkeys((case.target, *case.protections), "passed")
    assert (output / result["patch"]).is_file()


def test_engineering_case_with_green_baseline_stops_before_repair(tmp_path, monkeypatch):
    replay = workflow.replay_version

    def replay_with_fixed_baseline(archive, snapshot, output, patch, *args, **kwargs):
        assert output.name == "baseline"
        case = ENGINEERING_CASES["shipping-threshold"]
        fixture = snapshot.parent / "fixed-fixture"
        archive = snapshot.parent / "fixed.zip"
        workflow.prepare_fixture(fixture, archive, case.directory / "fixed.py", filename="order.py")
        return replay(archive, snapshot, output, patch, *args, **kwargs)

    monkeypatch.setattr(workflow, "replay_version", replay_with_fixed_baseline)
    output = tmp_path / "run"
    result = workflow.run("shipping-threshold", output)
    assert result["status"] == "unresolved"
    assert result["reason"] == "baseline_not_reproduced"
    assert not (output / "attempts").exists()
