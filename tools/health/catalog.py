"""Single-source rule catalog, self-test fixtures, and Markdown reference renderer."""

from pathlib import Path

from tools.health.models import Dimension, Language, RuleLevel, RuleSpec

__all__ = (
    "RULES",
    "RULES_BY_CODE",
    "effective_level",
    "render_markdown_reference",
    "rule_by_code",
)

ALL_CODE_LANGS: tuple[Language, ...] = (
    Language.PYTHON,
    Language.JAVASCRIPT,
    Language.TYPESCRIPT,
    Language.RUST,
    Language.MOJO,
)
JS_TS_LANGS: tuple[Language, ...] = (Language.JAVASCRIPT, Language.TYPESCRIPT)
PY_ONLY: tuple[Language, ...] = (Language.PYTHON,)
RS_ONLY: tuple[Language, ...] = (Language.RUST,)
MOJO_ONLY: tuple[Language, ...] = (Language.MOJO,)
SQL_ONLY: tuple[Language, ...] = (Language.SQL,)
MD_ONLY: tuple[Language, ...] = (Language.MARKDOWN,)

RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        code="no-future-annotations",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=PY_ONLY,
        opt_in=True,
        summary="Postponed annotations import inside a runtime-introspected module.",
        risk="Breaks frameworks that inspect parameter and DTO annotations at runtime.",
        when_ok="Modules outside configured runtime-introspected globs.",
        fix_hint="Remove `from __future__ import annotations` and quote `TYPE_CHECKING` names.",
        sample_filename="src/app/routes.py",
        sample_bad="from __future__ import annotations\n\ndef ping() -> str:\n    return 'ok'\n",
        sample_good="def ping() -> str:\n    return 'ok'\n",
    ),
    RuleSpec(
        code="runtime-imports-testing",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.REQUIRED,
        weight=2.5,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        summary="Production module imports a test helper or testing package.",
        risk="Ships test-only helpers and mock harnesses inside production runtime imports.",
        when_ok="Test modules under `tests/` or test fixture packages.",
        fix_hint="Move shared fakes to the test suite or keep testing utilities strictly under `tests/`.",
        sample_filename="src/service.py",
        sample_bad="from myapp.testing import FakeClient\n",
        sample_good="from myapp.client import Client\n",
    ),
    RuleSpec(
        code="forbidden-import-edge",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.REQUIRED,
        weight=2.5,
        languages=ALL_CODE_LANGS,
        opt_in=True,
        summary="Module imports a dependency forbidden for its package boundary.",
        risk="Couples isolated layers, workers, or adapters to disallowed runtime packages.",
        when_ok="Modules outside the configured boundary glob.",
        fix_hint="Inject a protocol or move the import to the boundary integration module.",
        sample_filename="src/worker/job.py",
        sample_bad="import click\n",
        sample_good="from pathlib import Path\n",
    ),
    RuleSpec(
        code="eager-optional-import",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.REQUIRED,
        weight=2.5,
        languages=PY_ONLY,
        opt_in=True,
        summary="Optional extra dependency imported eagerly at module top level.",
        risk="Raises `ImportError` for users who install the base package without optional extras.",
        when_ok="Inside `if TYPE_CHECKING:` or guarded optional-dependency helpers.",
        fix_hint="Move the import behind `if TYPE_CHECKING:` or load it lazily on use.",
        sample_filename="src/adapter.py",
        sample_bad="import pyarrow\n",
        sample_good="from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    import pyarrow\n",
    ),
    RuleSpec(
        code="per-call-awaitable-branch",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=PY_ONLY,
        opt_in=True,
        summary="Uses `inspect.isawaitable` inside a runtime module.",
        risk="Adds per-call sync/async branching overhead instead of wrapping sync ports at startup.",
        when_ok="Startup adapter wrappers listed in `per_call_awaitable_exemptions`.",
        fix_hint="Wrap synchronous ports once during initialization instead of checking per call.",
        sample_filename="src/runtime.py",
        sample_bad=(
            "import inspect\n\n"
            "async def run(x: object) -> object:\n"
            "    return await x if inspect.isawaitable(x) else x\n"
        ),
        sample_good="async def run(value: str) -> str:\n    return value\n",
    ),
    RuleSpec(
        code="bypassed-serializer",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        opt_in=True,
        summary="Calls `json.dumps`/`json.loads` directly instead of the shared serializer module.",
        risk="Scatters encoder hooks and formatting behavior across unrelated modules.",
        when_ok="Inside the configured `serializer_module` itself.",
        fix_hint="Import the repository's shared JSON encode and decode helpers instead.",
        sample_filename="src/handler.py",
        sample_bad="import json\n\ndef dump(data: dict[str, int]) -> str:\n    return json.dumps(data)\n",
        sample_good=(
            "from myapp.serialization import encode_json\n\n"
            "def dump(data: dict[str, int]) -> str:\n"
            "    return encode_json(data)\n"
        ),
    ),
    RuleSpec(
        code="private-typing-import",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=PY_ONLY,
        opt_in=True,
        summary="Imports private `._typing` outside its sibling `typing.py` facade.",
        risk="Bypasses the public typing contract and creates fragile internal coupling.",
        when_ok="Inside a sibling `typing.py` module re-exporting its own `._typing`.",
        fix_hint="Import from the sibling public `typing` module instead of `_typing`.",
        sample_filename="src/service.py",
        sample_bad="from pkg._typing import Token\n",
        sample_good="from pkg.typing import Token\n",
    ),
    RuleSpec(
        code="js-missing-node-protocol",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=JS_TS_LANGS,
        summary="Bare Node builtin import missing the `node:` scheme prefix.",
        risk="Can collide with npm packages or fail in strict ESM runtimes.",
        when_ok="Browser polyfill packages intentionally replacing a builtin.",
        fix_hint="Prefix Node builtin imports with `node:` (for example `node:fs`).",
        sample_filename="src/io.mjs",
        sample_bad='import fs from "fs";\nexport const ok = Boolean(fs);\n',
        sample_good='import fs from "node:fs";\nexport const ok = Boolean(fs);\n',
    ),
    RuleSpec(
        code="mojo-python-interop-leak",
        dimension=Dimension.BOUNDARIES,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=MOJO_ONLY,
        summary="Imports `python` or uses `PythonObject` in a compute module.",
        risk="Pulls CPython overhead into native Mojo kernels instead of isolating bindings at the edge.",
        when_ok="Dedicated Python binding or interop adapter modules.",
        fix_hint="Keep `PythonObject` conversions inside a dedicated binding boundary module.",
        sample_filename="src/mo/kernel.mojo",
        sample_bad="from python import PythonObject\nfn add(a: PythonObject) -> PythonObject:\n    return a\n",
        sample_good="fn add(a: Int, b: Int) -> Int:\n    return a + b\n",
    ),
    RuleSpec(
        code="retired-symbol",
        dimension=Dimension.CRUFT,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=(
            Language.PYTHON,
            Language.JAVASCRIPT,
            Language.TYPESCRIPT,
            Language.RUST,
            Language.MOJO,
            Language.SQL,
            Language.MARKDOWN,
        ),
        opt_in=True,
        summary="References a retired symbol listed in repository configuration.",
        risk="Leaves stale aliases, dead flags, or outdated docs after a refactor.",
        when_ok="Never once the symbol is retired.",
        fix_hint="Delete the retired name or update callers to the replacement symbol.",
        sample_filename="src/config.py",
        sample_bad="VALUE = LegacyFlagName\n",
        sample_good="VALUE = CurrentFlagName\n",
    ),
    RuleSpec(
        code="silent-broad-except",
        dimension=Dimension.CRUFT,
        level=RuleLevel.REQUIRED,
        weight=3.0,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT, Language.MOJO),
        summary="Broad exception handler swallows failure without logging or re-raising.",
        risk="Hides bugs, corrupt state, and silent partial failures in production.",
        when_ok="Never for broad catches; catch the exact expected exception instead.",
        fix_hint="Catch narrow expected exceptions, re-raise, or log a full traceback at an isolation boundary.",
        sample_filename="src/work.py",
        sample_bad="def run() -> None:\n    try:\n        do_work()\n    except Exception:\n        pass\n",
        sample_good="def run() -> None:\n    try:\n        do_work()\n    except ValueError:\n        return\n",
    ),
    RuleSpec(
        code="weak-broad-except",
        dimension=Dimension.CRUFT,
        level=RuleLevel.SCORED,
        weight=1.5,
        languages=(Language.PYTHON, Language.MOJO),
        summary="Broad `except Exception` logs without a full traceback or uses `print`.",
        risk="Drops stack trace context needed to diagnose unexpected failures.",
        when_ok="Expected narrow exceptions caught by exact class.",
        fix_hint="Use `logger.exception` at a true boundary, or catch narrow exceptions.",
        sample_filename="src/work.py",
        sample_bad=(
            "def run(log: object) -> None:\n"
            "    try:\n"
            "        do_work()\n"
            "    except Exception as exc:\n"
            "        print(exc)\n"
        ),
        sample_good="def run() -> None:\n    try:\n        do_work()\n    except Exception:\n        raise\n",
    ),
    RuleSpec(
        code="logged-fallback-except",
        dimension=Dimension.CRUFT,
        level=RuleLevel.ADVISORY,
        weight=0.0,
        languages=PY_ONLY,
        summary="Broad `except Exception` logs traceback and returns a fallback value.",
        risk="May be a valid fault-isolation boundary or a silent fail-open fallback.",
        when_ok="Worker loops, plugin runners, or per-item isolation boundaries.",
        fix_hint="Keep `except Exception` with traceback at boundaries; otherwise narrow or re-raise.",
        verify_hint="Confirm whether callers expect failure visibility or per-item isolation.",
        sample_filename="src/worker.py",
        sample_bad=(
            "import logging\n\n"
            "def run() -> int:\n"
            "    try:\n"
            "        return compute()\n"
            "    except Exception:\n"
            "        logging.exception('failed')\n"
            "        return 0\n"
        ),
        sample_good="def run() -> int:\n    return compute()\n",
    ),
    RuleSpec(
        code="compatibility-shim",
        dimension=Dimension.CRUFT,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        summary="Top-level alias re-assigning an existing class or function name.",
        risk="Keeps obsolete names alive after renames instead of updating callers directly.",
        when_ok="Package-root `__init__.py` public exports.",
        fix_hint="Remove the alias and update call sites to use the canonical symbol.",
        sample_filename="src/models.py",
        sample_bad="class UserRecord:\n    pass\n\nLegacyUserRecord = UserRecord\n",
        sample_good="class UserRecord:\n    pass\n",
    ),
    RuleSpec(
        code="single-class-module-helper",
        dimension=Dimension.CRUFT,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=PY_ONLY,
        summary="Module-level private `_helper` called only by one class in the same file.",
        risk="Scatters class behavior outside the class body instead of keeping methods cohesive.",
        when_ok="Helpers shared across multiple classes or top-level functions.",
        fix_hint="Move the helper onto that class as a private method below public methods.",
        sample_filename="src/parser.py",
        sample_bad=(
            "class Parser:\n"
            "    def parse(self, raw: str) -> str:\n"
            "        return _clean(raw)\n\n"
            "def _clean(text: str) -> str:\n"
            "    return text.strip()\n"
        ),
        sample_good=(
            "class Parser:\n"
            "    def parse(self, raw: str) -> str:\n"
            "        return self._clean(raw)\n\n"
            "    @staticmethod\n"
            "    def _clean(text: str) -> str:\n"
            "        return text.strip()\n"
        ),
    ),
    RuleSpec(
        code="pass-through-wrapper",
        dimension=Dimension.CRUFT,
        level=RuleLevel.ADVISORY,
        weight=0.0,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        summary="Function forwards identical arguments to one callee without transformation.",
        risk="Adds shallow indirection that hides the real call site without simplifying it.",
        when_ok="Public API facades, protocol adapters, or callback bindings.",
        fix_hint="Inline the call site if callers gain no boundary value from the wrapper.",
        verify_hint="Check all callers with `git grep` before deleting or inlining.",
        sample_filename="src/wrap.py",
        sample_bad="def run_task(x: int, y: int) -> int:\n    return execute_task(x, y)\n",
        sample_good="def run_task(x: int, y: int) -> int:\n    return execute_task(x, y * 2)\n",
    ),
    RuleSpec(
        code="dead-private-symbol",
        dimension=Dimension.CRUFT,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=(Language.PYTHON, Language.MOJO),
        summary="Module-level private `_function` has zero references inside the file.",
        risk="Dead code adds maintenance and reading overhead.",
        when_ok="Dynamically loaded symbols or exported hooks referenced externally.",
        fix_hint="Confirm zero repo-wide callers and delete the unused helper.",
        verify_hint="Run `git grep -n -F <symbol>` across source and tests.",
        sample_filename="src/util.py",
        sample_bad="def public() -> int:\n    return 1\n\ndef _unused_helper() -> int:\n    return 2\n",
        sample_good="def public() -> int:\n    return _used_helper()\n\ndef _used_helper() -> int:\n    return 2\n",
    ),
    RuleSpec(
        code="rust-unwrap-in-prod",
        dimension=Dimension.CRUFT,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=RS_ONLY,
        summary="Calls `.unwrap()` or `.expect()` inside non-test Rust code.",
        risk="Panics the thread or server process on unexpected runtime input or I/O failure.",
        when_ok="Tests (`#[cfg(test)]`) or compile-time proven invariants with justification.",
        fix_hint="Propagate errors with `?` or return a typed error variant.",
        sample_filename="src/lib.rs",
        sample_bad="pub fn parse_port(s: &str) -> u16 {\n    s.parse::<u16>().unwrap()\n}\n",
        sample_good="pub fn parse_port(s: &str) -> Result<u16, std::num::ParseIntError> {\n    s.parse::<u16>()\n}\n",
    ),
    RuleSpec(
        code="rust-todo-macro",
        dimension=Dimension.CRUFT,
        level=RuleLevel.REQUIRED,
        weight=2.5,
        languages=RS_ONLY,
        summary="Unfinished `todo!()` or `unimplemented!()` macro in production Rust code.",
        risk="Panics immediately when reached at runtime.",
        when_ok="Never in shipped production code.",
        fix_hint="Implement the branch or return an explicit unsupported error.",
        sample_filename="src/lib.rs",
        sample_bad="pub fn run() -> i32 {\n    todo!()\n}\n",
        sample_good="pub fn run() -> i32 {\n    42\n}\n",
    ),
    RuleSpec(
        code="rust-allow-dead-code",
        dimension=Dimension.CRUFT,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=RS_ONLY,
        summary="Suppresses unused code warnings via `#[allow(dead_code)]`.",
        risk="Hides abandoned helpers, fields, and enum variants.",
        when_ok="FFI bindings or feature-gated code without an active feature flag.",
        fix_hint="Delete unused code or narrow the `#[cfg(...)]` guard.",
        sample_filename="src/lib.rs",
        sample_bad="#[allow(dead_code)]\nfn helper() -> i32 { 1 }\n",
        sample_good="pub fn helper() -> i32 { 1 }\n",
    ),
    RuleSpec(
        code="sql-comment-only-cte",
        dimension=Dimension.CRUFT,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=SQL_ONLY,
        summary="Named CTE body contains only comments or whitespace.",
        risk="Invalid or dead SQL fragment left behind during query edits.",
        when_ok="Never.",
        fix_hint="Remove the empty CTE or restore its query body.",
        sample_filename="queries/report.sql",
        sample_bad="WITH empty_cte AS (\n  -- placeholder\n)\nSELECT 1;\n",
        sample_good=(
            "WITH active_users AS (\n  SELECT id FROM users WHERE active = TRUE\n)\nSELECT id FROM active_users;\n"
        ),
    ),
    RuleSpec(
        code="file-type-ignore",
        dimension=Dimension.TYPING,
        level=RuleLevel.REQUIRED,
        weight=3.0,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        summary="Module-wide type-checker disable directive (`ignore-errors`, `@ts-nocheck`).",
        risk="Turns off static type verification for the entire file.",
        when_ok="Generated legacy bindings awaiting migration.",
        fix_hint="Remove the file-wide directive and fix the underlying type annotations.",
        sample_filename="src/mod.py",
        sample_bad="# mypy: ignore-errors\n\ndef add(a, b):\n    return a + b\n",
        sample_good="def add(a: int, b: int) -> int:\n    return a + b\n",
    ),
    RuleSpec(
        code="literal-reflection",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=1.5,
        languages=PY_ONLY,
        summary="Calls `getattr`/`hasattr`/`setattr`/`delattr` with a literal attribute name.",
        risk="Bypasses static type checking and hides missing schema knowledge behind defaults.",
        when_ok="Dynamic attribute names (`getattr(obj, var)`) or `__name__`/`__qualname__`.",
        fix_hint="Inspect the static type with `flow inspect api` and access `obj.field` directly.",
        sample_filename="src/read.py",
        sample_bad="def get_name(user: object) -> str:\n    return str(getattr(user, 'name', ''))\n",
        sample_good="def get_name(user: object, attr: str) -> str:\n    return str(getattr(user, attr, ''))\n",
    ),
    RuleSpec(
        code="impossible-isinstance",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=2.5,
        languages=PY_ONLY,
        summary="Zuban proves `isinstance(x, T)` branch does not overlap the static type.",
        risk="Dead branch left behind by a wrong type assumption or refactor.",
        when_ok="External untyped stub that misdeclares a broader runtime type.",
        fix_hint="Verify the live type with `flow inspect type` and remove the dead branch.",
    ),
    RuleSpec(
        code="redundant-isinstance",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=2.0,
        languages=PY_ONLY,
        summary="Zuban proves `isinstance(x, T)` is always true for the static type.",
        risk="Defensive noise duplicating guarantees already checked statically.",
        when_ok="Public runtime boundaries accepting unvalidated caller objects.",
        fix_hint="Remove the redundant `isinstance` check.",
    ),
    RuleSpec(
        code="isinstance-for-none",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=PY_ONLY,
        summary="Uses `isinstance(x, T)` purely to exclude `None` from `T | None`.",
        risk="Obscures simple optional narrowing and rejects valid fakes or subtypes.",
        when_ok="Multi-branch unions where `None` is only one alternative.",
        fix_hint="Replace `isinstance(x, T)` with `x is not None`.",
    ),
    RuleSpec(
        code="local-any-narrowing",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=1.5,
        languages=PY_ONLY,
        summary="Narrows a value previously erased to `: Any` inside the same module.",
        risk="Discards static type information and re-probes it defensively at runtime.",
        when_ok="Untrusted wire inputs parsed once at the boundary.",
        fix_hint="Replace `: Any` with a concrete type, union, or `Protocol`.",
    ),
    RuleSpec(
        code="internal-any",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=0.5,
        languages=(Language.PYTHON, Language.TYPESCRIPT),
        summary="Uses unguarded `: Any` (or `: any`) on internal function signatures.",
        risk="Silently disables static checking for downstream callers.",
        when_ok="Contravariant dunders, `@override`, boundary parsers, or `object` opaque values.",
        fix_hint="Replace `Any` with a concrete type, `Protocol`, `TypedDict`, or `object` (`unknown` in TS).",
        sample_filename="src/calc.py",
        sample_bad="from typing import Any\n\ndef compute(x: Any) -> Any:\n    return x.value + 1\n",
        sample_good="def compute(x: int) -> int:\n    return x + 1\n",
    ),
    RuleSpec(
        code="dict-shadow-struct",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=1.5,
        languages=PY_ONLY,
        summary="Four or more distinct literal `.get('key')` lookups on one untyped dict.",
        risk="Hides an implicit record schema in string keys where typos return `None` silently.",
        when_ok="`os.environ`, `TypedDict`, homogeneous maps, or one-shot `from_dict` parsers.",
        fix_hint="Model the record as a `msgspec.Struct`, `@dataclass`, or `TypedDict`.",
        sample_filename="src/order.py",
        sample_bad=(
            "def fmt(row: dict) -> str:\n"
            "    return f\"{row.get('id')}:{row.get('name')}:"
            "{row.get('email')}:{row.get('role')}\"\n"
        ),
        sample_good="def fmt(row: dict[str, int]) -> int:\n    return row.get('count', 0)\n",
    ),
    RuleSpec(
        code="key-alias-fallback",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=1.5,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        summary="Chains fallback `.get()` key synonyms via `or` / `??`.",
        risk="Scatters speculative field aliases through business logic instead of normalizing at ingress.",
        when_ok="Versioned payload parser isolated at a boundary.",
        fix_hint="Normalize the upstream payload once into a single canonical field name.",
        sample_filename="src/parse.py",
        sample_bad="def uid(d: dict[str, str]) -> str | None:\n    return d.get('user_id') or d.get('userId')\n",
        sample_good="def uid(d: dict[str, str]) -> str | None:\n    return d.get('user_id')\n",
    ),
    RuleSpec(
        code="chained-dict-get",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=PY_ONLY,
        summary="Nested `.get('a', {}).get('b')` traversal on loose dictionaries.",
        risk="Silently masks missing or malformed intermediate payload sections.",
        when_ok="Throwaway exploratory scripts.",
        fix_hint="Parse nested wire data once into typed models at the boundary.",
        sample_filename="src/parse.py",
        sample_bad="def city(payload: dict) -> str | None:\n    return payload.get('user', {}).get('city')\n",
        sample_good="def city(payload: dict[str, str]) -> str | None:\n    return payload.get('city')\n",
    ),
    RuleSpec(
        code="unsafe-ts-assertion",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=(Language.TYPESCRIPT,),
        summary="Double type assertion (`as unknown as T` / `as any`) or unsafe non-null `!`.",
        risk="Bypasses TypeScript narrowing and causes runtime null or shape failures.",
        when_ok="Interop tests or verified narrow type guards.",
        fix_hint="Validate unknown input with a type guard or handle null via `??` / `?.`.",
        sample_filename="src/client.ts",
        sample_bad=(
            "export function castUser(raw: unknown): string {\n  return (raw as unknown as { name: string }).name;\n}\n"
        ),
        sample_good=(
            'export function castUser(raw: unknown): string {\n  return typeof raw === "string" ? raw : "";\n}\n'
        ),
    ),
    RuleSpec(
        code="struct-gc-false-container",
        dimension=Dimension.TYPING,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=PY_ONLY,
        summary="`msgspec.Struct(..., gc=False)` declares mutable container fields.",
        risk="Can leak reference cycles when structs hold `list`, `dict`, `set`, or arbitrary objects.",
        when_ok="Acyclic scalar or tuple hot-path wire frames only.",
        fix_hint="Remove `gc=False` on structs containing mutable or object containers.",
        sample_filename="src/frame.py",
        sample_bad="import msgspec\n\nclass BadFrame(msgspec.Struct, gc=False):\n    items: list[str]\n",
        sample_good="import msgspec\n\nclass GoodFrame(msgspec.Struct, gc=False):\n    code: int\n    name: str\n",
    ),
    RuleSpec(
        code="missing-slot-declaration",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=PY_ONLY,
        opt_in=True,
        summary="Non-Exception runtime class does not declare `__slots__` or `slots=True`.",
        risk="Allocates a per-instance `__dict__` and allows accidental attribute typos.",
        when_ok=(
            "Exception subclasses (`BaseException` carries `__dict__`), "
            "`Enum`, `Protocol`, `TypedDict`, `msgspec.Struct`."
        ),
        fix_hint="Add `__slots__` or `@dataclass(slots=True)`.",
        sample_filename="src/item.py",
        sample_bad="class Item:\n    def __init__(self, name: str) -> None:\n        self.name = name\n",
        sample_good=(
            "class Item:\n"
            "    __slots__ = ('name',)\n"
            "    def __init__(self, name: str) -> None:\n"
            "        self.name = name\n"
        ),
    ),
    RuleSpec(
        code="rust-unsafe-without-safety",
        dimension=Dimension.TYPING,
        level=RuleLevel.REQUIRED,
        weight=2.5,
        languages=RS_ONLY,
        summary="`unsafe` block lacks an adjacent `// SAFETY:` justification comment.",
        risk="Leaves soundness invariants undocumented for future maintainers and reviewers.",
        when_ok="Never; every `unsafe` block must explain why its preconditions hold.",
        fix_hint="Add a `// SAFETY: ...` comment immediately above the `unsafe` block.",
        sample_filename="src/ffi.rs",
        sample_bad="pub fn read_ptr(p: *const i32) -> i32 {\n    unsafe { *p }\n}\n",
        sample_good=(
            "pub fn read_ptr(p: *const i32) -> i32 {\n"
            "    // SAFETY: caller guarantees pointer is valid and aligned.\n"
            "    unsafe { *p }\n}\n"
        ),
    ),
    RuleSpec(
        code="rust-broad-allow",
        dimension=Dimension.TYPING,
        level=RuleLevel.REQUIRED,
        weight=2.5,
        languages=RS_ONLY,
        summary="File-wide `#![allow(warnings)]` or `#[allow(clippy::all)]` lint suppression.",
        risk="Silences compiler and clippy diagnostics across the whole crate or module.",
        when_ok="Generated FFI code.",
        fix_hint="Remove the blanket allow and fix or narrowly annotate specific lints.",
        sample_filename="src/lib.rs",
        sample_bad="#![allow(warnings)]\npub fn ok() -> i32 { 1 }\n",
        sample_good="pub fn ok() -> i32 { 1 }\n",
    ),
    RuleSpec(
        code="mojo-untyped-def",
        dimension=Dimension.TYPING,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=MOJO_ONLY,
        summary="Untyped `def` function without explicit parameter or return types.",
        risk="Falls back to dynamic typing and misses compile-time optimization checks.",
        when_ok="High-level scripting entrypoints or Python-facing glue.",
        fix_hint="Prefer `fn` with explicit parameter and return types.",
        sample_filename="src/mo/math.mojo",
        sample_bad="def scale(x, factor):\n    return x * factor\n",
        sample_good="fn scale(x: Float64, factor: Float64) -> Float64:\n    return x * factor\n",
    ),
    RuleSpec(
        code="inline-comment",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.5,
        languages=PY_ONLY,
        opt_in=True,
        summary="Non-directive inline `#` comment inside a Python source file.",
        risk="Inline narration drifts from code; rationale belongs in docstrings.",
        when_ok="Tool directives (`# noqa`, `# type:`, `# zuban:`, `# pragma:`, `# flow: ignore`).",
        fix_hint="Move non-obvious rationale into the module, class, or function docstring.",
        sample_filename="src/mod.py",
        sample_bad="def ok() -> int:\n    # return one\n    return 1\n",
        sample_good='def ok() -> int:\n    """Return one."""\n    return 1\n',
    ),
    RuleSpec(
        code="nested-import",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=PY_ONLY,
        opt_in=True,
        summary="Function-scoped import outside allowlisted cycle or optional-SDK files.",
        risk="Hides module dependencies and adds repeated import-lock overhead per call.",
        when_ok="Allowlisted lazy optional-SDK loaders or documented circular-import breaks.",
        fix_hint="Hoist the import to module top level or `if TYPE_CHECKING:`.",
        sample_filename="src/mod.py",
        sample_bad="def load() -> str:\n    import os\n    return os.getcwd()\n",
        sample_good="import os\n\ndef load() -> str:\n    return os.getcwd()\n",
    ),
    RuleSpec(
        code="module-layout-order",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=PY_ONLY,
        opt_in=True,
        summary="Public top-level class or function defined after a private `_` helper.",
        risk="Forces readers to wade past internal helpers to find the module's public API.",
        when_ok="Private helper referenced eagerly in a default expression at import time.",
        fix_hint="Place public classes and functions above private `_` helpers.",
        sample_filename="src/mod.py",
        sample_bad="def _helper() -> int:\n    return 1\n\ndef public_api() -> int:\n    return _helper()\n",
        sample_good="def public_api() -> int:\n    return _helper()\n\ndef _helper() -> int:\n    return 1\n",
    ),
    RuleSpec(
        code="class-member-order",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=PY_ONLY,
        opt_in=True,
        summary="Public method defined after a private `_` method inside a class.",
        risk="Obscures the class public interface during review.",
        when_ok="Never; keep class attributes, `__init__`, properties, public methods, then `_` helpers.",
        fix_hint="Move private `_` methods below public methods.",
        sample_filename="src/mod.py",
        sample_bad=(
            "class Svc:\n"
            "    def _helper(self) -> int:\n        return 1\n"
            "    def run(self) -> int:\n        return self._helper()\n"
        ),
        sample_good=(
            "class Svc:\n"
            "    def run(self) -> int:\n        return self._helper()\n"
            "    def _helper(self) -> int:\n        return 1\n"
        ),
    ),
    RuleSpec(
        code="missing-module-docstring",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.5,
        languages=PY_ONLY,
        opt_in=True,
        summary="Python source module is missing a top-level docstring.",
        risk="Omits concise module purpose for readers and API doc generators.",
        when_ok="Empty marker files.",
        fix_hint="Add a one-line module docstring at line 1.",
        sample_filename="src/mod.py",
        sample_bad="VALUE = 1\n",
        sample_good='"""Module summary."""\n\nVALUE = 1\n',
    ),
    RuleSpec(
        code="missing-dunder-all",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.5,
        languages=PY_ONLY,
        opt_in=True,
        summary="Python source module is missing an explicit `__all__` export list.",
        risk="Makes public vs internal module exports ambiguous for tools and users.",
        when_ok="Test modules and standalone CLI scripts.",
        fix_hint="Declare `__all__ = (...)` listing only public symbols.",
        sample_filename="src/mod.py",
        sample_bad='"""Summary."""\n\nVALUE = 1\n',
        sample_good='"""Summary."""\n\n__all__ = ("VALUE",)\n\nVALUE = 1\n',
    ),
    RuleSpec(
        code="missing-config-field-docstring",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.5,
        languages=PY_ONLY,
        opt_in=True,
        summary="Public field on `*Config` class lacks an immediate PEP 257 docstring.",
        risk="Leaves public configuration knobs undocumented in API references.",
        when_ok="Private fields starting with `_`.",
        fix_hint='Add a trailing `"""..."""` string literal directly beneath the field.',
        sample_filename="src/cfg.py",
        sample_bad="from dataclasses import dataclass\n\n@dataclass\nclass AppConfig:\n    timeout: int = 10\n",
        sample_good=(
            "from dataclasses import dataclass\n\n"
            "@dataclass\nclass AppConfig:\n"
            "    timeout: int = 10\n"
            '    """Request timeout in seconds."""\n'
        ),
    ),
    RuleSpec(
        code="leaked-ceremony",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=(
            Language.PYTHON,
            Language.JAVASCRIPT,
            Language.TYPESCRIPT,
            Language.RUST,
            Language.MOJO,
            Language.MARKDOWN,
        ),
        summary="Internal review or audit ceremony token leaked into source or docs.",
        risk="Couples permanent code to ephemeral task or audit tracking markers.",
        when_ok="Never in shipped source, tests, or public documentation.",
        fix_hint="Remove the audit marker or task ID and describe the behavior directly.",
        sample_filename="src/mod.py",
        sample_bad='"""Fix for ' + "[ai-review-" + 'remediation:foo]."""\n',
        sample_good='"""Validate user pagination limits."""\n',
    ),
    RuleSpec(
        code="sql-correlated-scalar-subquery",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=SQL_ONLY,
        summary="Correlated scalar subquery inside a SQL `SELECT` projection list.",
        risk="Triggers repeated per-row nested execution and degrades query plans.",
        when_ok="Explicitly justified one-row scalar lookups annotated with an ignore pragma.",
        fix_hint="Rewrite using a `LEFT JOIN` with `GROUP BY` or a derived join subquery.",
        sample_filename="queries/users.sql",
        sample_bad="SELECT u.id, (SELECT count(*) FROM orders o WHERE o.user_id = u.id) AS cnt FROM users u;\n",
        sample_good=(
            "SELECT u.id, count(o.id) AS cnt FROM users u LEFT JOIN orders o ON o.user_id = u.id GROUP BY u.id;\n"
        ),
    ),
    RuleSpec(
        code="sql-json-column-suffix",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=SQL_ONLY,
        opt_in=True,
        summary="SQL `JSON`/`JSONB` column name carries a redundant `_json` suffix.",
        risk="Encodes storage format into the column name instead of domain semantics.",
        when_ok="Legacy tables locked by an immutable external contract.",
        fix_hint="Use a semantic column name such as `payload`, `config`, or `metadata`.",
        sample_filename="schema/jobs.sql",
        sample_bad="CREATE TABLE jobs (id INT, payload_json JSONB NOT NULL);\n",
        sample_good="CREATE TABLE jobs (id INT, payload JSONB NOT NULL);\n",
    ),
    RuleSpec(
        code="jsx-array-index-key",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=JS_TS_LANGS,
        summary="JSX list item `key` uses the map iteration index.",
        risk="Causes subtle UI state corruption when list items reorder or filter.",
        when_ok="Strictly static lists that never reorder, insert, or remove.",
        fix_hint="Use a stable unique record ID or distinct item value as the `key`.",
        sample_filename="src/List.tsx",
        sample_bad="export const List = (items: string[]) => items.map((item, idx) => <li key={idx}>{item}</li>);\n",
        sample_good=(
            "export const List = (items: { id: string; label: string }[]) => "
            "items.map((item) => <li key={item.id}>{item.label}</li>);\n"
        ),
    ),
    RuleSpec(
        code="js-console-in-library",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.5,
        languages=JS_TS_LANGS,
        summary="Calls `console.log` inside a non-CLI library module.",
        risk="Pollutes host application stdout and bypasses structured logging.",
        when_ok="CLI entrypoints under `bin/` or debug scripts.",
        fix_hint="Remove debug `console.log` calls or route output through a logger.",
        sample_filename="src/helper.js",
        sample_bad='export function run() { console.log("debug"); }\n',
        sample_good="export function run() { return true; }\n",
    ),
    RuleSpec(
        code="rust-debug-macro",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=RS_ONLY,
        summary="Leftover `dbg!(...)` macro inside non-test Rust code.",
        risk="Writes noisy stderr debug traces in production builds.",
        when_ok="Temporary local debugging prior to commit.",
        fix_hint="Remove `dbg!()` or replace with structured `tracing` instrumentation.",
        sample_filename="src/lib.rs",
        sample_bad="pub fn calc(x: i32) -> i32 {\n    dbg!(x)\n}\n",
        sample_good="pub fn calc(x: i32) -> i32 {\n    x\n}\n",
    ),
    RuleSpec(
        code="prose-retired-term",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.ADVISORY,
        weight=0.0,
        languages=MD_ONLY,
        summary="Markdown prose contains a retired term or count-prefixed buzzword label.",
        risk="Adds jargon or brittle count prefixes that go stale when sections change.",
        when_ok="Quoted frontmatter or code keys inside backticks.",
        fix_hint="Use plain shared wording and semantic headings without numeric counts.",
        sample_filename="docs/guide.md",
        sample_bad="# 5-Tier Matrix\n\nThis seamless solution uses a cold-read review.\n",
        sample_good="# Review Guide\n\nThis guide describes an independent review.\n",
    ),
    RuleSpec(
        code="rst-in-markdown-docstrings",
        dimension=Dimension.STRUCTURE,
        level=RuleLevel.SCORED,
        weight=0.5,
        languages=(Language.PYTHON, Language.MARKDOWN),
        opt_in=True,
        summary="Sphinx rST role (`:class:`, `:func:`, `:py:`) inside Markdown text.",
        risk="Renders as literal raw syntax under Markdown doc builders.",
        when_ok="Repositories using Sphinx with reStructuredText.",
        fix_hint="Replace rST roles with standard Markdown links or backticks.",
        sample_filename="docs/api.md",
        sample_bad="See :class:`MyService` for details.\n",
        sample_good="See `MyService` for details.\n",
    ),
    RuleSpec(
        code="standalone-remediation-test",
        dimension=Dimension.TESTS,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=ALL_CODE_LANGS,
        summary="Standalone audit, remediation, or task-numbered test file.",
        risk="Fragments test coverage away from canonical module test files.",
        when_ok="Never; place assertions inside the canonical test file for the module.",
        fix_hint="Move tests into the canonical `tests/test_<module>.*` file and delete this file.",
        sample_filename="tests/test_audit_remediation.py",
        sample_bad="def test_fix() -> None:\n    assert 1 == 1\n",
        sample_good="",
    ),
    RuleSpec(
        code="mock-in-integration-test",
        dimension=Dimension.TESTS,
        level=RuleLevel.REQUIRED,
        weight=2.5,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        opt_in=True,
        summary="Mocking framework (`unittest.mock` / `vi.mock`) used inside integration tests.",
        risk="Turns integration suites into brittle unit mocks that hide real wiring bugs.",
        when_ok="Unit test directories only.",
        fix_hint="Exercise real services, ephemeral DB containers, or registered official fakes.",
        sample_filename="tests/integration/test_api.py",
        sample_bad=(
            "from unittest.mock import MagicMock\n\ndef test_flow() -> None:\n    assert MagicMock() is not None\n"
        ),
        sample_good="def test_flow() -> None:\n    assert 2 + 2 == 4\n",
    ),
    RuleSpec(
        code="loop-without-parametrize",
        dimension=Dimension.TESTS,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT, Language.MOJO),
        summary="Test iterates over a literal case list with a `for` loop.",
        risk="Stops on the first failing case and hides which input failed.",
        when_ok="Property loops over dynamically generated collections.",
        fix_hint="Use `@pytest.mark.parametrize` (or `it.each` in JS/TS).",
        sample_filename="tests/test_math.py",
        sample_bad=(
            "def test_double() -> None:\n    for x, exp in [(1, 2), (2, 4), (3, 6)]:\n        assert x * 2 == exp\n"
        ),
        sample_good=(
            "import pytest\n\n"
            "@pytest.mark.parametrize(('x', 'exp'), [(1, 2), (2, 4)])\n"
            "def test_double(x: int, exp: int) -> None:\n"
            "    assert x * 2 == exp\n"
        ),
    ),
    RuleSpec(
        code="unconstrained-mock",
        dimension=Dimension.TESTS,
        level=RuleLevel.SCORED,
        weight=0.5,
        languages=PY_ONLY,
        summary="`Mock`/`MagicMock`/`AsyncMock` created without `spec`/`spec_set`.",
        risk="Silently accepts typoed attributes and invalid call signatures.",
        when_ok="Prefer real objects, official fakes, or `create_autospec` / `spec_set=`.",
        fix_hint="Pass `spec_set=RealType` or replace with an official fake.",
        sample_filename="tests/test_svc.py",
        sample_bad=(
            "from unittest.mock import MagicMock\n\n"
            "def test_svc() -> None:\n"
            "    client = MagicMock()\n"
            "    assert client.ok()\n"
        ),
        sample_good=(
            "from unittest.mock import create_autospec\n\n"
            "def test_svc() -> None:\n"
            "    client = create_autospec(dict, instance=True)\n"
            "    assert client is not None\n"
        ),
    ),
    RuleSpec(
        code="stacked-mocks",
        dimension=Dimension.TESTS,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        summary="Four or more mocks or patches stacked inside one test function.",
        risk="Pins internal implementation choreography instead of observable behavior.",
        when_ok="Heavy orchestration boundary before an in-memory fake exists.",
        fix_hint="Replace stacked mocks with real value objects or a shared fake.",
        sample_filename="tests/test_svc.py",
        sample_bad=(
            "from unittest.mock import Mock\n\n"
            "def test_many() -> None:\n"
            "    a, b, c, d = Mock(spec=int), Mock(spec=int), Mock(spec=int), Mock(spec=int)\n"
            "    assert (a, b, c, d)\n"
        ),
        sample_good="def test_many() -> None:\n    assert sum((1, 2, 3, 4)) == 10\n",
    ),
    RuleSpec(
        code="official-fake-bypass",
        dimension=Dimension.TESTS,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=(Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT),
        opt_in=True,
        summary="Patches or mocks a symbol that has a registered official fake or fixture.",
        risk="Reinvents test doubles and drifts from real runtime behavior.",
        when_ok="Official fake lacks the required failure mode.",
        fix_hint="Instantiate the official fake listed by `flow inspect fakes`.",
    ),
    RuleSpec(
        code="private-api-test-coupling",
        dimension=Dimension.TESTS,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=PY_ONLY,
        summary="Test patches `_private` symbols, mutates `obj._attr`, or calls `Cls.__new__`.",
        risk="Breaks during behavior-preserving refactors and skips class invariants.",
        when_ok="Low-level serialization or pickle protocol tests.",
        fix_hint="Exercise the public constructor or public method contract instead.",
        sample_filename="tests/test_svc.py",
        sample_bad="def test_internal(obj: object) -> None:\n    obj._state = 'bad'\n    assert obj\n",
        sample_good="def test_public() -> None:\n    assert 'ok'.upper() == 'OK'\n",
    ),
    RuleSpec(
        code="missing-assertion",
        dimension=Dimension.TESTS,
        level=RuleLevel.SCORED,
        weight=2.0,
        languages=ALL_CODE_LANGS,
        summary="Test function executes with zero assertions or exception checks.",
        risk="Passes silently even when output or state is completely wrong.",
        when_ok="Intentional no-crash smoke tests annotated with an ignore pragma.",
        fix_hint="Assert an explicit observable output, state change, or raised exception.",
        sample_filename="tests/test_noop.py",
        sample_bad="def test_runs() -> None:\n    value = 1 + 1\n    str(value)\n",
        sample_good="def test_runs() -> None:\n    assert 1 + 1 == 2\n",
    ),
    RuleSpec(
        code="real-sleep-in-test",
        dimension=Dimension.TESTS,
        level=RuleLevel.SCORED,
        weight=1.0,
        languages=ALL_CODE_LANGS,
        summary="Calls real wall-clock `sleep` inside a test function.",
        risk="Slows suites and introduces timing flakiness on CI runners.",
        when_ok="Zero-delay cooperative yield (`asyncio.sleep(0)`).",
        fix_hint="Inject a fake clock, event, or barrier instead of sleeping.",
        sample_filename="tests/test_wait.py",
        sample_bad="import time\n\ndef test_delay() -> None:\n    time.sleep(0.5)\n    assert True\n",
        sample_good="def test_delay() -> None:\n    assert 1 == 1\n",
    ),
    RuleSpec(
        code="rust-ignore-without-reason",
        dimension=Dimension.TESTS,
        level=RuleLevel.SCORED,
        weight=0.75,
        languages=RS_ONLY,
        summary="Rust test uses bare `#[ignore]` without explaining why.",
        risk="Silently disables tests permanently without a tracking condition.",
        when_ok='`#[ignore = "requires live database"]` with a clear reason.',
        fix_hint='Add a reason string: `#[ignore = "why skipped"]`.',
        sample_filename="tests/it.rs",
        sample_bad="#[test]\n#[ignore]\nfn skipped_case() { assert_eq!(1, 1); }\n",
        sample_good='#[test]\n#[ignore = "requires network"]\nfn skipped_case() { assert_eq!(1, 1); }\n',
    ),
    RuleSpec(
        code="conftest-sprawl-ratchet",
        dimension=Dimension.TESTS,
        level=RuleLevel.REQUIRED,
        weight=2.0,
        languages=PY_ONLY,
        opt_in=True,
        summary="Unauthorized `conftest.py` or count exceeds configured ratchet limit.",
        risk="Scatters implicit fixtures across nested trees and slows pytest collection.",
        when_ok="Narrow fixtures kept inside the test file or authorized `conftest.py`.",
        fix_hint="Move single-file fixtures into the test module or consolidate into an allowed `conftest.py`.",
    ),
)

