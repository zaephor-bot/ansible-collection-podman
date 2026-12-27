#!/usr/bin/env bash
# Run every lint gate over the repository with the tool versions pinned in
# requirements-dev.txt (actionlint ships no wheel and is pinned below).
#
# A missing tool, a missing pin, or any version other than the pin fails the
# run before a gate starts. A gate whose target set is empty prints a SKIP
# banner instead of passing silently.
#
# Usage: .github/scripts/lint-gates.sh
set -euo pipefail

readonly REQUIREMENTS="requirements-dev.txt"
# Kept equal to the actionlint revision in .pre-commit-config.yaml and to the
# ACTIONLINT_VERSION of the CI lint job by tests/unit/test_collection_metadata.py.
readonly ACTIONLINT_PIN="1.7.12"
# ansible-lint resolves module names against the installed collections only.
readonly COLLECTION_REQUIREMENTS="tests/molecule/default/collections.yml"

cd "$(git rev-parse --show-toplevel)"

say() { printf 'lint-gates: %s\n' "$*"; }
die() { printf 'lint-gates: ERROR: %s\n' "$*" >&2; exit 1; }

# Print the version pinned for a tool in requirements-dev.txt, for example
# `26.11.1` for `ansible-lint==26.11.1` or `26.11.0` for
# `molecule-plugins[podman]==26.11.0`. Nothing else counts as a pin.
pin_of() {
  local pin
  pin="$(grep --extended-regexp "^${1}(\[[^]]+\])?==" "$REQUIREMENTS" |
    head --lines=1 | cut --delimiter='=' --fields=3-)" || true
  [[ "$pin" =~ ^[0-9][0-9A-Za-z.+_-]*$ ]] ||
    die "requirements-dev.txt has no exact pin for '$1'; expected a '${1}==<version>' line"
  printf '%s\n' "$pin"
}

# Fail unless `tool` reports exactly the pinned version on the first line of
# its version output. The pip tools name themselves there (`yamllint 1.38.0`,
# `ruff 0.17.8`, `ansible-lint 26.11.1 using ansible-core:2.21.7
# ansible-compat:26.11.1`), actionlint prints the bare number (`1.7.12`):
# the version is the field after the tool's name, or the first field when the
# line does not name it. That field alone is compared, as a whole, so a
# version anywhere else on the line cannot satisfy the pin.
require() {
  local tool="$1" pin="$2" flag="$3" first reported
  if ! command -v "$tool" >/dev/null 2>&1; then
    die "$tool $pin is not on PATH; the README's Development section lists how to install the pinned tools"
  fi
  first="$("$tool" "$flag" 2>/dev/null | head --lines=1 || true)"
  reported="$(awk -v tool="$tool" '{ print ($1 == tool) ? $2 : $1 }' <<< "$first")"
  [[ "$reported" == "$pin" ]] ||
    die "$tool $pin is required, but the one on PATH reports '${reported:-no version}'"
  say "$tool $pin"
}

# Every file of the working tree outside tool caches and build output.
list_files() {
  find . \( -name .ansible -o -name .cache -o -name .git -o -name .pytest_cache \
    -o -name .ruff_cache -o -name .venv -o -name __pycache__ -o -name dist -o -path ./tests/output \) -prune \
    -o -type f -print
}

# Number of listed files whose path matches the extended regular expression.
count_matching() {
  local count
  count="$(list_files | grep --extended-regexp --count -- "$1" || true)"
  printf '%s\n' "${count:-0}"
}

# The version collections.yml pins for containers.podman. That file pins one
# collection, so its first `version:` line is the pin.
collection_pin() {
  local pin
  pin="$(awk '$1 == "version:" { gsub(/"/, "", $2); print $2; exit }' "$COLLECTION_REQUIREMENTS")" || true
  [[ "$pin" =~ ^[0-9][0-9A-Za-z.+_-]*$ ]] ||
    die "$COLLECTION_REQUIREMENTS has no version for containers.podman"
  printf '%s\n' "$pin"
}

# Fail unless the containers.podman collection on the collection path is the
# pinned version: the ansible-doc check above only proves that some version is
# installed.
require_collection() {
  local pin installed
  pin="$(collection_pin)"
  installed="$(ansible-galaxy collection list containers.podman 2>/dev/null |
    awk '$1 == "containers.podman" { print $2; exit }')" || true
  [[ "$installed" == "$pin" ]] ||
    die "containers.podman $pin is required, but the installed one is '${installed:-missing}'; install it with: ansible-galaxy collection install --requirements-file $COLLECTION_REQUIREMENTS"
  say "containers.podman $pin"
}

# Run a gate, unless it has nothing to lint: an empty target set is announced
# with a banner, never passed over in silence.
gate() {
  local name="$1" targets="$2"
  shift 2
  if (( targets == 0 )); then
    say "*********************************************************************"
    say "SKIP $name: it has no targets, so this gate checked nothing"
    say "*********************************************************************"
    return 0
  fi
  say "RUN $name: $targets file(s)"
  "$@"
}

main() {
  # Assign each pin first: a missing one must abort the run here, not vanish
  # into an empty argument.
  local yamllint_pin ansible_lint_pin ruff_pin
  yamllint_pin="$(pin_of yamllint)"
  ansible_lint_pin="$(pin_of ansible-lint)"
  ruff_pin="$(pin_of ruff)"

  require yamllint "$yamllint_pin" --version
  require ansible-lint "$ansible_lint_pin" --version
  require ruff "$ruff_pin" --version
  require actionlint "$ACTIONLINT_PIN" -version

  if [[ -z "$(ansible-doc -t module containers.podman.podman_container 2>/dev/null)" ]]; then
    die "ansible-doc does not know containers.podman.podman_container; install it with: ansible-galaxy collection install --requirements-file $COLLECTION_REQUIREMENTS"
  fi
  require_collection

  gate yamllint "$(count_matching '\.ya?ml$')" yamllint .
  gate ansible-lint "$(count_matching '^\./(meta|plugins|roles|playbooks|tests)/.*\.ya?ml$')" ansible-lint
  gate ruff "$(count_matching '\.py$')" ruff check .
  # Shellcheck and pyflakes stay off, as in the pre-commit hook, so the result
  # does not depend on what else is on PATH.
  gate actionlint "$(count_matching '^\./\.github/workflows/[^/]+\.ya?ml$')" actionlint -shellcheck= -pyflakes=

  say "all gates green"
}

main "$@"
