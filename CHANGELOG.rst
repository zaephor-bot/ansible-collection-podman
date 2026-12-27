============================
Zaephor.Podman Release Notes
============================

.. contents:: Topics

v0.1.0
======

Minor Changes
-------------

- Add an approval-gated release pipeline that keeps one release pull request, assembles the changelog with ``antsibull-changelog release``, and tags and publishes GitHub releases when it merges.
- Add pytest unit tests, an ``ansible-test`` sanity wrapper, a Molecule default scenario, and a Podman integration smoke test that covers idempotence and check mode.
- Add the CI workflow (lint gates, tests, build, install smoke) together with the dependabot and pre-commit configuration.
- Add yamllint, ansible-lint, ruff, and actionlint gates that run the tool versions pinned in ``requirements-dev.txt`` and announce a gate without targets instead of passing it silently.
- Initialize the ``zaephor.podman`` collection with its skeleton and metadata (the plugin directories, ``roles``, ``playbooks``, ``docs``, ``meta/runtime.yml``, and the changelog scaffold).
