<!-- AUTO-GENERATED from tools/health/catalog.py. Do not hand-edit. -->
<!-- Regenerate: uv run python -m tools.health.cli render-rules -->

# Code Health Rules Reference

Authoritative catalog of every rule emitted by `flow health scan`.
Levels: `required` fails checks immediately, `scored` feeds 0-100 dimension scores, and `advisory` adds zero penalty.

## Boundaries

| Code | Level | Weight | Opt-In | Languages | Summary |
| --- | --- | --- | --- | --- | --- |
| `no-future-annotations` | `required` | 2 | yes | python | Postponed annotations import inside a runtime-introspected module. |
| `runtime-imports-testing` | `required` | 2.5 | no | python, javascript, typescript | Production module imports a test helper or testing package. |
| `forbidden-import-edge` | `required` | 2.5 | yes | python, javascript, typescript, rust, mojo | Module imports a dependency forbidden for its package boundary. |
| `eager-optional-import` | `required` | 2.5 | yes | python | Optional extra dependency imported eagerly at module top level. |
| `per-call-awaitable-branch` | `required` | 2 | yes | python | Uses `inspect.isawaitable` inside a runtime module. |
| `bypassed-serializer` | `scored` | 1 | yes | python, javascript, typescript | Calls `json.dumps`/`json.loads` directly instead of the shared serializer module. |
| `private-typing-import` | `required` | 2 | yes | python | Imports private `._typing` outside its sibling `typing.py` facade. |
| `js-missing-node-protocol` | `scored` | 0.75 | no | javascript, typescript | Bare Node builtin import missing the `node:` scheme prefix. |
| `mojo-python-interop-leak` | `scored` | 1 | no | mojo | Imports `python` or uses `PythonObject` in a compute module. |

## Cruft

| Code | Level | Weight | Opt-In | Languages | Summary |
| --- | --- | --- | --- | --- | --- |
| `retired-symbol` | `required` | 2 | yes | python, javascript, typescript, rust, mojo, sql, markdown | References a retired symbol listed in repository configuration. |
| `silent-broad-except` | `required` | 3 | no | python, javascript, typescript, mojo | Broad exception handler swallows failure without logging or re-raising. |
| `weak-broad-except` | `scored` | 1.5 | no | python, mojo | Broad `except Exception` logs without a full traceback or uses `print`. |
| `logged-fallback-except` | `advisory` | 0 | no | python | Broad `except Exception` logs traceback and returns a fallback value. |
| `compatibility-shim` | `scored` | 1 | no | python, javascript, typescript | Top-level alias re-assigning an existing class or function name. |
| `single-class-module-helper` | `scored` | 0.75 | no | python | Module-level private `_helper` called only by one class in the same file. |
| `pass-through-wrapper` | `advisory` | 0 | no | python, javascript, typescript | Function forwards identical arguments to one callee without transformation. |
| `dead-private-symbol` | `scored` | 1 | no | python, mojo | Module-level private `_function` has zero references inside the file. |
| `rust-unwrap-in-prod` | `scored` | 1 | no | rust | Calls `.unwrap()` or `.expect()` inside non-test Rust code. |
| `rust-todo-macro` | `required` | 2.5 | no | rust | Unfinished `todo!()` or `unimplemented!()` macro in production Rust code. |
| `rust-allow-dead-code` | `scored` | 1 | no | rust | Suppresses unused code warnings via `#[allow(dead_code)]`. |
| `sql-comment-only-cte` | `scored` | 1 | no | sql | Named CTE body contains only comments or whitespace. |

## Typing

| Code | Level | Weight | Opt-In | Languages | Summary |
| --- | --- | --- | --- | --- | --- |
| `file-type-ignore` | `required` | 3 | no | python, javascript, typescript | Module-wide type-checker disable directive (`ignore-errors`, `@ts-nocheck`). |
| `literal-reflection` | `scored` | 1.5 | no | python | Calls `getattr`/`hasattr`/`setattr`/`delattr` with a literal attribute name. |
| `impossible-isinstance` | `scored` | 2.5 | no | python | Zuban proves `isinstance(x, T)` branch does not overlap the static type. |
| `redundant-isinstance` | `scored` | 2 | no | python | Zuban proves `isinstance(x, T)` is always true for the static type. |
| `isinstance-for-none` | `scored` | 1 | no | python | Uses `isinstance(x, T)` purely to exclude `None` from `T | None`. |
| `local-any-narrowing` | `scored` | 1.5 | no | python | Narrows a value previously erased to `: Any` inside the same module. |
| `internal-any` | `scored` | 0.5 | no | python, typescript | Uses unguarded `: Any` (or `: any`) on internal function signatures. |
| `dict-shadow-struct` | `scored` | 1.5 | no | python | Four or more distinct literal `.get('key')` lookups on one untyped dict. |
| `key-alias-fallback` | `scored` | 1.5 | no | python, javascript, typescript | Chains fallback `.get()` key synonyms via `or` / `??`. |
| `chained-dict-get` | `scored` | 1 | no | python | Nested `.get('a', {}).get('b')` traversal on loose dictionaries. |
| `unsafe-ts-assertion` | `scored` | 1 | no | typescript | Double type assertion (`as unknown as T` / `as any`) or unsafe non-null `!`. |
| `struct-gc-false-container` | `required` | 2 | no | python | `msgspec.Struct(..., gc=False)` declares mutable container fields. |
| `missing-slot-declaration` | `scored` | 0.75 | yes | python | Non-Exception runtime class does not declare `__slots__` or `slots=True`. |
| `rust-unsafe-without-safety` | `required` | 2.5 | no | rust | `unsafe` block lacks an adjacent `// SAFETY:` justification comment. |
| `rust-broad-allow` | `required` | 2.5 | no | rust | File-wide `#![allow(warnings)]` or `#[allow(clippy::all)]` lint suppression. |
| `mojo-untyped-def` | `scored` | 1 | no | mojo | Untyped `def` function without explicit parameter or return types. |

