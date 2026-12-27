"""Guardrails of the CI workflow definition."""

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
# The lint gates, every test suite, the build, and the install smoke.
REQUIRED_JOBS = {"lint", "unit", "sanity", "molecule", "integration", "build", "install-smoke"}
# `owner/repo@<40 hex>`: the only form of `uses` that cannot be moved under the job.
PINNED_ACTION = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def steps(job: str) -> list[dict]:
    return workflow()["jobs"][job]["steps"]


def run_scripts(job: str) -> str:
    return "\n".join(step.get("run", "") for step in steps(job))


def test_every_stage_has_its_job() -> None:
    jobs = workflow()["jobs"]
    assert REQUIRED_JOBS <= set(jobs), f"missing jobs: {sorted(REQUIRED_JOBS - set(jobs))}"
    assert jobs["install-smoke"]["needs"] == "build", "the install smoke must install the built artifact"


def test_actions_are_pinned_to_commit_shas() -> None:
    """A tag or a branch is mutable; only a commit SHA fixes what a job runs."""
    for name, job in workflow()["jobs"].items():
        for step in job["steps"]:
            if "uses" in step:
                assert PINNED_ACTION.match(step["uses"]), f"{name}: {step['uses']} is not pinned to a commit SHA"


def test_lint_job_installs_the_pinned_tools_and_runs_every_gate() -> None:
    lint = run_scripts("lint")
    assert "requirements-dev.txt" in lint
    assert ".github/scripts/lint-gates.sh" in lint
    # actionlint comes from a checksum-verified release tarball, never from a
    # remote script piped into a shell.
    assert "sha256sum --check --strict" in lint
    assert "| bash" not in lint


def test_build_fails_without_an_artifact() -> None:
    uploads = [step for step in steps("build") if "upload-artifact" in step.get("uses", "")]
    assert uploads, "the build job uploads no artifact"
    assert uploads[0]["with"]["if-no-files-found"] == "error"


def test_install_smoke_takes_its_versions_from_the_pinned_sources() -> None:
    """Neither the ansible-core version nor the artifact name is hardcoded:
    the job installs the requirements-dev.txt toolchain and dist/*.tar.gz, so
    a version bump travels with the files that declare it."""
    smoke = run_scripts("install-smoke")
    assert "requirements-dev.txt" in smoke
    assert "dist/*.tar.gz" in smoke
    assert not re.search(r"ansible-core==|\d+\.\d+\.\d+\.tar\.gz", smoke), smoke


def test_scripts_the_workflow_runs_by_path_are_executable() -> None:
    """git only preserves the executable bit that the working tree carries
    when the scripts are added, and the workflow runs both by path."""
    for script in (".github/scripts/lint-gates.sh", "tests/run-sanity.sh"):
        assert os.access(ROOT / script, os.X_OK), f"{script} is not executable"
