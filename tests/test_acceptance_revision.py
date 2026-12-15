import json
import os

import pytest

from ci_agent import workflow
from ci_agent.cases import HEADER
from ci_agent.roles import DeepSeekRoles, InvalidRoleAction


FIXED = HEADER + (
    "    rate = 10 if discount_percent is None else discount_percent\n"
    "    return subtotal_cents - subtotal_cents * rate // 100\n"
)


def example(subtotal, rate, total):
    return {"subtotal_cents": subtotal, "discount_percent": rate, "expected_cents": total}


@pytest.fixture
def sandbox(monkeypatch):
    image = os.getenv("CIFIX_TEST_DOCKER")
    if image:
        return image
    replay = workflow.replay_version

    def trusted_replay(*args, docker_image=None, **kwargs):
        return replay(*args, **kwargs)

    monkeypatch.setattr(workflow, "replay_version", trusted_replay)
    return "fixture-only"


@pytest.fixture
def roles(monkeypatch):
    backend = DeepSeekRoles("fixture", "unused")
    monkeypatch.setattr(backend, "choose", lambda *_args: "repair")
    return backend


def events(output):
    return [json.loads(line) for line in (output / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def test_bad_protection_is_revised_before_repair(tmp_path, monkeypatch, sandbox, roles):
    output = tmp_path / "run"
    invalid = {"target": example(1000, 20, 800),
               "protections": [example(1000, None, 900), example(1001, 33, 671)]}
    valid = {**invalid, "protections": [example(1000, None, 900), example(1001, 0, 1001)]}

    def propose(task, **_):
        feedback = json.loads(task).get("draft_feedback")
        if feedback is None:
            return invalid
        assert feedback["baseline_outcomes"]["test_preserve_2"] == "failed"
        return valid

    def repair(*_args, **_kwargs):
        assert (output / "acceptance" / "design.json").is_file()
        return FIXED

    monkeypatch.setattr(roles, "propose_tests", propose)
    monkeypatch.setattr(roles, "propose_source", repair)
    result = workflow.run("explicit-rate", output, docker_image=sandbox, deepseek=roles, generate=True)
    assert result["status"] == "patch_verified"
    assert result["acceptance_revisions"] == 1 and result["repairs"] == 0
    trace = [event["action"] for event in events(output)]
    assert trace.index("acceptance_design_rejected") < trace.index("acceptance_baseline_qualified")
    assert (output / "acceptance-drafts" / "01" / "baseline" / "result.json").is_file()


def test_invalid_design_stops_after_one_revision(tmp_path, monkeypatch, sandbox, roles):
    output = tmp_path / "run"
    requests = []

    def propose(task, **_):
        requests.append(json.loads(task))
        return {"target": example(1000, 0, 900), "protections": []}

    monkeypatch.setattr(roles, "propose_tests", propose)
    result = workflow.run("discount", output, docker_image=sandbox, deepseek=roles, generate=True)
    assert result["status"] == "unresolved" and result["reason"] == "acceptance_design_exhausted"
    assert len(requests) == 2 and "draft_feedback" in requests[1]
    assert not list(output.glob("attempts/*/patch.diff"))


@pytest.mark.parametrize(("mode", "planned_action"), (("three", "repair"), ("dynamic", "retry"), ("dynamic", None)))
def test_rounding_counterexample_is_caught_in_ordinary_acceptance(
    tmp_path, monkeypatch, sandbox, roles, mode, planned_action,
):
    output = tmp_path / "run"
    design = {"target": example(115, 15, 98), "protections": [example(200, None, 180), example(200, 0, 200)]}
    wrong = HEADER + (
        "    rate = 10 if discount_percent is None else discount_percent\n"
        "    if subtotal_cents % 2:\n"
        "        return subtotal_cents - (subtotal_cents * rate + 50) // 100\n"
        "    return subtotal_cents - subtotal_cents * rate // 100\n"
    )

    def repair(task, **_):
        previous = json.loads(task)["previous_verification"]
        if previous is None:
            return wrong
        failures = {test["name"] for test in previous["tests"] if test["status"] == "failed"}
        assert failures == {"test_fractional_discount_rounds_down"}
        return FIXED

    def plan(_role, evidence, _choices):
        assert ("bundled policy archive" in evidence) == (mode == "dynamic")
        if planned_action is None:
            raise InvalidRoleAction("Unexpected action")
        return planned_action

    if mode == "dynamic":
        design["target"] = [{"input": example(115, 15, 999)}]
        design["protections"] = [example(99, None, 90), example(13, 10, 12)]

    monkeypatch.setattr(roles, "choose", plan)
    monkeypatch.setattr(roles, "propose_tests", lambda *_args, **_kwargs: design)
    monkeypatch.setattr(roles, "propose_source", repair)
    result = workflow.run("coordination-rounding", output, docker_image=sandbox, deepseek=roles,
                          generate=True, mode=mode)
    assert result["status"] == "patch_verified" and result["repairs"] == 1
    assert result["acceptance_revisions"] == (1 if mode == "dynamic" else 0)
    if mode == "dynamic":
        assert result["replans"] == 1
        trace = [event["action"] for event in events(output)]
        assert "triage_evidence_applied" in trace
        assert "acceptance_reference_protections_selected" in trace
        assert trace.index("evidence_returned") < trace.index("acceptance_baseline_qualified")
