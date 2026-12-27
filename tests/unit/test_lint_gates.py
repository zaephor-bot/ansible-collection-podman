"""Behaviour of .github/scripts/lint-gates.sh.

Every test runs the script inside a throwaway git repository with stub tools
on PATH, so each one proves a way the gates refuse to pass without having
linted anything.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ".github/scripts/lint-gates.sh"
REQUIREMENTS = "requirements-dev.txt"
COLLECTIONS = "tests/molecule/default/collections.yml"
TOOLS = ("yamllint", "ansible-lint", "ruff", "actionlint")

# One stub stands in for every lint tool. `-version`/`--version` reports the
# version in <TOOL>_VERSION followed by the text in <TOOL>_TRAILER; anything
# else is the gate itself, which is recorded in $GATE_LOG and exits with
# <TOOL>_STATUS.
STUB = """\
#!/usr/bin/env bash
tool="$(basename "$0")"
tool="${tool//-/_}"
tool="${tool^^}"
if [[ "$1" == -version || "$1" == --version ]]; then
  version_var="${tool}_VERSION"
  trailer_var="${tool}_TRAILER"
  echo "$(basename "$0") ${!version_var}${!trailer_var}"
  exit 0
fi
echo "$(basename "$0")${*:+ $*}" >> "$GATE_LOG"
status_var="${tool}_STATUS"
exit "${!status_var:-0}"
"""
# ansible-doc prints a module's documentation when its collection is
# installed, and nothing (exit code 0 either way) when it is not.
ANSIBLE_DOC_STUB = """\
#!/usr/bin/env bash
printf '%s\\n' "${ANSIBLE_DOC_OUTPUT-documentation of containers.podman.podman_container}"
"""

# ansible-galaxy lists the installed collections from ANSIBLE_GALAXY_OUTPUT.
ANSIBLE_GALAXY_STUB = """\
#!/usr/bin/env bash
printf '%s\\n' "${ANSIBLE_GALAXY_OUTPUT-}"
"""
# The stubs that are not lint tools, by name.
STUBS = {"ansible-doc": ANSIBLE_DOC_STUB, "ansible-galaxy": ANSIBLE_GALAXY_STUB}


def pins() -> dict[str, str]:
    """Return the version every gate expects: the requirements-dev.txt pin of
    each pip tool and ACTIONLINT_PIN of the gate script for actionlint."""
    found = {"actionlint": actionlint_pin()}
    for line in (ROOT / REQUIREMENTS).read_text(encoding="utf-8").splitlines():
        name, separator, version = line.partition("==")
        if separator:
            found[name.split("[")[0]] = version
    return found


def actionlint_pin() -> str:
    match = re.search(r'^readonly ACTIONLINT_PIN="([^"]+)"$', (ROOT / SCRIPT).read_text(encoding="utf-8"), re.M)
    assert match, f"{SCRIPT} declares no ACTIONLINT_PIN"
    return match.group(1)


def podman_listing(version: str) -> str:
    """Return `ansible-galaxy collection list` output showing containers.podman at `version`."""
    return f"# /stub\nCollection        Version\n----------------- -------\ncontainers.podman {version}"


def podman_pin() -> str:
    match = re.search(r'^\s+version: "([^"]+)"$', (ROOT / COLLECTIONS).read_text(encoding="utf-8"), re.M)
    assert match, f"{COLLECTIONS} declares no containers.podman version"
    return match.group(1)


def stage_repo(parent: Path, requirements: str, workflows: tuple[str, ...]) -> Path:
    """Build a git repository holding the gate script, a requirements file and
    `workflows` as empty workflow files; everything else a gate targets is there too."""
    repo = parent / "repo"
    (repo / ".github" / "scripts").mkdir(parents=True)
    (repo / ".github" / "workflows").mkdir()
    shutil.copy(ROOT / SCRIPT, repo / SCRIPT)
    (repo / REQUIREMENTS).write_text(requirements, encoding="utf-8")
    for name in workflows:
        (repo / ".github" / "workflows" / name).write_text("---\n", encoding="utf-8")
    (repo / "meta").mkdir()
    (repo / "meta" / "runtime.yml").write_text('---\nrequires_ansible: ">=2.21.0"\n', encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_placeholder.py").write_text("", encoding="utf-8")
    (repo / "tests" / "molecule" / "default").mkdir(parents=True)
    shutil.copy(ROOT / COLLECTIONS, repo / COLLECTIONS)
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    return repo


def run_gates(
    repo: Path,
    parent: Path,
    env: dict[str, str] | None = None,
    tools: tuple[str, ...] = TOOLS,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the gate script in `repo` with stub `tools` on PATH.

    Returns the process result and the gate invocations the stubs recorded.
    """
    bin_dir = parent / "bin"
    bin_dir.mkdir(exist_ok=True)
    for tool in (*tools, "ansible-doc", "ansible-galaxy"):
        stub = bin_dir / tool
        stub.write_text(STUBS.get(tool, STUB), encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    gate_log = parent / "gate.log"
    if gate_log.exists():
        gate_log.unlink()
    # Unless a test overrides them in `env`, every stub reports its pinned
    # version. PATH holds the stubs and the system directories only, so a
    # tool installed in the caller's environment cannot stand in for a
    # missing stub.
    environment = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "GATE_LOG": str(gate_log),
        "ANSIBLE_GALAXY_OUTPUT": podman_listing(podman_pin()),
        **{f"{tool.upper().replace('-', '_')}_VERSION": pins()[tool] for tool in tools},
        **(env or {}),
    }
    result = subprocess.run(
        ["bash", str(repo / SCRIPT)],
        cwd=repo,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    gates = gate_log.read_text(encoding="utf-8").splitlines() if gate_log.exists() else []
    return result, gates


@pytest.fixture
def gates(tmp_path: Path) -> Callable[..., tuple[subprocess.CompletedProcess[str], list[str]]]:
    """Run the gate script over a staged repository built from the arguments."""
    return lambda **options: run_gates(
        stage_repo(
            tmp_path,
            options.pop("requirements", (ROOT / REQUIREMENTS).read_text(encoding="utf-8")),
            options.pop("workflows", ("ci.yml",)),
        ),
        tmp_path,
        env=options.pop("env", None),
        tools=options.pop("tools", TOOLS),
    )


def test_pinned_tools_run_every_gate(gates) -> None:
    result, invoked = gates()
    assert result.returncode == 0, result.stderr
    assert "all gates green" in result.stdout
    assert "SKIP" not in result.stdout
    assert invoked == ["yamllint .", "ansible-lint", "ruff check .", "actionlint -shellcheck= -pyflakes="]


def test_a_missing_pin_fails_before_any_gate_runs(gates) -> None:
    requirements = "".join(
        line for line in (ROOT / REQUIREMENTS).read_text(encoding="utf-8").splitlines(keepends=True)
        if not line.startswith("yamllint==")
    )
    result, invoked = gates(requirements=requirements)
    assert result.returncode != 0
    assert "ERROR" in result.stderr and "yamllint" in result.stderr and "pin" in result.stderr
    assert invoked == []


def test_a_wrong_tool_version_fails_even_when_another_tool_on_the_line_shows_the_pin(gates) -> None:
    # The real `ansible-lint --version` first line also carries the versions of
    # ansible-core and ansible-compat, which may already match the pin.
    result, invoked = gates(
        env={
            "ANSIBLE_LINT_VERSION": "25.1.0",
            "ANSIBLE_LINT_TRAILER": f" using ansible-core:{pins()['ansible-core']} "
            f"ansible-compat:{pins()['ansible-lint']}",
        }
    )
    assert result.returncode != 0
    assert "ansible-lint" in result.stderr and "25.1.0" in result.stderr and pins()["ansible-lint"] in result.stderr
    assert invoked == []


def test_an_installed_podman_collection_other_than_the_pin_fails(gates) -> None:
    other = "1.20.0"
    result, invoked = gates(env={"ANSIBLE_GALAXY_OUTPUT": podman_listing(other)})
    assert result.returncode != 0
    assert other in result.stderr and podman_pin() in result.stderr
    assert invoked == []


def test_a_tool_that_reports_no_version_fails(gates) -> None:
    result, invoked = gates(env={"RUFF_VERSION": ""})
    assert result.returncode != 0
    assert "ruff" in result.stderr and "no version" in result.stderr
    assert invoked == []


def test_a_missing_tool_fails(gates) -> None:
    result, invoked = gates(tools=("yamllint", "ansible-lint", "actionlint"))
    assert result.returncode != 0
    assert "ruff" in result.stderr and "not on PATH" in result.stderr
    assert invoked == []


def test_a_failing_gate_fails_the_run(gates) -> None:
    result = gates(env={"RUFF_STATUS": "2"})[0]
    assert result.returncode == 2
    assert "all gates green" not in result.stdout


def test_a_gate_without_targets_is_skipped_loudly(gates) -> None:
    result, invoked = gates(workflows=())
    assert result.returncode == 0, result.stderr
    assert "SKIP actionlint" in result.stdout
    assert [call for call in invoked if call.startswith("actionlint")] == []


@pytest.mark.parametrize("workflow", ["ci.yml", "ci.yaml"])
def test_both_workflow_extensions_are_targets_for_actionlint(gates, workflow: str) -> None:
    result, invoked = gates(workflows=(workflow,))
    assert result.returncode == 0, result.stderr
    assert "SKIP actionlint" not in result.stdout
    assert invoked[-1] == "actionlint -shellcheck= -pyflakes="


def test_a_missing_collection_for_ansible_lint_fails_with_the_install_hint(gates) -> None:
    result, invoked = gates(env={"ANSIBLE_DOC_OUTPUT": ""})
    assert result.returncode != 0
    assert "containers.podman.podman_container" in result.stderr
    assert "ansible-galaxy collection install" in result.stderr
    assert invoked == []
