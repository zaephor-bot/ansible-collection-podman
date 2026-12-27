# zaephor.podman

An Ansible collection for managing [Podman](https://podman.io) containers and
configuration on managed hosts.

The repository currently holds the collection skeleton only: the layout, the
lint gates, the test scaffolds, and the CI that all later content goes
through. No plugins or roles are distributed yet, and nothing below should be
read as a claim that any exist.

## Requirements

- ansible-core `>=2.21.0` on the controller.
- Podman on the managed hosts, once content lands. The integration smoke and
  the Molecule scenario already need a working Podman runtime on the machine
  that runs them.

## Installation

The collection is installed from git. It is not published to Ansible
Galaxy, and no Galaxy publish exists.

```console
$ ansible-galaxy collection install git+https://github.com/zaephor-org/ansible-collection-podman.git
```

Any branch or commit ref installs with the same `,<ref>` syntax, for example
`git+https://github.com/zaephor-org/ansible-collection-podman.git,main`.

## Usage

Nothing is distributed yet, so there is nothing to invoke. This section
documents the content once it lands. Playbooks reach it through the
collection's fully qualified names under `zaephor.podman`:

```yaml
---
- name: Manage Podman with zaephor.podman
  hosts: all
  tasks: []
```

## Development

Python 3.13 and the toolchain pinned in `requirements-dev.txt`:

```console
$ python -m pip install --requirement requirements-dev.txt
$ ansible-galaxy collection install --requirements-file tests/molecule/default/collections.yml
```

The second line installs the `containers.podman` collection the test suites
use, pinned exactly; ansible-lint resolves module names against the
installed collections only, so it has to run before the gates.

actionlint ships no wheel: download its pinned release tarball outside the
working tree, verify it against the published checksum, and put its
directory on `PATH`, as the lint job of `.github/workflows/ci.yml` does.

### Linting

`yamllint .`, `ruff check .`, `ansible-lint`, and `actionlint` exit zero over
the whole tree with the configurations `.yamllint`, `ruff.toml`,
`.ansible-lint`, and `.github/actionlint.yaml`. `.github/scripts/lint-gates.sh`
runs them in one go; it refuses to start with any tool version other than the
pinned one, and a gate with no targets announces the skip instead of passing
silently. The same checks run as pre-commit hooks (`pre-commit run
--all-files`), where the actionlint hook builds the pinned release from
source and needs a Go toolchain.

`.github/dependabot.yml` proposes updates for `requirements-dev.txt` and for
the commit SHAs the workflow pins its actions to. The hook revisions in
`.pre-commit-config.yaml` are bumped by hand with `requirements-dev.txt`, and
the unit tests fail when the two drift apart.

### Testing

- **Unit** — `python -m pytest tests/unit` checks the collection metadata
  that neither ansible-galaxy nor ansible-test verifies, that the tool pins
  agree between `requirements-dev.txt`, `.pre-commit-config.yaml` and the CI
  workflow, and how `.github/scripts/lint-gates.sh` behaves when a pin is
  missing, a tool version differs, a gate fails, or a gate has no targets.
- **Sanity** — `tests/run-sanity.sh` copies the working tree into a fresh
  `ansible_collections/zaephor/podman` layout under a temporary directory and
  runs `ansible-test sanity` there; ansible-test refuses any other layout,
  and the staged copy also makes it test every file instead of only the
  changed ones.
- **Molecule** — `molecule test` from `tests/` runs the `default` scenario
  under `tests/molecule/` (see [tests/molecule/README.md](tests/molecule/README.md)).
  The podman driver starts one container and the ansible provisioner
  converges on it through the podman connection plugin.
- **Integration smoke** — `python -m pytest tests/integration` applies
  `tests/integration/targets/smoke.yml` with `ansible-playbook` against the
  local Podman runtime: the first application creates the container and the
  second must change nothing; check mode must report the missing container
  as a change without creating it, and no change once it is converged. The
  suite fails, it never skips, when no Podman runtime is there.

## Changelog

Changelog entries live in `changelogs/fragments/` as antsibull-changelog
fragments; `changelogs/config.yaml` declares the sections they may use.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability privately.

## License

[MIT](LICENSE)
