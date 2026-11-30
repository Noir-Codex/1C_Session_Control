---
name: python-quality-gate
description: Runs evidence-based Python quality checks for 1C Session Control using the repository's configured tests, linting, formatting, typing, and regression tooling. Use after Python changes and before QA acceptance.
---

# Python Quality Gate

Discover the project's tooling before assuming commands.

Inspect pyproject.toml, requirements files, pytest config, Ruff config, type-checker config, build scripts, and CI.

Use existing project commands first. Do not silently migrate tooling.

For changed Python code, run applicable configured checks:
1. syntax/import validation;
2. targeted pytest;
3. affected integration tests;
4. lint;
5. formatting check;
6. type check;
7. broader regression suite when warranted.

If a category has no configured tool, report NOT CONFIGURED, not PASS.

Prefer behavioral regression tests over implementation-detail tests.

For network/async code, test relevant timeout, reconnect, cleanup, duplicate/retry, and failure behavior.

Report each command, exit status, concise result, and owning component for failures.
