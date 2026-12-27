"""Guardrails of the release workflow and behaviour of its shell steps.

The shell steps run here the way GitHub runs them (``bash -e -o pipefail``)
inside a throwaway git repository with ``gh`` and ``ansible-galaxy`` stubs on
PATH, so each test proves a way the release publishes, refuses to publish, or
updates its pull request without reaching GitHub.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = "release.yml"
# `owner/repo@<40 hex>`: the only form of `uses` that cannot be moved under the job.
PINNED_ACTION = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
# A `${{ expression }}` in a step's `env`; the tests resolve it from a value table.
EXPRESSION = re.compile(r"\$\{\{ ?(.+?) ?\}\}")
MAINTENANCE = "release-pr"
PUBLISH = "tag-and-release"
RELEASE_BRANCH = "release/next"

# Every call is recorded in $TOOL_LOG. `gh release view` reports a release
# when GH_RELEASE_EXISTS is set; `gh pr list` answers with the pull requests
# in GH_PULL_REQUESTS, filtered by the caller's own jq expression, so the
# step's selection logic runs for real.
GH_STUB = """\
#!/usr/bin/env bash
echo "gh $*" >> "$TOOL_LOG"
case "$1 $2" in
  "release view")
    [ -z "${GH_RELEASE_EXISTS:-}" ] && exit 1
    exit 0
    ;;
  "pr list")
    filter=""
    previous=""
    for argument in "$@"; do
      [ "$previous" = "--jq" ] && filter="$argument"
      previous="$argument"
    done
    printf '%s' "$GH_PULL_REQUESTS" | jq "$filter"
    exit 0
    ;;
esac
"""
# `ansible-galaxy collection build` produces the tarball galaxy.yml names.
ANSIBLE_GALAXY_STUB = """\
#!/usr/bin/env bash
echo "ansible-galaxy $*" >> "$TOOL_LOG"
output=""
previous=""
for argument in "$@"; do
  [ "$previous" = "--output-path" ] && output="$argument"
  previous="$argument"
done
mkdir -p "$output"
python - "$output" <<'EOF'
import pathlib
import sys

import yaml

galaxy = yaml.safe_load(open("galaxy.yml", encoding="utf-8"))
name = f"{galaxy['namespace']}-{galaxy['name']}-{galaxy['version']}.tar.gz"
pathlib.Path(sys.argv[1], name).write_bytes(b"not really a tarball")
EOF
"""
GALAXY = """\
---
namespace: zaephor
name: podman
version: 0.1.0
readme: README.md
authors:
  - zaephor-org
description: An Ansible collection for managing Podman on hosts.
license:
  - MIT
license_file: LICENSE
repository: https://github.com/zaephor-org/ansible-collection-podman
dependencies: {}
"""
ASSEMBLED = """\
---
ancestor: null
releases:
  0.1.0:
    changes:
      minor_changes:
        - Initialize the ``zaephor.podman`` collection.
    fragments:
      - initial.yml
    release_date: '2026-12-27'
