"""Metadata invariants that neither ansible-galaxy nor ansible-test checks."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
NAMESPACE = "zaephor"
NAME = "podman"
REPOSITORY = "https://github.com/zaephor-org/ansible-collection-podman"
# Development-only trees that must never ship in the built artifact; the
# build_ignore list in galaxy.yml is what keeps them out.
DEV_ONLY = (".github", ".venv", "docs", "tests")
REQUIREMENTS = "requirements-dev.txt"
# The pre-commit repository hosting each pip-pinned lint tool; a hook's `rev`
# is the tool version with a `v` prefix.
PRE_COMMIT_REPOS = {
    "yamllint": "adrienverge/yamllint",
    "ruff": "astral-sh/ruff-pre-commit",
    "ansible-lint": "ansible/ansible-lint",
}
# actionlint ships no wheel: its release is pinned by the pre-commit revision,
# by ACTIONLINT_PIN in the lint gate script, and by the version the CI lint job
# downloads.
ACTIONLINT_REPO = "rhysd/actionlint"
GATE_SCRIPT = ".github/scripts/lint-gates.sh"
WORKFLOW = ".github/workflows/ci.yml"


def load(path: str) -> dict:
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def read_requirements() -> dict[str, str]:
    """Return the `name==version` pins of requirements-dev.txt."""
    pins = {}
    for line in (ROOT / REQUIREMENTS).read_text(encoding="utf-8").splitlines():
        name, separator, version = line.partition("==")
        if separator:
            pins[name.split("[")[0]] = version
    return pins


def pre_commit_repos() -> dict[str, dict]:
    """Map each pre-commit repository, as `owner/name`, to its config block."""
    return {
        repo["repo"].removeprefix("https://github.com/"): repo
        for repo in load(".pre-commit-config.yaml")["repos"]
    }


def workflow_env(name: str) -> set[str]:
    """Return every value `name` takes in any step's `env` of the workflow."""
    return {
        str(step["env"][name])
        for job in load(WORKFLOW)["jobs"].values()
        for step in job.get("steps", [])
        if name in step.get("env", {})
    }


def test_identity_is_pinned() -> None:
    galaxy = load("galaxy.yml")
    assert (galaxy["namespace"], galaxy["name"]) == (NAMESPACE, NAME)
    # A release bumps the version, so only its SemVer shape is pinned here;
    # the CI install-smoke job checks the built artifact against whatever
    # galaxy.yml declares.
    assert re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", str(galaxy["version"]))


def test_license_matches_license_file() -> None:
    galaxy = load("galaxy.yml")
    assert galaxy["license"] == ["MIT"]
    assert (ROOT / galaxy["license_file"]).read_text(encoding="utf-8").startswith("MIT License")


def test_links_point_at_this_repository() -> None:
    galaxy = load("galaxy.yml")
    assert galaxy["repository"] == REPOSITORY
    assert galaxy["homepage"] == REPOSITORY
    assert galaxy["documentation"].startswith(f"{REPOSITORY}/")
    assert galaxy["issues"] == f"{REPOSITORY}/issues"


def test_build_ignore_keeps_development_trees_out_of_the_artifact() -> None:
    ignored = set(load("galaxy.yml")["build_ignore"])
    missing = sorted(set(DEV_ONLY) - ignored)
    assert not missing, f"build_ignore does not exclude development trees: {missing}"


def test_dependencies_are_empty() -> None:
    assert load("galaxy.yml")["dependencies"] == {}


def test_pre_commit_hooks_pin_the_requirements_versions() -> None:
    """Each hook revision must be the requirements-dev.txt pin of its tool.

    dependabot bumps requirements-dev.txt only, so the hook revisions are
    updated by hand to match; drift fails here.
    """
    requirements = read_requirements()
    repos = pre_commit_repos()
    for tool, repository in PRE_COMMIT_REPOS.items():
        assert repos[repository]["rev"] == f"v{requirements[tool]}", (
            f"the {tool} hook revision differs from {REQUIREMENTS}"
        )
    # The ansible-lint hook overrides upstream's floating ansible-core.
    (hook,) = repos[PRE_COMMIT_REPOS["ansible-lint"]]["hooks"]
    assert hook["additional_dependencies"] == [f"ansible-core=={requirements['ansible-core']}"]


def test_actionlint_is_pinned_once() -> None:
    """The gate script pin, the pre-commit revision and the release CI
    downloads must be the same version."""
    repo = pre_commit_repos()[ACTIONLINT_REPO]
    (hook,) = repo["hooks"]
    assert hook["id"] == "actionlint"
    gate_pin = re.search(r'^readonly ACTIONLINT_PIN="([^"]+)"$', (ROOT / GATE_SCRIPT).read_text(), re.MULTILINE)
    assert gate_pin, f"{GATE_SCRIPT} declares no ACTIONLINT_PIN"
    assert workflow_env("ACTIONLINT_VERSION") == {repo["rev"].removeprefix("v")} == {gate_pin.group(1)}, (
        "ACTIONLINT_PIN, the actionlint hook revision and ACTIONLINT_VERSION differ"
    )


def test_changelog_fragments_use_declared_sections() -> None:
    """Every fragment section must be declared in changelogs/config.yaml."""
    config = load("changelogs/config.yaml")
    declared = {section[0] for section in config["sections"]}
    # The prelude and trivial sections are usable without being listed in
    # `sections`: antsibull-changelog reserves them by name.
    declared.update(filter(None, (config.get("prelude_section_name"), config.get("trivial_section_name"))))
    fragments = sorted((ROOT / "changelogs" / config["notesdir"]).glob(f"*.{config['new_fragment_extension']}"))
    for fragment in fragments:
        used = set(yaml.safe_load(fragment.read_text(encoding="utf-8")) or {})
        undeclared = used - declared
        assert not undeclared, f"{fragment.name} uses undeclared sections: {sorted(undeclared)}"
