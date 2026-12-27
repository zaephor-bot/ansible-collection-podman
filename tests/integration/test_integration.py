"""Integration smoke: drive the Podman container in ``targets/smoke.yml``.

The playbook is applied with ``ansible-playbook`` against the inventory in
``hosts``, the Podman runtime of the machine running pytest. Every test
starts with the smoke container absent:

- the first application creates the container and a second changes nothing;
- check mode reports the missing container as a change without creating it;
- check mode reports no change once the container is converged.

Requires a working Podman runtime and the ``containers.podman`` collection
(pinned in ``tests/molecule/default/collections.yml``). Without Podman the
suite fails instead of skipping, so it cannot pass without having tested
anything.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PLAYBOOK = HERE / "targets" / "smoke.yml"
INVENTORY = HERE / "hosts"
CONTAINER = "zaephor-podman-smoke"
ENV = {
    **os.environ,
    # The recap is parsed below, so the default callback wins over any
    # stdout_callback set in the runner's ansible.cfg or environment, and no
    # colour codes land between its counters.
    "ANSIBLE_STDOUT_CALLBACK": "default",
    "ANSIBLE_NOCOLOR": "1",
}


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run `command` and return its result; a command that cannot start fails the test."""
    try:
        return subprocess.run(command, check=False, capture_output=True, text=True, env=ENV, timeout=600)
    except FileNotFoundError:
        pytest.fail(f"`{' '.join(command)}` is not on PATH; the integration smoke needs it")


def remove_container() -> None:
    """Remove the smoke container; its absence is fine, any other error is not."""
    result = run(["podman", "rm", "--force", "--ignore", CONTAINER])
    if result.returncode != 0:
        pytest.fail(
            f"`podman rm {CONTAINER}` exited {result.returncode}; the Podman runtime is not usable:\n"
            f"{result.stdout}{result.stderr}"
        )


def apply_playbook(*options: str) -> str:
    """Apply the smoke playbook with `options` and return its standard output."""
    command = [
        "ansible-playbook",
        "--inventory",
        str(INVENTORY),
        "--extra-vars",
        f"smoke_container={CONTAINER}",
        *options,
        str(PLAYBOOK),
    ]
    result = run(command)
    if result.returncode != 0:
        pytest.fail(f"`{' '.join(command)}` exited {result.returncode}:\n{result.stdout}{result.stderr}")
    return result.stdout


def changed_tasks(output: str) -> int:
    """Count the tasks the PLAY RECAP reports as changed, summed over its hosts."""
    assert "PLAY RECAP" in output, f"ansible-playbook printed no PLAY RECAP:\n{output}"
    counts = re.findall(r"changed=(\d+)", output.split("PLAY RECAP", 1)[1])
    assert counts, f"the recap lists no host, so the playbook matched nothing:\n{output}"
    return sum(int(count) for count in counts)


def container_exists() -> bool:
    result = run(["podman", "container", "exists", CONTAINER])
    if result.returncode not in (0, 1):
        pytest.fail(
            f"`podman container exists {CONTAINER}` exited {result.returncode}:\n{result.stdout}{result.stderr}"
        )
    return result.returncode == 0


@pytest.fixture(autouse=True)
def smoke_container_absent() -> Iterator[None]:
    """Start every test with the smoke container missing and remove it again afterwards."""
    if shutil.which("podman") is None:
        pytest.fail("podman is not on PATH; the integration smoke needs a working Podman runtime")
    remove_container()
    yield
    remove_container()


def test_the_first_application_creates_the_container_and_the_second_changes_nothing() -> None:
    first = apply_playbook()
    assert changed_tasks(first) >= 1, f"the first application created nothing:\n{first}"
    assert container_exists(), "the first application left no container behind"
    second = apply_playbook()
    assert changed_tasks(second) == 0, f"the second application changed tasks:\n{second}"


def test_check_mode_reports_the_missing_container_without_creating_it() -> None:
    checked = apply_playbook("--check")
    assert changed_tasks(checked) >= 1, f"check mode did not report the missing container as a change:\n{checked}"
    assert not container_exists(), "check mode created the container"


def test_check_mode_reports_no_change_once_the_container_is_converged() -> None:
    apply_playbook()
    checked = apply_playbook("--check", "--diff")
    assert changed_tasks(checked) == 0, f"check mode reported changes on a converged container:\n{checked}"
