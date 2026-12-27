#!/usr/bin/env bash
# Run ansible-test sanity against a staged copy of the collection.
#
# ansible-test only runs inside an ansible_collections/<namespace>/<name>
# layout, so this script copies the working tree (minus development-only
# paths) into a scratch tree and runs sanity there, which also makes it test
# every file instead of only the changed ones. The scratch tree is always a
# fresh temporary directory, so the checkout itself is never written to.
# Usage:
#
#   tests/run-sanity.sh [extra ansible-test sanity options]
#
# Requires ansible-core and the shellcheck pinned in requirements-dev.txt on PATH.
set -euo pipefail

root="$(git rev-parse --show-toplevel)"

if ! command -v ansible-test >/dev/null 2>&1; then
  echo "error: ansible-test is not on PATH; install ansible-core first" >&2
  exit 1
fi

# ansible-test's shellcheck test runs whichever shellcheck is on PATH, so its
# version is checked here: a missing or different one fails the run.
shellcheck_pin="$(sed -nE 's/^shellcheck-py==([0-9]+\.[0-9]+\.[0-9]+)\.[0-9]+$/\1/p' "$root/requirements-dev.txt")"
if [[ -z "$shellcheck_pin" ]]; then
  echo "error: requirements-dev.txt has no shellcheck-py pin" >&2
  exit 1
fi
if ! command -v shellcheck >/dev/null 2>&1; then
  echo "error: shellcheck is not on PATH; install the pinned toolchain from requirements-dev.txt" >&2
  exit 1
fi
shellcheck_found="$(shellcheck --version | awk '$1 == "version:" { print $2 }')"
if [[ "$shellcheck_found" != "$shellcheck_pin" ]]; then
  echo "error: shellcheck $shellcheck_pin is required, but the one on PATH is $shellcheck_found" >&2
  exit 1
fi

scratch="$(mktemp -d)"
# ansible-test leaves a virtualenv cache under the staged copy, in read-only
# directories that rm alone cannot remove.
trap 'chmod -R u+w "$scratch" && rm -rf -- "$scratch"' EXIT

stage="$scratch/ansible_collections/zaephor/podman"
mkdir -p "$stage"
# Development-only paths: what galaxy.yml's build_ignore keeps out of the
# artifact (except tests/, which sanity checks), the repository metadata, and
# the tool caches. __pycache__ matches at any depth.
tar -C "$root" \
  --exclude=./.ansible --exclude=./.cache --exclude=./.git --exclude=./.github \
  --exclude=./.pytest_cache --exclude=./.ruff_cache --exclude=./.venv \
  --exclude=./dist --exclude=./tests/output --exclude=__pycache__ \
  -cf - . | tar -C "$stage" -xf -

printf 'sanity: staged the collection at %s\n' "$stage"
cd "$stage"
# No exec: the EXIT trap above must run once ansible-test is done.
# -v makes ansible-test name each sanity test that has no target to check, so an
# empty plugins/ tree does not run silently.
ansible-test sanity -v --python "$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" "$@"
