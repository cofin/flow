# Debloat

Leave the smallest coherent implementation of the requested behavior that a maintainer can confidently change. Judge the whole result against the problem. A shorter diff can still leave two ways to do the same thing.

## Workflow

### Decide what must survive

1. State the user-visible goal in one sentence without naming the proposed solution. Read the applicable repository guidance, existing changes, and the nearest well-maintained implementation of a comparable feature.
2. Trace real inputs to observable effects. Identify public contracts, persisted data, deployment and compatibility requirements, failure semantics, performance constraints, and invariants. Preserve unrelated work.
3. For review requests, stay read-only and use the [simplify review card](../../../templates/agent/simplify-card.md). For cleanup requests, make every supported simplification within scope. Run focused behavior checks first. If coverage is missing, characterize the behavior before changing it.

### Reconstruct the simplest design

Ask how you would solve the same problem today with the repository's existing tools if the proposed implementation did not exist. Compare that design to the actual call path. Start with the largest removable responsibility and work inward. The following are examples of questions to ask, not a finite checklist.

- **Does this work need to happen?** Look for repeated parsing, redundant queries, allocations, state copies, conversions, retries, duplicated validation, and speculative features. Remove the cause before optimizing its cost.
- **Who owns the decision?** Follow values through wrappers, flags, callbacks, configuration and caches. Put each rule where its inputs are known. Derive values from authoritative state. Collapse forwarding layers and unnecessary files. Retain boundaries that isolate real effects, protect invariants or materially simplify callers.
- **Can the representation rule out mistakes?** Replace correlated booleans, loosely shaped dictionaries and parallel registries with a clear native representation. Narrow untrusted values at entry. Trace inferred types through callers and returns. Fix the source of unjustified Any, casts, ignores, non-null assertions and broad exceptions. Keep required dynamic boundaries explicit and local.
- **What remains after replacement?** Follow the old path through registrations, imports, exports, adapters, queries, hooks, fixtures, build assets, packaging, configuration and documentation. Remove the entire superseded private path in the same change. Verify dynamic discovery, external consumers and migration support before declaring it dead. Respect immutable migration history.
- **Can someone understand it on first reading?** Prefer descriptive names, direct control flow, cohesive modules, idiomatic library calls and short local explanations of non-obvious constraints. Remove narration, generic scaffolding, redundant comments, stale rationale and mirrored instructions. Keep readable source. Minify distributable assets through the existing build when useful.
- **What would fail if this were wrong?** Keep distinct behavior and regression coverage. Replace brittle implementation checks only with demonstrated equivalent protection. Read [test and check debloat](debloat/test-and-check-debloat.md) before removing tests or replacing checks. Correct synthetic fixtures instead of adding production accommodations.

Use the same reasoning for unfamiliar languages, infrastructure, plans and documents. Inspect the actual artifact for problems outside these examples.

## Guardrails

After each coherent cut, reread the resulting path from the caller's perspective. A removed branch can make its parameter, type, helper, fixture and documentation unnecessary. Repeat until another cut would lose behavior, hide intent or exceed scope. Avoid trading simple duplication for a configurable framework. Do not stop at formatting or the first safe deletion.

## Validation

- Search the full repository for retired names and alternate entry points, including untracked work and generated inputs. Check remaining imports, dependencies, installation paths and runtime discovery.
- Verify docstrings, help, examples and public documentation against actual defaults, types, errors, side effects and lifecycle. Keep one authoritative explanation.
- Run focused tests, native type and lint checks, and applicable integration or build checks. Compare behavior and performance with the baseline. Inspect the complete final diff for newly introduced complexity. Use [health checks](debloat/health-rules.md) as supporting evidence.

## Output

Report what became simpler, evidence that behavior survives, and any unverified or intentionally retained complexity. Separate breaking proposals from safe work. An already minimal result is valid.

## Example

When consolidating two configuration readers, trace the callers and compare precedence, invalid values, defaults and startup behavior. Remove the superseded reader and its registration together. Check for remaining references before running the affected tests.

```bash
git grep -n -F 'LegacyConfigReader'
git diff --check
flow health scan --changed-only --show-findings
```
