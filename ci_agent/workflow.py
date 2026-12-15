"""End-to-end workflow for trusted fixtures with scripted role decisions."""

import ast
import hashlib
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfile, copytree
from time import monotonic
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from replay_pytest import (
    CASE, PROTECTIONS, TARGET, TEST_FILE, candidate_patch, prepare_fixture, replay_version, source_patch,
)

from .roles import DeepSeekRoles, InvalidRoleAction, OllamaRoles, RoleBackendError
from .storage import MySQLStore, StorageError
from . import acceptance
from .cases import (
    BENCHMARK_CASES, COMMON, DISCOUNT_CASES, ENGINEERING_CASES, MODES, UNCLEAR_CASES, EngineeringCase,
)


CASES = (*BENCHMARK_CASES, *ENGINEERING_CASES)
SCRIPTED_CASES = {"discount", "coordination", "environment-recovery", "environment-persistent", *ENGINEERING_CASES}
TEST_TIMEOUT = 60
LEGACY_RULE = "An omitted discount preserves the default of 10%; an explicit discount is used as supplied."
DISCOUNT_NODES = (
    ast.Assign, ast.Return, ast.If, ast.IfExp, ast.Name, ast.Load, ast.Store, ast.Constant,
    ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.UnaryOp, ast.UAdd, ast.USub,
    ast.Compare, ast.Is, ast.IsNot, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
)


class RunState(TypedDict, total=False):
    case: str
    route: str
    decision: dict


class AcceptanceRejected(RuntimeError):
    pass


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class TaskResult:
    message_id: str
    task_id: str
    role: str
    plan_version: int
    artifact: str


