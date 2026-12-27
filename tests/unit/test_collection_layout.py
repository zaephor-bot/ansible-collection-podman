"""Layout contract of the collection skeleton."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
# Every plugin type ansible loads from plugins/<type>/.
PLUGIN_TYPES = (
    "action",
    "become",
    "callback",
    "connection",
    "doc_fragments",
    "filter",
    "inventory",
    "lookup",
    "module_utils",
    "modules",
    "strategy",
    "test",
    "vars",
)
# Directories that git only tracks through their placeholder file until
# content lands.
PLACEHOLDER_DIRECTORIES = ("roles", "playbooks", "docs", *(f"plugins/{kind}" for kind in PLUGIN_TYPES))


def test_every_plugin_type_has_its_directory() -> None:
    missing = [kind for kind in PLUGIN_TYPES if not (ROOT / "plugins" / kind).is_dir()]
    assert not missing, f"plugins/ lacks the type directories {missing}"


def test_placeholder_directories_exist_and_their_gitkeep_is_empty() -> None:
    """git does not track empty directories, so each one carries a `.gitkeep`.

    The file has to stay empty: with so much as a newline in it, the
    end-of-file-fixer hook strips that newline, and `pre-commit run --all-files`
    leaves the checkout dirty.
    """
    for directory in PLACEHOLDER_DIRECTORIES:
        marker = ROOT / directory / ".gitkeep"
        assert marker.is_file(), f"{directory}/.gitkeep is missing"
        assert marker.read_bytes() == b"", f"{directory}/.gitkeep is not empty"


def test_runtime_declares_the_ansible_core_floor_the_readme_states() -> None:
    runtime = yaml.safe_load((ROOT / "meta" / "runtime.yml").read_text(encoding="utf-8"))
    requires = runtime["requires_ansible"]
    assert isinstance(requires, str) and requires.startswith(">="), requires
    assert requires in (ROOT / "README.md").read_text(encoding="utf-8"), "the README states another floor"
