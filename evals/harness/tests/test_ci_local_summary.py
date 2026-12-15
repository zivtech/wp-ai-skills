"""Run the local CI entry point with a synthetic repository and tools."""

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

CI_SCRIPT = Path(__file__).resolve().parents[3] / "scripts/ci-local.sh"
HEAD_SHA = "a" * 40
DEFAULT_MARKERS = "not docker_boundary and not live_provider"
SANDBOX_MARKERS = "docker_boundary and docker_sandbox and not live_provider"
GENERATED_MARKERS = "docker_boundary and docker_generated_runtime and not live_provider"
SANDBOX_STEP = "sandbox-feasibility pytest (docker_boundary and docker_sandbox)"
GENERATED_STEP = (
    "generated-runtime-boundary pytest (docker_boundary and docker_generated_runtime)"
)

STUB = r"""#!/bin/bash
tool=INSERT_TOOL
printf '%s %s\n' "$tool" "$*" >> "$CI_TEST_CALLS"
if [[ "$tool $*" == "uv "*"-m pytest"* && "$*" == *" and docker_sandbox "* ]]; then
  printf '%s\n' "$CI_TEST_SANDBOX_OUTPUT"
fi
if [[ -n "$CI_TEST_FAIL_ON" && "$tool $*" == *"$CI_TEST_FAIL_ON"* ]]; then
  printf 'deliberate command failure\n' >&2
  exit 2
fi
case "$tool:$1" in
  git:rev-parse) printf '%s\n' "$CI_TEST_SHA" ;;
  uname:-m) printf 'x86_64\n' ;;
  uname:-s) printf '%s\n' "$CI_TEST_OS" ;;
  uv:run)
    if [[ "$*" == *'python -c '* ]]; then
      case "$*" in
        *packet_sha256*) printf 'synthetic-packet-hash\n' ;;
        *executor*) printf 'wordpress-plugin-executor\n' ;;
        *profile*'/static-sample/'*) printf 'static\n' ;;
        *profile*'/runtime-sample/'*) printf 'runtime\n' ;;
        *) exit 3 ;;
      esac
    fi
    ;;
esac
"""


@dataclass
class CiRun:
    process: subprocess.CompletedProcess[str]
    summary: str
    calls: list[str]

    def has_step(self, name: str, status: str) -> bool:
        return bool(
            re.search(rf"^{re.escape(name)}\s+{status}\s+\d+s$", self.summary, re.M)
        )

    def assert_result(self, code: int, label: str) -> None:
        assert self.process.returncode == code, self.process.stderr
        assert re.findall(r"^RESULT: (\w+)", self.summary, re.M) == [label]
        assert re.findall(r"^RESULT: (\w+)", self.process.stderr, re.M) == [label]


