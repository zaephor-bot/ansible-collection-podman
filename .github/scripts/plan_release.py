"""Plan the next collection release from the pending changelog fragments.

The release workflow (``.github/workflows/release.yml``) runs this on every
push to the default branch. The rules, from issue #2:

* ``major_changes`` or ``breaking_changes`` fragments bump the major version,
  ``minor_changes`` bumps the minor version, anything else bumps the patch
  version, all from the newest ``vX.Y.Z`` tag;
* with no release tag yet, the first release is the version ``galaxy.yml``
  already declares (the scaffold declares ``0.1.0``);
* no pending fragments means no release pull request;
* every release assembled in ``changelogs/changelog.yaml`` must have its
  ``vX.Y.Z`` tag. One without it means the tag-and-release run for it failed
  or is still running, so planning fails loudly instead of letting
  ``antsibull-changelog release`` merge new fragments into an already
  assembled release section or stack an out-of-order version below it.
  Merging a release pull request starts the maintenance job and the
  tag-and-release job at the same time, so ``--wait-for-tag`` makes the plan
  wait out that job before it fails.

The helpers are pure (plain values in, plain values out) so the unit tests in
``tests/unit/test_release_pipeline.py`` can drive every branch without git or
GitHub. Only the CLI reads the repository.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterable
from pathlib import Path

import yaml

Version = tuple[int, int, int]
VERSION_PATTERN = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
MAJOR_SECTIONS = frozenset({"major_changes", "breaking_changes"})
MINOR_SECTIONS = frozenset({"minor_changes"})
# The glob of the tags the pipeline creates; any other tag is not a release.
TAG_GLOB = "v[0-9]*"
POLL_SECONDS = 15.0


class PlanError(Exception):
    """The repository state does not describe a plannable release."""


def parse_version(text: str) -> Version:
    """Parse ``X.Y.Z`` (an optional ``v`` prefix is tolerated) into integers."""
    match = VERSION_PATTERN.fullmatch(text.strip())
    if match is None:
        raise PlanError(f"cannot parse {text!r} as X.Y.Z") from None
    return tuple(int(part) for part in match.groups())


def format_version(version: Version) -> str:
    return ".".join(str(part) for part in version)


def _joined(parts: list[str]) -> str:
    """``a``, ``a and b``, or ``a, b and c``."""
    if len(parts) < 2:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


class UntaggedReleaseError(PlanError):
    """changelog.yaml records releases that have no tag yet."""

    def __init__(self, untagged: Iterable[Version]) -> None:
        self.versions = [format_version(version) for version in untagged]
        tags = [f"v{version}" for version in self.versions]
        singular = len(tags) == 1
        super().__init__(
            f"changelog.yaml already holds {_joined(self.versions)} but "
            f"{'tag' if singular else 'tags'} {_joined(tags)} {'is' if singular else 'are'} missing; "
            "the tag-and-release run failed or is still running. "
            "Rerun it (or repair it) before planning the next release."
        )


def bump_version(version: Version, sections: Iterable[str]) -> Version:
    """Bump ``version`` by the largest step the fragment sections ask for."""
    present = set(sections)
    if present & MAJOR_SECTIONS:
        return (version[0] + 1, 0, 0)
    if present & MINOR_SECTIONS:
        return (version[0], version[1] + 1, 0)
    return (version[0], version[1], version[2] + 1)


def scan_fragments(directory: Path) -> set[str]:
    """Return the union of the section names used by the pending fragments."""
    sections: set[str] = set()
    if not directory.is_dir():
        return sections
    for path in sorted(directory.iterdir()):
        if path.name.startswith(".") or path.suffix not in (".yml", ".yaml") or not path.is_file():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if data is None:
            continue
        if not isinstance(data, dict):
            raise PlanError(f"fragment {path} is not a section mapping")
        sections.update(data)
    return sections


def next_version(
    galaxy_version: str,
    tag_versions: Iterable[str],
    fragment_sections: Iterable[str],
    released_versions: Iterable[str],
) -> str | None:
    """Return the next release version, or ``None`` when nothing is pending.

    ``tag_versions`` are the ``vX.Y.Z`` tags (none before the first release);
    ``released_versions`` are the versions already assembled in
    ``changelogs/changelog.yaml``. Every recorded release must be tagged.
    """
    sections = set(fragment_sections)
    if not sections:
        return None
    tagged = {parse_version(tag) for tag in tag_versions}
    released = {parse_version(str(version)) for version in released_versions}
    untagged = sorted(released - tagged)
    if untagged:
        raise UntaggedReleaseError(untagged)
    if not tagged:
        return format_version(parse_version(galaxy_version))
    return format_version(bump_version(max(tagged), sections))


def git_tags() -> list[str]:
    """Return the release tags of the git repository around the CLI."""
    result = subprocess.run(
        ["git", "tag", "--list", TAG_GLOB],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise PlanError(f"cannot list the release tags: {result.stderr.strip()}")
    return result.stdout.split()


def fetch_tags() -> None:
    """Fetch the tags of ``origin``; a failure is left to the next poll."""
    subprocess.run(["git", "fetch", "--quiet", "--tags", "origin"], check=False, capture_output=True)


def plan(galaxy_version: str, sections: Iterable[str], released: Iterable[str], wait_seconds: float) -> str | None:
    """``next_version`` over the tags of the repository, waiting out the
    tag-and-release job for at most ``wait_seconds`` when a recorded release
    has no tag yet."""
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            return next_version(galaxy_version, git_tags(), sections, released)
        except UntaggedReleaseError as error:
            if time.monotonic() >= deadline:
                raise
            print(
                f"plan_release: waiting for the tag of {', '.join(error.versions)}; "
                "the tag-and-release job may still be running",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(POLL_SECONDS)
            fetch_tags()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan the next release from the fragments.")
    parser.add_argument("--galaxy", type=Path, default=Path("galaxy.yml"))
    parser.add_argument("--fragments", type=Path, default=Path("changelogs/fragments"))
    parser.add_argument("--changelog", type=Path, default=Path("changelogs/changelog.yaml"))
    parser.add_argument(
        "--wait-for-tag",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help=(
            "when changelog.yaml records a release that has no tag yet, keep fetching the tags "
            "for at most SECONDS before failing"
        ),
    )
    args = parser.parse_args(argv)

    galaxy = yaml.safe_load(args.galaxy.read_text(encoding="utf-8"))
    sections = scan_fragments(args.fragments)
    released: list[str] = []
    if args.changelog.is_file():
        changelog = yaml.safe_load(args.changelog.read_text(encoding="utf-8")) or {}
        released = list(changelog.get("releases") or {})

    try:
        version = plan(galaxy["version"], sections, released, args.wait_for_tag)
    except PlanError as error:
        print(f"plan_release: {error}", file=sys.stderr)
        return 1

    outputs = {"pending": "true" if version else "false", "version": version or ""}
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as handle:
            for key, value in outputs.items():
                handle.write(f"{key}={value}\n")
    if version:
        print(f"planned release {version} from fragment sections: {', '.join(sorted(sections))}")
    else:
        print("no changelog fragments are pending; no release pull request")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