class Supervisor:
    def __init__(self, output: Path, run_id: str, store: MySQLStore | None):
        self.output = output
        self.run_id = run_id
        self.store = store
        self.plan_version = 1
        self.sequence = 0
        self.received = set()
        self.replans = 0
        self.repairs = 0
        self.acceptance_revisions = 0

    def export_event(self, event: dict) -> None:
        with (self.output / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")

    def event(self, role: str, action: str, **details) -> None:
        if self.store:
            event = self.store.record(self.run_id, role, action, details)
        else:
            self.sequence += 1
            event = {"sequence": self.sequence, "role": role, "action": action,
                     "plan_version": self.plan_version, **details}
        self.export_event(event)

    def dispatch(self, tasks: dict[str, str], action: str = "tasks_dispatched") -> None:
        details = {"tasks": list(tasks), "slots": len(tasks)}
        if self.store:
            self.export_event(self.store.dispatch(self.run_id, tasks, action, details))
        else:
            self.event("supervisor", action, **details)

    def receive(self, result: TaskResult) -> bool:
        if self.store:
            event = self.store.receive(self.run_id, result)
            self.export_event(event)
            return event["action"] == "task_result_accepted"
        if result.message_id in self.received:
            action = "duplicate_ignored"
        elif result.plan_version != self.plan_version:
            action = "stale_result_rejected"
        else:
            action = "task_result_accepted"
        self.received.add(result.message_id)
        self.event(result.role, action, message_id=result.message_id, task_id=result.task_id,
                   artifact=result.artifact, submitted_plan_version=result.plan_version)
        return action == "task_result_accepted"

    def accept(self, result: TaskResult) -> None:
        if not self.receive(result):
            raise StorageError(f"CIFix rejected the required result for task {result.task_id}.")

    def replan(self, evidence: str) -> None:
        if self.store:
            event = self.store.replan(self.run_id, evidence)
            self.plan_version = event["plan_version"]
            self.export_event(event)
        else:
            self.plan_version += 1
            self.event("supervisor", "plan_updated", evidence=evidence)
        self.replans += 1

    def finish(self, result: dict) -> None:
        if self.store:
            self.export_event(self.store.finish(self.run_id, result))
        else:
            self.event("supervisor", "run_finished", status=result["status"])


def design_acceptance(output: Path, design: dict | None = None, *, derive_expected: bool = False) -> Path:
    suite_dir = output / "acceptance"
    frozen = suite_dir / "test_discount.py"
    if design is None:
        suite_dir.mkdir()
        copyfile(TEST_FILE, frozen)
        target, protections = TARGET, PROTECTIONS
    else:
        acceptance.materialize_suite(frozen, design, derive_expected=derive_expected)
        write_json(suite_dir / "design.json", design)
        target, protections = acceptance.TARGET, acceptance.PROTECTIONS
    write_json(suite_dir / "suite.json", {
        "path": frozen.name,
        "sha256": hashlib.sha256(frozen.read_bytes()).hexdigest(),
        "target_ids": [target],
        "protection_ids": sorted(protections),
        "existing_test_ids": sorted(acceptance.EXISTING) if design else [],
        "expected_source": "business_rule" if derive_expected else "test_design",
    })
    return frozen


def repair(repo: Path, output: Path, version: str, failure: dict | None = None) -> Path:
    if failure is not None:
        outcomes = {row["name"]: row["status"] for row in failure["tests"]}
        if outcomes.get("test_missing_discount_keeps_default") == "failed":
            version = "revised_candidate"
    patch = candidate_patch(repo, version, output)
    assert patch is not None
    return patch


def validate_discount_source(source: str, baseline: str) -> None:
    try:
        tree = ast.parse(source)
        compile(tree, "discount.py", "exec")
    except (SyntaxError, ValueError) as error:
        raise RoleBackendError("repairer: proposed discount.py is not valid Python") from error
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise RoleBackendError("repairer: only the existing discount function may be changed")

    function = tree.body[0]
    for statement in function.body:
        if any(not isinstance(node, DISCOUNT_NODES) for node in ast.walk(statement)):
            raise RoleBackendError("repairer: discount function may only use local arithmetic and conditions")
    original = ast.parse(baseline)
    function.body = original.body[0].body
    if ast.dump(tree) != ast.dump(original):
        raise RoleBackendError("repairer: the public discount function signature must stay unchanged")


def test_outcomes(result: dict) -> dict[str, str]:
    return {row["name"]: row["status"] for row in result["tests"]}


def valid_baseline(result: dict, target: str = TARGET, protections=PROTECTIONS, *, generated=False) -> bool:
    expected = {name: "passed" for name in protections}
    outcomes = test_outcomes(result)
    if generated:
        existing = acceptance.EXISTING
        if not all(outcomes.get(name) in {"passed", "failed"} for name in existing):
            return False
        outcomes = {name: status for name, status in outcomes.items() if name not in existing}
    return result["status"] == "test_failed" and outcomes == {**expected, target: "failed"}


def passed(result: dict, target: str = TARGET, protections=PROTECTIONS) -> bool:
    expected = {name: "passed" for name in protections | {target}}
    return result["status"] == "passed" and test_outcomes(result) == expected


def qualify_generated_suite(
    supervisor: Supervisor, archive: Path, work: Path, docker_image: str | None, verifier_role: str,
    propose: Callable[[dict | None], dict], *, derive_expected: bool = False,
) -> Path:
    feedback = None
    fallback_design = None
    for version in (1, 2, 3):
        if version == 3 and fallback_design is None:
            break
        draft_ref = f"acceptance-drafts/{version:02}"
        draft = supervisor.output / draft_ref
        draft.mkdir(parents=True)
        if version == 3:
            design = fallback_design
            supervisor.event("supervisor", "acceptance_reference_protections_selected", artifact=draft_ref)
        else:
            design = propose(feedback)
        write_json(draft / "proposal.json", design)
        try:
            suite = design_acceptance(draft, design, derive_expected=derive_expected)
        except acceptance.InvalidDesign as error:
            feedback = {"reason": str(error), "previous_design": design}
        else:
            baseline = draft / "baseline"
            baseline.mkdir()
            result = replay_version(archive, work / f"baseline-draft-{version}", baseline, None, TEST_TIMEOUT,
                                    suite, docker_image=docker_image)
            write_json(baseline / "result.json", result)
            if valid_baseline(result, acceptance.TARGET, acceptance.PROTECTIONS, generated=True):
                copytree(suite.parent, supervisor.output / "acceptance")
                copytree(baseline, supervisor.output / "baseline")
                supervisor.event(verifier_role, "acceptance_baseline_qualified", draft=version, artifact=draft_ref)
                return supervisor.output / "acceptance" / suite.name
            if result["status"] not in {"passed", "test_failed"}:
                supervisor.event("executor", "acceptance_baseline_failed", status=result["status"], artifact=draft_ref)
                raise AcceptanceRejected("acceptance_baseline_execution_failed")
            feedback = {
                "reason": "The target must fail on baseline and both protection examples must pass.",
                "baseline_outcomes": test_outcomes(result), "previous_design": design,
            }
            outcomes = feedback["baseline_outcomes"]
            if derive_expected and version < 3 and outcomes.get(acceptance.TARGET) == "failed":
                proven = [
                    {"subtotal_cents": subtotal, "discount_percent": rate}
                    for name, (subtotal, rate) in acceptance.REFERENCE_INPUTS.items()
                    if outcomes.get(name) == "passed"
                ]
                if len(proven) >= len(acceptance.PROTECTIONS):
                    fallback_design = {"target": design["target"], "protections": proven[:len(acceptance.PROTECTIONS)]}
        write_json(draft / "feedback.json", feedback)
        supervisor.event(verifier_role, "acceptance_design_rejected", draft=version, artifact=f"{draft_ref}/feedback.json")
        if version == 1:
            supervisor.acceptance_revisions += 1
            supervisor.event("supervisor", "acceptance_revision_requested", next_draft=2)
    raise AcceptanceRejected("acceptance_design_exhausted")


def environment_case(
    supervisor: Supervisor, case: str, archive: Path, work: Path, docker_image: str | None,
) -> dict:
    retry = supervisor.output / "retry"
    retry.mkdir()
    supervisor.event("supervisor", "retry_started", retry=1)
    if case == "environment-persistent":
        result = {"status": "runner_start_timeout", "tests_started": False, "simulated": True}
    else:
        result = replay_version(archive, work / "retry", retry, None, TEST_TIMEOUT, docker_image=docker_image)
    write_json(retry / "result.json", result)
    recovered = passed(result)
    return {"status": "retry_recovered" if recovered else "manual_review", "retries": 1,
            "verification": "retry/result.json"}


def engineering_case(
    supervisor: Supervisor, case: EngineeringCase, repo: Path, archive: Path, work: Path,
    docker_image: str | None,
) -> dict:
    output = supervisor.output
    supervisor.dispatch({"design-acceptance": "verifier"})
    suite_dir = output / "acceptance"
    suite_dir.mkdir()
    suite = suite_dir / "test_order.py"
    copyfile(case.directory / "pytest_case.py", suite)
    write_json(suite_dir / "suite.json", {
        "path": suite.name,
        "sha256": hashlib.sha256(suite.read_bytes()).hexdigest(),
        "target_ids": [case.target],
        "protection_ids": list(case.protections),
        "baseline_protection_status": case.baseline_protection_status,
    })
    supervisor.accept(TaskResult("suite-1", "design-acceptance", "verifier", 1, "acceptance/suite.json"))

    baseline_dir = output / "baseline"
    baseline_dir.mkdir()
    baseline = replay_version(archive, work / "baseline", baseline_dir, None, TEST_TIMEOUT, suite,
                              docker_image=docker_image)
    write_json(baseline_dir / "result.json", baseline)
    expected = {case.target: "failed", **dict.fromkeys(case.protections, case.baseline_protection_status)}
    reproduced = (
        baseline["status"] == "test_failed"
        and test_outcomes(baseline) == expected
        and any(test["name"] == case.target and case.failure_detail in test["detail"] for test in baseline["tests"])
    )
    if not reproduced:
        return {"status": "unresolved", "reason": "baseline_not_reproduced", "repairs": 0}
    supervisor.event("verifier", "acceptance_baseline_qualified", artifact="baseline/result.json")

    supervisor.dispatch({"repair-01": "repairer"})
    attempt = output / "attempts" / "01"
    attempt.mkdir(parents=True)
    patch = source_patch(repo, (case.directory / "fixed.py").read_bytes(), attempt, filename="order.py")
    if patch is None:
        return {"status": "unresolved", "reason": "empty_patch", "repairs": 0}
    patch_ref = "attempts/01/patch.diff"
    supervisor.accept(TaskResult("patch-1", "repair-01", "repairer", 1, patch_ref))

    supervisor.event("executor", "verification_started", attempt=1)
    verification = replay_version(archive, work / "candidate", attempt, patch, TEST_TIMEOUT, suite,
                                  docker_image=docker_image)
    verification_ref = "attempts/01/verification.json"
    write_json(output / verification_ref, verification)
    supervisor.event("verifier", "verification_finished", attempt=1, status=verification["status"],
                     artifact=verification_ref)
    if not passed(verification, case.target, set(case.protections)):
        return {"status": "unresolved", "reason": "acceptance_not_passed", "repairs": 0,
                "verification": verification_ref}
    return {"status": "patch_verified", "repairs": 0, "patch": patch_ref, "verification": verification_ref}


def correction_case(
    supervisor: Supervisor, case: str, repo: Path, archive: Path, work: Path,
    roles: OllamaRoles | DeepSeekRoles | None, docker_image: str | None, generate: bool, mode: str,
) -> dict:
    output = supervisor.output
    requirements = [TARGET, "test_explicit_discount_is_applied"]
    plan_dir = output / "plan"
    plan_dir.mkdir()
    if case != "coordination":
        requirements.append("test_missing_discount_keeps_default")
    write_json(plan_dir / "v1.json", {"version": 1, "requirements": requirements})
    coordination = case.startswith("coordination") and (not generate or mode in {"dynamic", "full"})
    if coordination:
        supervisor.dispatch({"repair-v1": "repairer"}, "task_started")
        supervisor.event("verifier", "request_evidence", request_id="legacy-1", slot_released=True)
        supervisor.dispatch({"lookup-legacy": "planner"}, "evidence_dispatched")
        evidence = output / "evidence"
        evidence.mkdir()
        with ThreadPoolExecutor(max_workers=2) as pool:
            stale_dir = output / "superseded"
            stale_dir.mkdir()
            old_repo = work / "superseded-repo"
            copytree(repo, old_repo)
            old_work = pool.submit(repair, old_repo, stale_dir, "first_candidate")
            legacy = LEGACY_RULE if case == "coordination" else "Discount amounts round down to the nearest cent."
            (evidence / "legacy-rule.txt").write_text(legacy + "\n", encoding="utf-8")
            supervisor.event("planner", "evidence_returned", request_id="legacy-1",
                             artifact="evidence/legacy-rule.txt")
            supervisor.accept(TaskResult("legacy-result", "lookup-legacy", "planner", supervisor.plan_version,
                                         "evidence/legacy-rule.txt"))
            supervisor.replan("evidence/legacy-rule.txt")
            write_json(plan_dir / "v2.json", {
                "version": 2, "requirements": [*requirements, "test_missing_discount_keeps_default"],
                "evidence": "evidence/legacy-rule.txt",
            })
            old_work.result()
        supervisor.receive(TaskResult("obsolete-1", "repair-v1", "repairer", 1, "superseded/patch.diff"))

    first = output / "attempts" / "01"
    first.mkdir(parents=True)
    repair_role = "worker" if generate and mode in {"single", "two"} else "repairer"
    verifier_role = "worker" if generate and mode == "single" else "verifier"
    baseline_source = (repo / "discount.py").read_text(encoding="utf-8")
    issue = DISCOUNT_CASES[case].issue if generate else ""
    contract = COMMON
    if generate and case == "coordination":
        contract = "Amounts use integer cents. Explicit rates apply as supplied. Preserve the public signature."
    elif generate and case == "coordination-rounding":
        contract = "None means 10%, and explicit rates apply as supplied. Preserve the public signature."
    if coordination:
        issue += "\n" + (output / "evidence/legacy-rule.txt").read_text(encoding="utf-8")

    def choose_patch(destination: Path, failure: dict | None = None) -> Path:
        if roles is None:
            return repair(repo, destination, "first_candidate", failure)
        if generate:
            assert isinstance(roles, DeepSeekRoles)
            source_file = repo / "discount.py"
            source = roles.propose_source(json.dumps({
                "issue": issue, "contract": contract,
                "path": "discount.py",
                "current_source": source_file.read_text(encoding="utf-8"),
                "previous_verification": failure,
            }, ensure_ascii=False), role=repair_role)
            validate_discount_source(source, baseline_source)
            patch = source_patch(repo, (source.strip() + "\n").encode("utf-8"), destination)
            if patch is None:
                raise RoleBackendError("repairer: proposed code did not change the baseline")
            return patch
        context = (
            "Fix a discount regression. Explicit zero must yield full price and None must default to 10%. "
            "Option first_candidate uses discount_percent or 0. Option revised_candidate applies 10 "
            "only when discount_percent is None. Choose a patch that satisfies both requirements. "
            f"Prior verification: {json.dumps(failure)}"
        )
        choice = roles.choose("repairer", context, ["first_candidate", "revised_candidate"])
        return repair(repo, destination, choice)

    def choose_suite() -> Path | None:
        if generate:
            assert isinstance(roles, DeepSeekRoles)
            derive_expected = mode in {"dynamic", "full"}

            def propose(feedback):
                context = {"issue": issue, "contract": contract, "baseline": baseline_source}
                if feedback is not None:
                    context["draft_feedback"] = feedback
                return roles.propose_tests(json.dumps(context), role=verifier_role, derive_expected=derive_expected)

            return qualify_generated_suite(supervisor, archive, work, docker_image, verifier_role, propose,
                                           derive_expected=derive_expected)
        if roles is not None:
            choice = roles.choose(
                "verifier",
                "Target: explicit zero discount. Preserve default discount and explicit nonzero discount. "
                "full_suite tests all three. insufficient would send this case to manual review.",
                ["full_suite", "insufficient"],
            )
            if choice == "insufficient":
                return None
        return design_acceptance(output)

    parallel = not generate or mode == "full"
    if parallel:
        supervisor.dispatch({"design-acceptance": verifier_role, "repair-01": repair_role})
        with ThreadPoolExecutor(max_workers=2) as pool:
            design = pool.submit(choose_suite)
            build = pool.submit(choose_patch, first)
            suite = design.result()
            patch = build.result()
    else:
        supervisor.dispatch({"design-acceptance": verifier_role})
        suite = choose_suite()
    if suite is None:
        return {"status": "manual_review", "reason": "acceptance_evidence_insufficient", "repairs": 0}
    supervisor.accept(TaskResult("suite-1", "design-acceptance", verifier_role, supervisor.plan_version,
                                 "acceptance/suite.json"))
    if not parallel:
        supervisor.dispatch({"repair-01": repair_role})
        patch = choose_patch(first)
    candidate_result = TaskResult("patch-1", "repair-01", repair_role, supervisor.plan_version,
                                  "attempts/01/patch.diff")
    supervisor.accept(candidate_result)
    supervisor.receive(candidate_result)

    target, protections = (acceptance.TARGET, acceptance.PROTECTIONS) if generate else (TARGET, PROTECTIONS)
    if generate:
        protections = protections | acceptance.EXISTING
    else:
        baseline_dir = output / "baseline"
        baseline_dir.mkdir()
        baseline_result = replay_version(
            archive, work / "baseline", baseline_dir, None, TEST_TIMEOUT, suite, docker_image=docker_image,
        )
        write_json(baseline_dir / "result.json", baseline_result)
        if not valid_baseline(baseline_result, target, protections):
            return {"status": "unresolved", "reason": "baseline_not_reproduced", "repairs": 0}

    for attempt in (1, 2):
        attempt_dir = patch.parent
        supervisor.event("executor", "verification_started", attempt=attempt)
        verification = replay_version(
            archive, work / f"attempt-{attempt}", attempt_dir, patch, TEST_TIMEOUT, suite, docker_image=docker_image,
        )
        report_ref = f"attempts/{attempt:02}/verification.json"
        write_json(output / report_ref, verification)
        failures = [row["name"] for row in verification["tests"] if row["status"] == "failed"]
        supervisor.event("verifier", "verification_finished", attempt=attempt, status=verification["status"],
                         failures=failures, artifact=report_ref)
        if passed(verification, target, protections):
            return {"status": "patch_verified", "repairs": supervisor.repairs,
                    "patch": f"attempts/{attempt:02}/patch.diff", "verification": report_ref}
        if attempt == 1 and verification["status"] == "test_failed":
            supervisor.repairs += 1
            supervisor.event("supervisor", "repair_requested", from_attempt=attempt,
                             evidence=report_ref, failures=failures)
            second = output / "attempts" / "02"
            second.mkdir()
            supervisor.dispatch({"repair-02": repair_role}, "retry_repair_dispatched")
            patch = choose_patch(second, verification)
            supervisor.accept(TaskResult("patch-2", "repair-02", repair_role, supervisor.plan_version,
                                         "attempts/02/patch.diff"))
        else:
            break
    return {"status": "unresolved", "reason": verification["status"], "repairs": supervisor.repairs,
            "verification": report_ref}


def run(
    case: str, output: Path, model: str | None = None, *, docker_image: str | None = None,
    deepseek: DeepSeekRoles | None = None, store: MySQLStore | None = None, generate: bool = False,
    mode: str = "three",
) -> dict:
    if case not in CASES or mode not in MODES or (not generate and case not in SCRIPTED_CASES):
        raise ValueError("Unsupported CIFix case or mode.")
    engineering = ENGINEERING_CASES.get(case)
    if engineering and (deepseek is not None or model or generate or mode != "three"):
        raise ValueError("Engineering cases use the scripted three-role workflow.")
    if generate and (deepseek is None or not docker_image):
        raise ValueError("Generated repairs require DeepSeek and a Docker test image.")
    started = monotonic()
    output.mkdir(parents=True)
    run_id = uuid4().hex
    if store:
        store.start(run_id, case, output)
    supervisor = Supervisor(output, run_id, store)
    roles = deepseek
    if roles is None and model:
        roles = OllamaRoles(model)
    backend = roles.backend if roles else "scripted"
    if generate:
        backend = "deepseek_generated_repair"
    model = roles.model if roles else None
    supervisor.event("supervisor", "run_started", case=case, role_backend=backend, model=model,
                     docker_image=docker_image, mode=mode)
    with tempfile.TemporaryDirectory(prefix="cifix-full-") as tmp:
        work = Path(tmp)
        repo = work / "fixture"
        archive = work / "baseline.zip"
        environment = case.startswith("environment-")
        source = CASE / ("revised_candidate.py" if environment else "base.py")
        if generate and case in DISCOUNT_CASES:
            source = work / "case-source.py"
            source.write_text(DISCOUNT_CASES[case].source, encoding="utf-8", newline="\n")
        filename = "discount.py"
        if engineering:
            source = engineering.directory / "base.py.txt"
            filename = "order.py"
        baseline_digest = hashlib.sha256(source.read_bytes()).hexdigest()
        sha = prepare_fixture(repo, archive, source, filename=filename)

        def triage(state: RunState) -> dict:
            if engineering:
                supervisor.event("planner", "triaged", kind=engineering.failure_kind, target=engineering.target)
                return {"route": "repair"}
            is_environment = state["case"].startswith("environment-")
            route = "retry" if is_environment else "repair"
            if state["case"] in UNCLEAR_CASES:
                route = "manual"
            planner_role = "worker" if generate and mode in {"single", "two"} else "planner"
            if roles is not None:
                use_evidence_policy = generate and mode in {"dynamic", "full"}
                can_fetch = state["case"].startswith("coordination") and mode in {"dynamic", "full"}
                evidence = (
                    "Runner timed out during startup and no tests started."
                    if is_environment else
                    "Tests ran and reproduced a discount regression with a failed behavior assertion."
                )
                if route == "manual":
                    evidence = UNCLEAR_CASES[state["case"]]
                elif generate and not is_environment:
                    evidence += "\n" + DISCOUNT_CASES[state["case"]].issue
                if can_fetch:
                    evidence += (
                        "\nThe required legacy rule is available in the bundled policy archive. "
                        "The workflow can retrieve it before issuing a replacement repair task. "
                        "Choose repair to continue once the rule is retrieved."
                    )
                if use_evidence_policy:
                    evidence += (
                        "\nUse retry only when infrastructure failed before tests ran. "
                        "Use manual when no authoritative rule is available. "
                        "Use repair for a reproduced behavior assertion with an available rule."
                    )
                try:
                    choice = roles.choose(planner_role, f"CI evidence: {evidence}", ["retry", "repair", "manual"])
                except InvalidRoleAction:
                    if not use_evidence_policy:
                        raise
                    supervisor.event(planner_role, "triage_action_invalid")
                    choice = None
                else:
                    supervisor.event(planner_role, "triage_proposed", choice=choice)
                if use_evidence_policy and choice != route:
                    supervisor.event("supervisor", "triage_evidence_applied", proposed=choice, route=route)
                elif choice != route and not (can_fetch and choice == "manual"):
                    route = "manual"
            if route == "retry":
                supervisor.event(planner_role, "triaged", kind="retryable_environment", tests_started=False,
                                 reason="runner_start_timeout", simulated=True)
                return {"route": "retry"}
            supervisor.event(planner_role, "triaged", kind="regression" if route == "repair" else "unclear",
                             target=TARGET)
            return {"route": route}

        def retry(state: RunState) -> dict:
            return {"decision": environment_case(supervisor, state["case"], archive, work, docker_image)}

        def fix(state: RunState) -> dict:
            if engineering:
                return {"decision": engineering_case(supervisor, engineering, repo, archive, work, docker_image)}
            return {"decision": correction_case(
                supervisor, state["case"], repo, archive, work, roles, docker_image, generate, mode,
            )}

        graph = StateGraph(RunState)
        graph.add_node("triage", triage)
        graph.add_node("retry", retry)
        graph.add_node("repair", fix)
        def manual(state: RunState) -> dict:
            reason = "insufficient_requirement_evidence" if state["case"] in UNCLEAR_CASES else "triage_disagreed"
            return {"decision": {"status": "manual_review", "reason": reason}}

        graph.add_node("manual", manual)
        graph.add_edge(START, "triage")
        graph.add_conditional_edges("triage", lambda state: state["route"], {
            "retry": "retry", "repair": "repair", "manual": "manual",
        })
        graph.add_edge("retry", END)
        graph.add_edge("repair", END)
        graph.add_edge("manual", END)
        try:
            decision = graph.compile().invoke({"case": case})["decision"]
        except AcceptanceRejected as error:
            decision = {"status": "unresolved", "reason": str(error), "repairs": supervisor.repairs}
        except RoleBackendError as error:
            supervisor.event("supervisor", "role_backend_failed", error=str(error))
            decision = {"status": "unresolved", "reason": "role_backend_failed", "detail": str(error)}
    result = {"run_id": run_id, "storage": "mysql" if store else "files", "mode": mode,
              "case": case, "role_backend": backend, "model": model,
              "candidate_origin": "model_generated" if generate else "manual_fixture",
              "model_calls": roles.calls if roles else 0, "baseline_sha": sha,
              "baseline_content_sha256": baseline_digest, "elapsed_seconds": round(monotonic() - started, 3),
              "tokens": deepseek.tokens if deepseek else None,
              "acceptance_revisions": supervisor.acceptance_revisions,
              "plan_version": supervisor.plan_version, "replans": supervisor.replans,
              "docker_image": docker_image, **decision}
    supervisor.finish(result)
    write_json(output / "result.json", result)
    return result