"""
NOTES = "## Minor Changes\n\n- Initialize the ``zaephor.podman`` collection.\n"
# The step outputs the tests hand to the steps that read them.
RELEASE_0_1_0 = {"steps.release.outputs.version": "0.1.0"}
PLAN_0_1_0 = {"steps.plan.outputs.version": "0.1.0"}


def workflow(name: str = RELEASE) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def triggers(name: str) -> dict:
    """The `on:` block; YAML 1.1 readers key it as a boolean when unquoted."""
    data = workflow(name)
    return data["on"] if "on" in data else data[True]


def step(job: str, name: str) -> dict:
    (found,) = [item for item in workflow()["jobs"][job]["steps"] if item.get("name") == name]
    return found


def action_pins(name: str) -> set[str]:
    return {item["uses"] for job in workflow(name)["jobs"].values() for item in job["steps"] if "uses" in item}


def test_actions_are_pinned_to_commit_shas() -> None:
    """A tag or a branch is mutable; only a commit SHA fixes what a job runs."""
    for name, job in workflow()["jobs"].items():
        for item in job["steps"]:
            if "uses" in item:
                assert PINNED_ACTION.match(item["uses"]), f"{name}: {item['uses']} is not pinned to a commit SHA"
    assert action_pins(RELEASE) <= action_pins("ci.yml"), "release.yml pins an action ci.yml does not"


def test_every_job_has_a_timeout() -> None:
    for name, job in workflow()["jobs"].items():
        assert isinstance(job["timeout-minutes"], int), f"{name} runs without a timeout"


def test_no_workflow_listens_for_tag_pushes_or_uses_pull_request_target() -> None:
    """The tag the release job creates is made with GITHUB_TOKEN and starts no
    workflow; pull_request_target would hand a fork pull request a write token."""
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        events = triggers(path.name)
        assert "pull_request_target" not in events, path.name
        push = events.get("push") if isinstance(events, dict) else None
        assert not isinstance(push, dict) or "tags" not in push, f"{path.name} triggers on a tag push"


def test_permissions_are_scoped_to_what_each_job_does() -> None:
    """The default is read-only. The maintenance job raises it to push the
    release branch and to open or edit its pull request; the publish job, the
    only other one, to create the tag and the release. Nothing else exists."""
    jobs = workflow()["jobs"]
    assert workflow()["permissions"] == {"contents": "read"}
    assert jobs[MAINTENANCE]["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert jobs[PUBLISH]["permissions"] == {"contents": "write"}
    assert set(jobs) == {MAINTENANCE, PUBLISH}


def test_branch_literals_agree_with_the_values_at_the_top_of_the_file() -> None:
    """A job-level `if` cannot read the env block, so the branch names are
    spelled out there too; a mismatch would silently never release."""
    values = workflow()["env"]
    condition = workflow()["jobs"][PUBLISH]["if"]
    assert values["RELEASE_BRANCH"] == RELEASE_BRANCH
    assert f"github.event.pull_request.head.ref == '{values['RELEASE_BRANCH']}'" in condition
    assert triggers(RELEASE)["push"]["branches"] == ["main"]
    assert "github.event.pull_request.base.ref == 'main'" in condition


def test_maintenance_runs_only_on_pushes_to_the_default_branch() -> None:
    assert workflow()["jobs"][MAINTENANCE]["if"] == "github.event_name == 'push'"


def test_publish_runs_only_for_the_merged_release_pull_request() -> None:
    condition = workflow()["jobs"][PUBLISH]["if"]
    for guard in (
        "github.event_name == 'pull_request'",
        "github.event.pull_request.merged == true",
        "github.event.pull_request.head.repo.full_name == github.repository",
    ):
        assert guard in condition
    assert "||" not in condition


def test_the_merge_job_tags_and_publishes_itself() -> None:
    """No tag-push event, no second workflow: the job that handles the merge
    creates the tag on the merge commit and attaches what it built."""
    publish = step(PUBLISH, "Publish the GitHub release")
    assert publish["env"]["MERGE_SHA"] == "${{ github.event.pull_request.merge_commit_sha }}"
    assert publish["env"]["ARTIFACT"] == "${{ steps.build.outputs.artifact }}"
    script = publish["run"]
    assert 'gh release create "$tag" "$ARTIFACT"' in script and '--target "$MERGE_SHA"' in script
    build = step(PUBLISH, "Build the collection artifact")["run"]
    assert "ansible-galaxy collection build --force --output-path dist" in build
    assert 'echo "ARTIFACT=$artifact" >> "$GITHUB_OUTPUT"' in build


def test_the_plan_waits_out_the_publish_job_within_the_job_timeout() -> None:
    """Merging the release pull request starts both jobs together; while
    fragments are pending, the plan must not fail on the release the merge
    recorded before the publish job has tagged it."""
    timeout = workflow()["jobs"][MAINTENANCE]["timeout-minutes"] * 60
    wait = int(workflow()["env"]["TAG_WAIT_SECONDS"])
    assert 0 < wait < timeout
    assert step(MAINTENANCE, "Plan the next release")["run"].endswith('--wait-for-tag "$TAG_WAIT_SECONDS"')


def test_both_jobs_install_a_toolchain_that_pins_the_changelog_assembler_exactly() -> None:
    """The jobs install the file named at the top of the workflow; whatever
    assembles the changelog must come from it at an exact version, like
    every other tool, or dependabot cannot keep it current."""
    requirements = workflow()["env"]["REQUIREMENTS"]
    for job in workflow()["jobs"]:
        assert step(job, "Install the pinned toolchain")["run"].endswith('--requirement "$REQUIREMENTS"')
    pins = {}
    for line in (ROOT / requirements).read_text(encoding="utf-8").splitlines():
        name, separator, version = line.partition("==")
        if separator and not name.startswith("#"):
            pins[name.split("[")[0].strip()] = version.strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", pins["antsibull-changelog"]), pins


# ---- behaviour of the shell steps -----------------------------------------


def write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=pytest",
            "-c",
            "user.email=pytest@example.com",
            "-c",
            "init.defaultBranch=main",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def outputs(path: Path) -> dict[str, str]:
    """Parse a GITHUB_OUTPUT file into its key=value pairs."""
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A clone of a bare `origin` holding the files the release steps read,
    with the merge commit of the release pull request as its head."""
    origin = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", "--bare", str(origin)], check=True)
    (repo / "changelogs").mkdir(parents=True)
    (repo / ".github" / "scripts").mkdir(parents=True)
    git("init", "--quiet", cwd=repo)
    (repo / "galaxy.yml").write_text(GALAXY, encoding="utf-8")
    (repo / "changelogs" / "changelog.yaml").write_text(ASSEMBLED, encoding="utf-8")
    shutil.copy(ROOT / "changelogs" / "config.yaml", repo / "changelogs" / "config.yaml")
    shutil.copy(ROOT / ".github" / "scripts" / "release_notes.py", repo / ".github" / "scripts" / "release_notes.py")
    git("add", ".", cwd=repo)
    git("commit", "--quiet", "-m", "chore(release): v0.1.0", cwd=repo)
    git("remote", "add", "origin", str(origin), cwd=repo)
    git("push", "--quiet", "origin", "HEAD:refs/heads/main", cwd=repo)
    return repo