## Structure

| Code | Level | Weight | Opt-In | Languages | Summary |
| --- | --- | --- | --- | --- | --- |
| `inline-comment` | `scored` | 0.5 | yes | python | Non-directive inline `#` comment inside a Python source file. |
| `nested-import` | `scored` | 0.75 | yes | python | Function-scoped import outside allowlisted cycle or optional-SDK files. |
| `module-layout-order` | `scored` | 0.75 | yes | python | Public top-level class or function defined after a private `_` helper. |
| `class-member-order` | `scored` | 0.75 | yes | python | Public method defined after a private `_` method inside a class. |
| `missing-module-docstring` | `scored` | 0.5 | yes | python | Python source module is missing a top-level docstring. |
| `missing-dunder-all` | `scored` | 0.5 | yes | python | Python source module is missing an explicit `__all__` export list. |
| `missing-config-field-docstring` | `scored` | 0.5 | yes | python | Public field on `*Config` class lacks an immediate PEP 257 docstring. |
| `leaked-ceremony` | `required` | 2 | no | python, javascript, typescript, rust, mojo, markdown | Internal review or audit ceremony token leaked into source or docs. |
| `sql-correlated-scalar-subquery` | `required` | 2 | no | sql | Correlated scalar subquery inside a SQL `SELECT` projection list. |
| `sql-json-column-suffix` | `scored` | 0.75 | yes | sql | SQL `JSON`/`JSONB` column name carries a redundant `_json` suffix. |
| `jsx-array-index-key` | `scored` | 1 | no | javascript, typescript | JSX list item `key` uses the map iteration index. |
| `js-console-in-library` | `scored` | 0.5 | no | javascript, typescript | Calls `console.log` inside a non-CLI library module. |
| `rust-debug-macro` | `scored` | 0.75 | no | rust | Leftover `dbg!(...)` macro inside non-test Rust code. |
| `prose-retired-term` | `advisory` | 0 | no | markdown | Markdown prose contains a retired term or count-prefixed buzzword label. |
| `rst-in-markdown-docstrings` | `scored` | 0.5 | yes | python, markdown | Sphinx rST role (`:class:`, `:func:`, `:py:`) inside Markdown text. |

## Tests

| Code | Level | Weight | Opt-In | Languages | Summary |
| --- | --- | --- | --- | --- | --- |
| `standalone-remediation-test` | `required` | 2 | no | python, javascript, typescript, rust, mojo | Standalone audit, remediation, or task-numbered test file. |
| `mock-in-integration-test` | `required` | 2.5 | yes | python, javascript, typescript | Mocking framework (`unittest.mock` / `vi.mock`) used inside integration tests. |
| `loop-without-parametrize` | `scored` | 0.75 | no | python, javascript, typescript, mojo | Test iterates over a literal case list with a `for` loop. |
| `unconstrained-mock` | `scored` | 0.5 | no | python | `Mock`/`MagicMock`/`AsyncMock` created without `spec`/`spec_set`. |
| `stacked-mocks` | `scored` | 1 | no | python, javascript, typescript | Four or more mocks or patches stacked inside one test function. |
| `official-fake-bypass` | `scored` | 1 | yes | python, javascript, typescript | Patches or mocks a symbol that has a registered official fake or fixture. |
| `private-api-test-coupling` | `scored` | 1 | no | python | Test patches `_private` symbols, mutates `obj._attr`, or calls `Cls.__new__`. |
| `missing-assertion` | `scored` | 2 | no | python, javascript, typescript, rust, mojo | Test function executes with zero assertions or exception checks. |
| `real-sleep-in-test` | `scored` | 1 | no | python, javascript, typescript, rust, mojo | Calls real wall-clock `sleep` inside a test function. |
| `rust-ignore-without-reason` | `scored` | 0.75 | no | rust | Rust test uses bare `#[ignore]` without explaining why. |
| `conftest-sprawl-ratchet` | `required` | 2 | yes | python | Unauthorized `conftest.py` or count exceeds configured ratchet limit. |
