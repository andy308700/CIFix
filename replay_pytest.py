"""Run the bundled, trusted discount samples through Git and pytest."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from shutil import copyfile
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

from replay_case import CASE


TEST_FILE = CASE / "pytest_discount.py"
VERSIONS = ("base", "first_candidate", "revised_candidate")
TARGET = "test_explicit_zero_keeps_full_price"
PROTECTIONS = {"test_missing_discount_keeps_default", "test_explicit_discount_is_applied"}


def git(directory: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=directory, capture_output=True, text=True,
        check=check, timeout=30,
    )


def prepare_fixture(
    repo: Path, archive: Path, source: Path = CASE / "base.py", *, filename: str = "discount.py",
) -> str:
    repo.mkdir()
    git(repo, "init", "--quiet", "--template=")
    git(repo, "config", "--local", "core.autocrlf", "false")
    git(repo, "config", "--local", "core.hooksPath", str(repo / ".git" / "disabled-hooks"))
    (repo / filename).write_bytes(source.read_bytes())
    git(repo, "add", "--", filename)
    git(
        repo, "-c", "user.name=CIFix Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", f"Add {Path(filename).stem} fixture",
    )
    sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "archive", "--format=zip", f"--output={archive}", sha)
    return sha


def candidate_patch(repo: Path, version: str, output: Path) -> Path | None:
    if version == "base":
        return None
    return source_patch(repo, (CASE / f"{version}.py").read_bytes(), output)


def source_patch(repo: Path, source: bytes, output: Path, *, filename: str = "discount.py") -> Path | None:
    (repo / filename).write_bytes(source)
    diff = git(repo, "diff", "--no-ext-diff", "--no-textconv", "HEAD", "--", filename).stdout
    if not diff:
        return None
    patch = output / "patch.diff"
    patch.write_text(diff, encoding="utf-8", newline="\n")
    return patch


def collect_tests(report: Path) -> list[dict]:
    if not report.is_file():
        return []
    results = []
    for case in ElementTree.parse(report).iter("testcase"):
        status = "passed"
        detail = ""
        for tag, outcome in (("error", "error"), ("failure", "failed"), ("skipped", "skipped")):
            node = case.find(tag)
            if node is not None:
                status = outcome
                detail = node.get("message", "")
                break
        results.append({"name": case.attrib["name"], "status": status, "detail": detail})
    return results


def run_tests(
    snapshot: Path, output: Path, timeout: float, test_file: Path = TEST_FILE,
    *, docker_image: str | None = None,
) -> dict:
    report = output / "junit.xml"
    command = [sys.executable, "-m", "pytest", "-q", str(test_file), f"--junitxml={report}"]
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_ADDOPTS": ""}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    container = None
    if docker_image:
        container = f"cifix-pytest-{uuid4().hex}"
        container_files = snapshot.parent / container
        inputs = container_files / "tests"
        reports = container_files / "reports"
        inputs.mkdir(parents=True)
        reports.mkdir()
        copyfile(test_file, inputs / "test_cifix.py")
        command = [
            "docker", "run", "--rm", "--pull=never", "--name", container,
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--memory=256m", "--cpus=1", "--pids-limit=64", "--tmpfs", "/tmp:rw,size=32m",
            "--user", "10001:10001", "--workdir", "/workspace",
            "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--mount", f"type=bind,source={snapshot},target=/workspace,readonly",
            "--mount", f"type=bind,source={inputs},target=/tests,readonly",
            "--mount", f"type=bind,source={reports},target=/reports",
            docker_image, "python", "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "/tests/test_cifix.py", "--junitxml=/reports/junit.xml",
        ]
    try:
        result = subprocess.run(command, cwd=snapshot, capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as error:
        (output / "stdout.log").write_bytes(error.stdout or b"")
        (output / "stderr.log").write_bytes(error.stderr or b"")
        response = {"status": "test_timeout", "exit_code": None, "tests": []}
        if container:
            # A timed-out Docker client does not necessarily stop its container.
            try:
                cleanup = subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10)
                response["cleanup_exit_code"] = cleanup.returncode
                (output / "cleanup.log").write_bytes(cleanup.stdout + cleanup.stderr)
            except (OSError, subprocess.TimeoutExpired) as cleanup_error:
                response["cleanup_error"] = str(cleanup_error)
        return response
    except OSError as error:
        (output / "stderr.log").write_text(str(error), encoding="utf-8")
        return {"status": "runner_error", "exit_code": None, "tests": []}

    (output / "stdout.log").write_bytes(result.stdout)
    (output / "stderr.log").write_bytes(result.stderr)
    if container:
        if result.returncode in {125, 126, 127}:
            return {"status": "runner_error", "exit_code": result.returncode, "tests": []}
        container_report = reports / "junit.xml"
        if container_report.is_file():
            copyfile(container_report, report)
    tests = collect_tests(report)
    if result.returncode == 5:
        status = "no_tests"
    elif any(test["status"] == "error" for test in tests):
        status = "test_error"
    elif result.returncode == 1 and any(test["status"] == "failed" for test in tests):
        status = "test_failed"
    elif result.returncode == 0 and tests and all(test["status"] == "passed" for test in tests):
        status = "passed"
    else:
        status = "incomplete_tests" if result.returncode == 0 else "pytest_error"
    return {"status": status, "exit_code": result.returncode, "tests": tests}


def replay_version(
    archive: Path, snapshot: Path, output: Path, patch: Path | None, timeout: float,
    test_file: Path = TEST_FILE, *, docker_image: str | None = None,
) -> dict:
    with ZipFile(archive) as source:
        source.extractall(snapshot)
    if patch is not None:
        for args in (("--check",), ()):
            applied = git(snapshot, "apply", *args, str(patch), check=False)
            if applied.returncode:
                (output / "stderr.log").write_text(applied.stderr, encoding="utf-8")
                return {"status": "patch_apply_failed", "exit_code": applied.returncode, "tests": []}
    return run_tests(snapshot, output, timeout, test_file, docker_image=docker_image)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory for run evidence")
    parser.add_argument("--timeout", type=float, default=60, help="Per-version pytest timeout in seconds")
    parser.add_argument("--docker-image", help="Run pytest in this locally built image")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    output = args.output.resolve()
    output.mkdir(parents=True)

    with tempfile.TemporaryDirectory(prefix="cifix-discount-") as directory:
        work = Path(directory)
        repo = work / "fixture"
        archive = work / "baseline.zip"
        baseline_sha = prepare_fixture(repo, archive)
        results = {}
        for version in VERSIONS:
            version_output = output / version
            version_output.mkdir()
            patch = candidate_patch(repo, version, version_output)
            results[version] = replay_version(
                archive, work / version, version_output, patch, args.timeout, docker_image=args.docker_image,
            )

    expected_failed = {
        "base": {TARGET},
        "first_candidate": {"test_missing_discount_keeps_default"},
        "revised_candidate": set(),
    }
    checks_match = True
    for version, result in results.items():
        observed = {test["name"]: test["status"] for test in result["tests"]}
        expected = {
            name: "failed" if name in expected_failed[version] else "passed"
            for name in PROTECTIONS | {TARGET}
        }
        expected_status = "test_failed" if expected_failed[version] else "passed"
        if observed != expected or result["status"] != expected_status:
            checks_match = False
        passed = sum(status == "passed" for status in observed.values())
        print(f"{version}: {result['status']} ({passed}/{len(expected)} checks passed)")

    report = {"baseline_sha": baseline_sha, "fixture_matches_expectations": checks_match, "versions": results}
    if args.docker_image:
        report["docker_image"] = args.docker_image
    (output / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0 if checks_match else 1


if __name__ == "__main__":
    raise SystemExit(main())