@pytest.fixture
def run_ci(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    home = tmp_path / "home"
    bin_dir = tmp_path / "bin"
    for directory in (scripts, home, bin_dir):
        directory.mkdir(parents=True, exist_ok=True)
    script = shutil.copy2(CI_SCRIPT, scripts)
    calls = tmp_path / "calls"

    # Limit PATH to shell utilities that the copied script needs and tools we
    # explicitly fake. Even a missing tool cannot fall through to the host.
    for utility in ("basename", "date", "dirname", "mkdir", "sed", "tail", "tee", "tr"):
        target = shutil.which(utility, path="/usr/bin:/bin")
        assert target is not None
        (bin_dir / utility).symlink_to(target)

    def run(
        *args, host_os="Linux", missing=(), fail_on="", handoffs=False, sandbox_output=""
    ):
        for tool in ("git", "uname", "uv", "docker", "php", "composer", "node", "npx", "install.sh"):
            if tool in missing:
                continue
            path = (repo if tool == "install.sh" else bin_dir) / tool
            path.write_text(STUB.replace("INSERT_TOOL", tool), encoding="utf-8")
            path.chmod(0o755)

        if handoffs:
            for profile in ("static", "runtime"):
                directory = repo / "evals" / "handoff" / f"{profile}-sample"
                directory.mkdir(parents=True)
                (directory / "provenance.json").write_text("{}", encoding="utf-8")

        result = subprocess.run(
            ["/bin/bash", script, *args],
            cwd=repo,
            env={
                "HOME": str(home),
                "PATH": str(bin_dir),
                "LC_ALL": "C",
                "CI_TEST_OS": host_os,
                "CI_TEST_SHA": HEAD_SHA,
                "CI_TEST_CALLS": str(calls),
                "CI_TEST_FAIL_ON": fail_on,
                "CI_TEST_SANDBOX_OUTPUT": sandbox_output,
            },
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
        [summary] = repo.glob("var/ci-local/*/summary.txt")
        return CiRun(
            result, summary.read_text(encoding="utf-8"),
            calls.read_text(encoding="utf-8").splitlines(),
        )

    return run


def _commands(runs, fragment):
    return [call for call in runs.calls if fragment in call]


def test_summary_status_wrong_sha(run_ci):
    run = run_ci("--reviewed-sha", "b" * 40)
    run.assert_result(1, "FAIL")
    assert run.has_step("Verify reviewed commit", "FAIL")
    assert run.calls == ["git rev-parse HEAD"] * 2


def test_summary_status_failed_command_stops_default_gate(run_ci):
    run = run_ci(fail_on="uv sync")
    run.assert_result(1, "FAIL")
    assert run.has_step("uv lock --check", "PASS")
    assert run.has_step("uv sync --locked --extra test", "FAIL")
    assert "exit 2" in run.summary
    assert run.calls == ["uv lock --check", "uv sync --locked --extra test", "git rev-parse HEAD"]


def test_summary_status_full_default_success(run_ci):
    run = run_ci("--reviewed-sha", HEAD_SHA)
    run.assert_result(0, "PASS")
    assert run.has_step(f"Verify reviewed commit ({HEAD_SHA})", "PASS")
    assert run.has_step("install.sh --verify", "PASS")
    assert run.has_step(f"pytest evals/harness/tests ({DEFAULT_MARKERS})", "PASS")
    assert run.has_step("measure-plan010-artifact-path.py --profile ci", "PASS")
    assert _commands(run, "python -m pytest") == [
        f"uv run --locked --extra test python -m pytest -m {DEFAULT_MARKERS} evals/harness/tests -q"
    ]
    assert len(_commands(run, "composer install")) == 1
    assert run.calls[-1] == "git rev-parse HEAD"


def test_summary_status_missing_prerequisites_are_nonfatal(run_ci):
    run = run_ci("--docker", missing=("uv", "composer", "docker"))
    run.assert_result(0, "PASS")
    assert "Missing prerequisites:" in run.summary
    assert run.has_step("uv lock --check / uv sync", "SKIP")
    assert run.has_step("composer install (php-tools)", "SKIP")
    assert run.has_step("validators, pytest, Plan 010 measurement", "SKIP")
    assert run.has_step("Docker-boundary jobs", "SKIP")
    assert run.has_step("install.sh --verify", "PASS")
    assert run.calls == ["install.sh --verify", "git rev-parse HEAD"]


def test_summary_status_non_linux_skips_both_shards_and_keeps_static_handoff(run_ci):
    run = run_ci("--docker", host_os="Darwin", handoffs=True)
    run.assert_result(0, "PASS")
    assert run.has_step(SANDBOX_STEP, "SKIP")
    assert run.has_step(GENERATED_STEP, "SKIP")
    assert "non-Linux host" in run.summary
    assert _commands(run, f"-m {SANDBOX_MARKERS} ") == []
    assert _commands(run, f"-m {GENERATED_MARKERS} ") == []
    assert len(_commands(run, f"-m {DEFAULT_MARKERS} ")) == 1
    assert run.has_step("re-certify handoff: runtime-sample (profile=runtime)", "SKIP")
    assert run.has_step("re-certify handoff: static-sample", "PASS")
    [recertification] = _commands(run, "recertify_wordpress_executor_packet.py")
    assert "--profile static" in recertification


@pytest.mark.parametrize("fail_on", ["", SANDBOX_MARKERS], ids=["pass", "collection-error"])
def test_summary_status_linux_runs_both_shards_and_handoff_after_failure(run_ci, fail_on):
    run = run_ci("--docker", fail_on=fail_on, handoffs=True)
    if fail_on:
        run.assert_result(1, "FAIL")
    else:
        run.assert_result(0, "PASS")
    assert run.has_step(SANDBOX_STEP, "FAIL" if fail_on else "PASS")
    assert run.has_step(GENERATED_STEP, "PASS")
    assert len(_commands(run, f"-m {SANDBOX_MARKERS} ")) == 1
    assert len(_commands(run, f"-m {GENERATED_MARKERS} ")) == 1
    assert run.has_step("re-certify handoff: runtime-sample", "PASS")
    assert run.has_step("re-certify handoff: static-sample", "PASS")
    assert len(_commands(run, "recertify_wordpress_executor_packet.py")) == 2


@pytest.mark.parametrize(
    ("sandbox_output", "expected"),
    [
        ("35 skipped, 3130 deselected, 1 warning in 1.80s", "SKIP"),
        ("1 passed, 34 skipped, 3130 deselected in 1.80s", "PASS"),
    ],
    ids=["all-skipped", "some-ran"],
)
def test_summary_status_linux_pytest_reports_skips(run_ci, sandbox_output, expected):
    run = run_ci("--docker", sandbox_output=sandbox_output)
    run.assert_result(0, "PASS")
    assert run.has_step(SANDBOX_STEP, expected)
    assert run.has_step(GENERATED_STEP, "PASS")
    assert len(_commands(run, f"-m {SANDBOX_MARKERS} ")) == 1
    assert len(_commands(run, f"-m {GENERATED_MARKERS} ")) == 1


def test_summary_status_shards_fix_verbosity_despite_inherited_quiet(run_ci):
    run = run_ci("--docker", sandbox_output="35 skipped, 3130 deselected in 1.14s")
    for markers in (SANDBOX_MARKERS, GENERATED_MARKERS):
        [command] = _commands(run, f"-m {markers} ")
        assert "--verbosity=-1" in command.split()
    assert run.has_step(SANDBOX_STEP, "SKIP")