@pytest.fixture
def run_step(tmp_path: Path) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Run one workflow step's shell as GitHub does, with the step's `env`
    resolved from the `values` table and the tool stubs on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # A wrapper, not a symlink: an interpreter reached through a symlink
    # outside its virtualenv does not find that virtualenv's packages.
    write_executable(bin_dir / "python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    write_executable(bin_dir / "gh", GH_STUB)
    write_executable(bin_dir / "ansible-galaxy", ANSIBLE_GALAXY_STUB)
    base = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "TOOL_LOG": str(tmp_path / "tools.log"),
        "GITHUB_OUTPUT": str(tmp_path / "output.txt"),
        "RUNNER_TEMP": str(tmp_path),
        "GH_PULL_REQUESTS": "[]",
        "RELEASE_BRANCH": RELEASE_BRANCH,
        "GITHUB_REF_NAME": "main",
    }

    def run(
        job: str,
        name: str,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        values: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        environment = {**base, **(env or {})}
        table = {"github.token": "token", **(values or {})}
        for key, value in step(job, name).get("env", {}).items():

            def resolve(match: re.Match) -> str:
                assert match.group(1) in table, f"the test gives no value for ${{{{ {match.group(1)} }}}}"
                return table[match.group(1)]

            environment[key] = EXPRESSION.sub(resolve, str(value))
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step(job, name)["run"]],
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    return run


@pytest.fixture
def calls(tmp_path: Path) -> Callable[[], list[str]]:
    """The `gh` and `ansible-galaxy` invocations the stubs recorded so far."""
    log = tmp_path / "tools.log"
    return lambda: log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_the_merge_is_tagged_and_published_with_the_assembled_notes(
    tmp_path: Path, checkout: Path, run_step, calls
) -> None:
    merge_sha = git("rev-parse", "HEAD", cwd=checkout)
    read = run_step(PUBLISH, "Read the release from galaxy.yml", checkout)
    assert read.returncode == 0, read.stderr
    assert outputs(tmp_path / "output.txt") == {"version": "0.1.0", "namespace": "zaephor", "name": "podman"}
    # What the steps read is what the earlier step wrote.
    release = {f"steps.release.outputs.{key}": value for key, value in outputs(tmp_path / "output.txt").items()}
    for name in (
        "Render the release notes",
        "Refuse to overwrite an existing tag or release",
        "Build the collection artifact",
    ):
        result = run_step(PUBLISH, name, checkout, values=release)
        assert result.returncode == 0, result.stdout + result.stderr
    assert outputs(tmp_path / "output.txt")["ARTIFACT"] == "dist/zaephor-podman-0.1.0.tar.gz"
    assert (checkout / "dist" / "zaephor-podman-0.1.0.tar.gz").is_file()
    published = run_step(
        PUBLISH,
        "Publish the GitHub release",
        checkout,
        values={
            **release,
            "github.event.pull_request.merge_commit_sha": merge_sha,
            "steps.build.outputs.artifact": "dist/zaephor-podman-0.1.0.tar.gz",
        },
    )
    assert published.returncode == 0, published.stderr
    assert calls() == [
        "gh release view v0.1.0",
        "ansible-galaxy collection build --force --output-path dist",
        f"gh release create v0.1.0 dist/zaephor-podman-0.1.0.tar.gz --target {merge_sha} --title v0.1.0 "
        f"--notes-file {tmp_path}/release-notes.md",
    ]
    # The notes are exactly the assembled section of the changelog.
    assert (tmp_path / "release-notes.md").read_text(encoding="utf-8") == NOTES


