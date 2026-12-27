"""Unit tests for the release pipeline's planning and notes scripts, and for
the changelog the pipeline assembles passing the repository's lint rules."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / ".github" / "scripts"

# The shapes below are the ones antsibull-changelog 0.38 really writes:
# ``release_summary`` is a plain string under ``changes``, ``plugins`` and
# ``objects`` are mappings keyed by plugin or object type, and ``modules`` is a
# plain list. The fixture mirrors an assembled ``changelog.yaml`` section.
ASSEMBLED_CHANGELOG = {
    "ancestor": None,
    "releases": {
        "0.1.0": {
            "changes": {
                "bugfixes": ["Fix a thing."],
                "minor_changes": [
                    "Initialize the ``zaephor.podman`` collection skeleton with lint, test, and CI gates."
                ],
                "release_summary": ("First real release of the collection, cut by the automated release pipeline.\n"),
            },
            "fragments": ["fix.yml", "initial.yml", "summary.yml"],
            "plugins": {"lookup": [{"description": "Look up test entries.", "name": "podman_test", "namespace": None}]},
            "release_date": "2026-12-23",
        }
    },
}

EXPECTED_0_1_0_NOTES = """\
First real release of the collection, cut by the automated release pipeline.

## Minor Changes

- Initialize the ``zaephor.podman`` collection skeleton with lint, test, and CI gates.

## Bugfixes

- Fix a thing.

## New Plugins

### Lookup

- `podman_test` - Look up test entries.
"""


def load_script(name: str) -> ModuleType:
    """Import a script from .github/scripts/, which sits on no import path."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


plan_release = load_script("plan_release")
release_notes = load_script("release_notes")