RULES_BY_CODE: dict[str, RuleSpec] = {spec.code: spec for spec in RULES}


def rule_by_code(code: str) -> RuleSpec | None:
    """Return the ``RuleSpec`` registered for ``code``, or ``None``."""
    return RULES_BY_CODE.get(code)


def effective_level(
    spec: RuleSpec,
    *,
    overrides: dict[str, str],
    disabled: frozenset[str],
    enabled: frozenset[str],
) -> RuleLevel | None:
    """Return active ``RuleLevel`` for ``spec``, or ``None`` when disabled."""
    if spec.code in disabled:
        return None
    raw = overrides.get(spec.code)
    if raw in (RuleLevel.REQUIRED.value, RuleLevel.SCORED.value, RuleLevel.ADVISORY.value):
        return RuleLevel(raw)
    if spec.opt_in and spec.code not in enabled:
        return None
    return spec.level


def render_markdown_reference() -> str:
    """Render the auto-generated Markdown rule reference card from ``RULES``."""
    lines = [
        "<!-- AUTO-GENERATED from tools/health/catalog.py. Do not hand-edit. -->",
        "<!-- Regenerate: uv run python -m tools.health.cli render-rules -->",
        "",
        "# Code Health Rules Reference",
        "",
        "Authoritative catalog of every rule emitted by `flow health scan`.",
        (
            "Levels: `required` fails checks immediately, `scored` feeds 0-100 dimension scores, "
            "and `advisory` adds zero penalty."
        ),
        "",
    ]
    headings: tuple[tuple[Dimension, str], ...] = (
        (Dimension.BOUNDARIES, "## Boundaries"),
        (Dimension.CRUFT, "## Cruft"),
        (Dimension.TYPING, "## Typing"),
        (Dimension.STRUCTURE, "## Structure"),
        (Dimension.TESTS, "## Tests"),
    )
    for dim, heading in headings:
        lines.append(heading)
        lines.append("")
        lines.append("| Code | Level | Weight | Opt-In | Languages | Summary |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for spec in RULES:
            if spec.dimension != dim:
                continue
            langs = ", ".join(lang.value for lang in spec.languages)
            opt_txt = "yes" if spec.opt_in else "no"
            lines.append(
                f"| `{spec.code}` | `{spec.level.value}` | {spec.weight:g} | {opt_txt} | {langs} | {spec.summary} |"
            )
        lines.append("")
    return "\n".join(lines)


def write_markdown_reference(target: Path) -> Path:
    """Write ``render_markdown_reference()`` to ``target`` with LF line endings."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_markdown_reference(), encoding="utf-8", newline="\n")
    return target