def test_an_existing_tag_stops_the_job_before_anything_is_built(
    tmp_path: Path, checkout: Path, run_step, calls
) -> None:
    git("tag", "v0.1.0", cwd=checkout)
    git("push", "--quiet", "origin", "v0.1.0", cwd=checkout)
    refused = run_step(PUBLISH, "Refuse to overwrite an existing tag or release", checkout, values=RELEASE_0_1_0)
    assert refused.returncode != 0
    assert "::error::tag v0.1.0 already exists; refusing to overwrite it" in refused.stdout
    assert calls() == [], "the tag check runs first and needs no gh call"


def test_an_existing_release_stops_the_job(tmp_path: Path, checkout: Path, run_step) -> None:
    refused = run_step(
        PUBLISH,
        "Refuse to overwrite an existing tag or release",
        checkout,
        env={"GH_RELEASE_EXISTS": "1"},
        values=RELEASE_0_1_0,
    )
    assert refused.returncode != 0
    assert "::error::a GitHub release for v0.1.0 already exists; refusing to overwrite it" in refused.stdout


def test_a_changelog_without_the_release_section_stops_the_job_before_tagging(
    tmp_path: Path, checkout: Path, run_step, calls
) -> None:
    (checkout / "changelogs" / "changelog.yaml").write_text("---\nancestor: null\nreleases: {}\n", encoding="utf-8")
    rendered = run_step(PUBLISH, "Render the release notes", checkout, values=RELEASE_0_1_0)
    assert rendered.returncode == 1
    assert "release_notes: changelog.yaml holds no section for 0.1.0" in rendered.stderr
    assert not (tmp_path / "release-notes.md").exists()
    assert calls() == []


@pytest.mark.skipif(shutil.which("jq") is None, reason="the gh stub filters `pr list` with jq")
@pytest.mark.parametrize(
    ("open_pull_requests", "expected"),
    [
        ([], "pr create --base main --head release/next --title chore(release): v0.1.0 --body-file"),
        # A fork pull request that happens to be on a branch of the same name
        # is not the release pull request.
        ([{"number": 9, "headRefName": RELEASE_BRANCH, "isCrossRepository": True}], "pr create --base main"),
        ([{"number": 7, "headRefName": RELEASE_BRANCH, "isCrossRepository": False}], "pr edit 7"),
        (
            [
                {"number": 4, "headRefName": "feature", "isCrossRepository": False},
                {"number": 7, "headRefName": RELEASE_BRANCH, "isCrossRepository": False},
                {"number": 9, "headRefName": RELEASE_BRANCH, "isCrossRepository": True},
            ],
            "pr edit 7",
        ),
    ],
)
def test_the_release_pull_request_is_opened_or_updated_in_place(
    tmp_path: Path,
    checkout: Path,
    run_step,
    calls,
    open_pull_requests: list[dict],
    expected: str,
) -> None:
    (tmp_path / "release-notes.md").write_text(NOTES, encoding="utf-8")
    result = run_step(
        MAINTENANCE,
        "Open or update the release pull request",
        checkout,
        env={"GH_PULL_REQUESTS": json.dumps(open_pull_requests)},
        values=PLAN_0_1_0,
    )
    assert result.returncode == 0, result.stderr
    (listed, updated) = calls()
    assert listed.startswith("gh pr list --state open --limit 100 --json number,headRefName,isCrossRepository --jq")
    assert updated.startswith(f"gh {expected} "), updated
    assert updated.endswith(f"--body-file {tmp_path}/pr-body.md")
    body = (tmp_path / "pr-body.md").read_text(encoding="utf-8")
    assert body.startswith("This pull request releases `v0.1.0`.")
    assert "**Does CI run on this pull request?** Not automatically." in body
    assert body.endswith(f"## Changelog for v0.1.0\n\n{NOTES}")