def git(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(
        ["git", "-c", "user.name=pytest", "-c", "user.email=pytest@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="module")
def changelog_config() -> dict:
    return yaml.safe_load((REPO_ROOT / "changelogs" / "config.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("sections", "expected"),
    [
        ({"major_changes"}, "1.0.0"),
        ({"breaking_changes"}, "1.0.0"),
        ({"major_changes", "minor_changes"}, "1.0.0"),
        ({"minor_changes"}, "0.2.0"),
        ({"bugfixes"}, "0.1.1"),
        ({"security_fixes"}, "0.1.1"),
        ({"trivial"}, "0.1.1"),
    ],
)
def test_bump_follows_the_largest_fragment_section(sections: set[str], expected: str) -> None:
    assert plan_release.next_version("0.1.0", ["v0.1.0"], sections, ["0.1.0"]) == expected


def test_no_pending_fragments_means_no_release() -> None:
    assert plan_release.next_version("0.2.0", ["v0.1.0"], set(), ["0.1.0"]) is None


def test_first_release_uses_the_version_galaxy_yml_declares() -> None:
    assert plan_release.next_version("0.1.0", [], {"minor_changes"}, []) == "0.1.0"


def test_bumps_start_from_the_newest_tag_not_from_galaxy_yml() -> None:
    """A release pull request sets galaxy.yml to its planned version, so a
    hand-made tag above that version is where the next bump starts."""
    assert plan_release.next_version("0.1.0", ["v0.1.0", "v0.1.3"], {"bugfixes"}, ["0.1.0", "0.1.3"]) == "0.1.4"


def test_assembled_but_untagged_release_fails_planning() -> None:
    """Before the first tag exists, a recorded release means the first
    publish failed or is still running; no second release may be planned."""
    with pytest.raises(plan_release.UntaggedReleaseError, match="tag v0.1.0 is missing"):
        plan_release.next_version("0.1.0", [], {"minor_changes"}, ["0.1.0"])


def test_recorded_release_above_the_newest_tag_fails_planning() -> None:
    """v0.1.0 is tagged, 0.1.1 was assembled by a merge whose publish failed,
    and a new fragment is pending: the plan must not skip over 0.1.1."""
    with pytest.raises(plan_release.UntaggedReleaseError, match=r"holds 0\.1\.1 but tag v0\.1\.1 is missing"):
        plan_release.next_version("0.1.1", ["v0.1.0"], {"bugfixes"}, ["0.1.0", "0.1.1"])


def test_every_recorded_release_needs_its_own_tag() -> None:
    """A hole in the middle of the history is refused too, although the
    newest recorded release and the newest tag agree."""
    with pytest.raises(plan_release.UntaggedReleaseError) as raised:
        plan_release.next_version("0.1.2", ["v0.1.0", "v0.1.2"], {"bugfixes"}, ["0.1.0", "0.1.1", "0.1.2"])
    assert raised.value.versions == ["0.1.1"]


def test_several_untagged_releases_are_all_named() -> None:
    with pytest.raises(plan_release.UntaggedReleaseError) as raised:
        plan_release.next_version("0.1.2", ["v0.1.0"], {"bugfixes"}, ["0.1.0", "0.1.1", "0.1.2"])
    assert raised.value.versions == ["0.1.1", "0.1.2"]
    assert "holds 0.1.1 and 0.1.2 but tags v0.1.1 and v0.1.2 are missing" in str(raised.value)


def test_a_tag_without_a_recorded_release_is_never_reused() -> None:
    assert plan_release.next_version("0.1.0", ["v0.1.0", "v0.1.1"], {"bugfixes"}, ["0.1.0"]) == "0.1.2"


@pytest.mark.parametrize("version", ["0.1", "0.1.0.0", "v0.1.0-beta", ""])
def test_unparsable_versions_fail_planning(version: str) -> None:
    with pytest.raises(plan_release.PlanError, match="cannot parse"):
        plan_release.next_version(version, [], {"minor_changes"}, [])
    with pytest.raises(plan_release.PlanError, match="cannot parse"):
        plan_release.next_version("0.1.0", [version], {"minor_changes"}, [])


def test_scan_fragments_unions_sections_and_skips_other_files(tmp_path: Path) -> None:
    (tmp_path / "a.yml").write_text("minor_changes:\n  - A\n", encoding="utf-8")
    (tmp_path / "b.yaml").write_text("bugfixes:\n  - B\n", encoding="utf-8")
    (tmp_path / ".hidden.yml").write_text("major_changes:\n  - nope\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("not a fragment\n", encoding="utf-8")
    assert plan_release.scan_fragments(tmp_path) == {"minor_changes", "bugfixes"}


def test_scan_fragments_rejects_a_non_mapping_fragment(tmp_path: Path) -> None:
    (tmp_path / "bad.yml").write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(plan_release.PlanError, match="not a section mapping"):
        plan_release.scan_fragments(tmp_path)


def test_git_tags_lists_release_tags_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git("init", "--quiet", str(tmp_path))
    (tmp_path / "file").write_text("", encoding="utf-8")
    git("add", "file", cwd=tmp_path)
    git("commit", "--quiet", "-m", "init", cwd=tmp_path)
    for tag in ("v0.1.0", "v0.1.1", "v1", "release", "v0.2.0-rc1"):
        git("tag", tag, cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    assert plan_release.git_tags() == ["v0.1.0", "v0.1.1", "v0.2.0-rc1", "v1"]


def test_git_tags_outside_a_repository_fails_as_a_plan_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    with pytest.raises(plan_release.PlanError, match="cannot list the release tags"):
        plan_release.git_tags()


@pytest.fixture
def release_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repository whose changelog records 0.1.0 and which has a pending
    bugfix fragment, so the plan is 0.1.1 once v0.1.0 is tagged."""
    git("init", "--quiet", str(tmp_path))
    (tmp_path / "galaxy.yml").write_text("---\nnamespace: zaephor\nname: podman\nversion: 0.1.0\n", encoding="utf-8")
    (tmp_path / "changelogs" / "fragments").mkdir(parents=True)
    (tmp_path / "changelogs" / "changelog.yaml").write_text(
        "---\nancestor: null\nreleases:\n  0.1.0:\n    changes:\n      minor_changes:\n        - Initial.\n",
        encoding="utf-8",
    )
    (tmp_path / "changelogs" / "fragments" / "fix.yml").write_text("bugfixes:\n  - Fix a thing.\n", encoding="utf-8")
    (tmp_path / "file").write_text("", encoding="utf-8")
    git("add", ".", cwd=tmp_path)
    git("commit", "--quiet", "-m", "init", cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output.txt"))
    return tmp_path


class PlanRun(NamedTuple):
    """What one run of the planner CLI left behind."""

    status: int
    stderr: str
    output: list[str]  # the lines appended to GITHUB_OUTPUT
    waiting: list[str]  # the fetches and sleeps it performed while waiting


@pytest.fixture
def plan_cli(monkeypatch: pytest.MonkeyPatch) -> Callable[..., PlanRun]:
    """Run the planner CLI over the current directory, with the tag fetch and
    the sleep recorded instead of performed."""
    calls: list[str] = []
    monkeypatch.setattr(plan_release, "fetch_tags", lambda: calls.append("fetch"))
    monkeypatch.setattr(plan_release.time, "sleep", lambda seconds: calls.append(f"sleep {seconds:g}"))

    def run(*args: str) -> PlanRun:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status = plan_release.main(list(args))
        output_path = Path(os.environ["GITHUB_OUTPUT"])
        output = output_path.read_text(encoding="utf-8").splitlines() if output_path.exists() else []
        return PlanRun(status, stderr.getvalue(), output, list(calls))

    return run


def test_cli_plans_from_the_tags_of_the_repository(release_repo: Path, plan_cli) -> None:
    git("tag", "v0.1.0", cwd=release_repo)
    run = plan_cli()
    assert (run.status, run.output, run.waiting) == (0, ["pending=true", "version=0.1.1"], [])


def test_cli_without_pending_fragments_reports_nothing_to_release(release_repo: Path, plan_cli) -> None:
    git("tag", "v0.1.0", cwd=release_repo)
    (release_repo / "changelogs" / "fragments" / "fix.yml").unlink()
    run = plan_cli()
    assert (run.status, run.output, run.waiting) == (0, ["pending=false", "version="], [])


def test_cli_fails_at_once_on_a_recorded_release_without_a_tag(release_repo: Path, plan_cli) -> None:
    run = plan_cli()
    assert run.status == 1
    assert "tag v0.1.0 is missing" in run.stderr
    assert (run.output, run.waiting) == ([], [])


def test_cli_waits_out_the_tag_of_a_recorded_release(
    release_repo: Path, monkeypatch: pytest.MonkeyPatch, plan_cli
) -> None:
    """The tag-and-release job pushes v0.1.0 while the maintenance job that
    the same merge started is already planning: the plan waits for it."""
    tags = iter([[], ["v0.1.0"], ["v0.1.0"]])
    monkeypatch.setattr(plan_release, "git_tags", lambda: next(tags))
    monkeypatch.setattr(plan_release.time, "monotonic", lambda: 0.0)
    run = plan_cli("--wait-for-tag", "480")
    assert (run.status, run.output) == (0, ["pending=true", "version=0.1.1"])
    assert "waiting for the tag of 0.1.0" in run.stderr
    assert run.waiting == ["sleep 15", "fetch"]


def test_cli_gives_up_waiting_when_the_tag_never_lands(
    release_repo: Path, monkeypatch: pytest.MonkeyPatch, plan_cli
) -> None:
    clock = iter(range(0, 10_000, 200))
    monkeypatch.setattr(plan_release, "git_tags", list)
    monkeypatch.setattr(plan_release.time, "monotonic", lambda: float(next(clock)))
    run = plan_cli("--wait-for-tag", "480")
    assert (run.status, run.output) == (1, [])
    assert "tag v0.1.0 is missing" in run.stderr and "Rerun it" in run.stderr
    # Two polls fit in the 480 seconds; the third one is past the deadline.
    assert run.waiting == ["sleep 15", "fetch", "sleep 15", "fetch"]


def test_cli_waits_for_no_other_planning_error(release_repo: Path, plan_cli) -> None:
    git("tag", "v0.1.0", cwd=release_repo)
    git("tag", "v0.2.0-rc1", cwd=release_repo)
    run = plan_cli("--wait-for-tag", "480")
    assert run.status == 1
    assert "cannot parse" in run.stderr
    assert run.waiting == []


def test_assembled_section_renders_as_release_notes(changelog_config: dict) -> None:
    notes = release_notes.render_release_notes(ASSEMBLED_CHANGELOG, changelog_config, "0.1.0")
    assert notes == EXPECTED_0_1_0_NOTES

    lines = notes.splitlines()
    assert lines[0] == "First real release of the collection, cut by the automated release pipeline."
    assert not any(line.startswith("- ") and len(line) <= 3 for line in lines)
    assert "## Release Summary" not in notes


def test_plugins_are_keyed_by_plugin_type(changelog_config: dict) -> None:
    changelog = {
        "releases": {
            "0.2.0": {
                "changes": {},
                "plugins": {
                    "lookup": [{"description": "Look up entries.", "name": "entries", "namespace": None}],
                    "filter": [{"description": "Filter.", "name": "by_name", "namespace": None}],
                },
            }
        }
    }
    notes = release_notes.render_release_notes(changelog, changelog_config, "0.2.0")
    assert "## New Plugins" in notes
    assert "### Filter" in notes
    assert "### Lookup" in notes
    assert "- `entries` - Look up entries." in notes


def test_objects_are_keyed_by_object_type(changelog_config: dict) -> None:
    changelog = {
        "releases": {
            "0.2.0": {
                "changes": {},
                "objects": {"role": [{"description": "Manage a guest.", "name": "guest"}]},
            }
        }
    }
    notes = release_notes.render_release_notes(changelog, changelog_config, "0.2.0")
    assert "## New Roles\n\n- `guest` - Manage a guest." in notes


def test_module_namespaces_are_rendered(changelog_config: dict) -> None:
    changelog = {
        "releases": {
            "0.2.0": {
                "changes": {},
                "modules": [
                    {"description": "Manage a container.", "name": "container", "namespace": "podman"},
                    {"description": "Pod facts.", "name": "pod_info", "namespace": None},
                ],
            }
        }
    }
    notes = release_notes.render_release_notes(changelog, changelog_config, "0.2.0")
    assert "- `podman.container` - Manage a container." in notes
    assert "- `pod_info` - Pod facts." in notes


def test_sections_follow_the_configured_order(changelog_config: dict) -> None:
    changelog = {
        "releases": {
            "0.2.0": {
                "changes": {
                    "bugfixes": ["Fixed."],
                    "minor_changes": ["Added."],
                    "trivial": ["internal"],
                }
            }
        }
    }
    notes = release_notes.render_release_notes(changelog, changelog_config, "0.2.0")
    assert notes.index("## Minor Changes") < notes.index("## Bugfixes")
    assert "internal" not in notes


def test_missing_release_section_fails_rendering(changelog_config: dict) -> None:
    with pytest.raises(release_notes.NotesError, match="no section for 9.9.9"):
        release_notes.render_release_notes(ASSEMBLED_CHANGELOG, changelog_config, "9.9.9")


def test_notes_cli_fails_when_the_release_was_never_assembled(tmp_path: Path) -> None:
    """The tag-and-release job relies on this step to prove the merged pull
    request assembled the release; nothing is written when it did not."""
    (tmp_path / "changelogs").mkdir()
    shutil.copy(REPO_ROOT / "changelogs" / "config.yaml", tmp_path / "changelogs" / "config.yaml")
    (tmp_path / "changelogs" / "changelog.yaml").write_text("---\nancestor: null\nreleases: {}\n", encoding="utf-8")
    output = tmp_path / "notes.md"
    status = release_notes.main(
        ["--changelog", str(tmp_path / "changelogs" / "changelog.yaml"), "--version", "0.1.0", "--output", str(output)]
    )
    assert status == 1
    assert not output.exists()


def test_scaffold_first_release_is_the_declared_version() -> None:
    """The live, unreleased scaffold must plan exactly v0.1.0 (issue #2)."""
    galaxy = yaml.safe_load((REPO_ROOT / "galaxy.yml").read_text(encoding="utf-8"))
    sections = plan_release.scan_fragments(REPO_ROOT / "changelogs" / "fragments")
    changelog = REPO_ROOT / "changelogs" / "changelog.yaml"
    released: list[str] = []
    if changelog.is_file():
        assembled = yaml.safe_load(changelog.read_text(encoding="utf-8")) or {}
        released = list(assembled.get("releases") or {})
    if not sections or released:
        pytest.skip("the first release has been assembled already; scaffold check no longer applies")
    assert plan_release.next_version(galaxy["version"], [], sections, released) == "0.1.0"


def test_assembled_release_passes_the_repository_yamllint_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the maintenance job commits must keep main green: assemble the
    pending fragments exactly as the workflow does, then lint the output
    with the repository's own .yamllint."""
    yamllint_config = pytest.importorskip("yamllint.config")
    yamllint_linter = pytest.importorskip("yamllint.linter")
    if shutil.which("antsibull-changelog") is None or shutil.which("ansible-doc") is None:
        pytest.skip("antsibull-changelog and ansible-core from requirements-dev.txt are not installed")
    collection = tmp_path / "collections" / "ansible_collections" / "zaephor" / "podman"
    (collection / "changelogs" / "fragments").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "galaxy.yml", collection / "galaxy.yml")
    # The configuration is what the test is about; the scaffold changelog and
    # the fragments come from here so the test does not depend on how far the
    # repository's own release history has come.
    shutil.copy(REPO_ROOT / "changelogs" / "config.yaml", collection / "changelogs" / "config.yaml")
    (collection / "changelogs" / "changelog.yaml").write_text("---\nancestor: null\nreleases: {}\n", encoding="utf-8")
    (collection / "changelogs" / "fragments" / "a.yml").write_text(
        "---\nminor_changes:\n"
        "  - Add an approval-gated release pipeline that keeps one release pull request, assembles\n"
        "    the changelog with ``antsibull-changelog release``, and tags and publishes GitHub\n"
        "    releases when it merges.\n",
        encoding="utf-8",
    )
    (collection / "changelogs" / "fragments" / "b.yml").write_text(
        "---\nbugfixes:\n  - Fix a thing.\n", encoding="utf-8"
    )
    monkeypatch.setenv("ANSIBLE_COLLECTIONS_PATH", str(tmp_path / "collections"))
    subprocess.run(
        ["antsibull-changelog", "release", "--version", "0.1.0"],
        cwd=collection,
        check=True,
        capture_output=True,
        text=True,
    )

    config = yamllint_config.YamlLintConfig((REPO_ROOT / ".yamllint").read_text(encoding="utf-8"))
    problems = yamllint_linter.run((collection / "changelogs" / "changelog.yaml").read_text(encoding="utf-8"), config)
    assert not [problem for problem in problems if problem.level == "error"], problems
    rst = (collection / "CHANGELOG.rst").read_text(encoding="utf-8")
    # The end-of-file-fixer and trailing-whitespace pre-commit hooks run over
    # every file of main once the release pull request merges.
    assert rst.endswith("\n") and not rst.endswith("\n\n")
    assert not any(line != line.rstrip() for line in rst.splitlines())
