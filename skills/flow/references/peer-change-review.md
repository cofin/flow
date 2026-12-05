# Peer Pull Request Review Guide

Review pull requests the way a senior teammate would.
Read the change in context, verify every concern against callers, write in plain prose, and confirm before posting live.

## 1. Understand the Change First

Read full context before commenting on any line:

- Read the title, description, linked issues, existing reviews, and all comment threads so resolved points are not repeated.
- Check CI status first so formatters and static checks handle routine style.
- Focus human review attention on logic, contracts, safety, concurrency, and design that linters cannot see.
- Load local review skills (`.agents/skills/review-*/SKILL.md` and `false-positive-suppressions.md`) when present.

## 2. What to Flag and Skip

Report every genuine defect without applying an artificial comment cap:

- **Flag:** bugs reachable from real callers, auth or data-loss gaps, unsafe migrations, resource leaks, broken CI wiring, silent test skips, and dead code.
- **Verify first:** trace callers with `git grep`, read package source, or run a minimal repro before claiming an edge-case failure or API mismatch.
- **Skip speculative defense:** do not ask for extra branches covering inputs no caller can produce.
- **Skip count churn:** do not ask authors to update hardcoded inventory totals in prose; link to the authoritative file or check command instead.

## 3. Write Comments Like a Teammate

- **One thread per issue:** anchor one comment on the primary site and describe the complete fix once.
- **Plain prose first:** use GitHub `suggestion` blocks only for short single-hunk edits (`<= 40` replacement lines). Use a brief paragraph for multi-hunk refactors or design alternatives.
- **Calm, conversational tone:** omit severity badges (`[HIGH]`, `P0:`), exclamation marks, imperative demands on taste calls, and raw linter dumps.
- **Safe simplifications:** suggest only verified `equivalent` cuts with no behavior change as optional questions.

## 4. Inspect, Stage, and Post

Always stage review payloads in local scratch storage outside the repository and wait for explicit user approval before posting live reviews.

1. **Inspect:** run `gh pr view <N>`, `gh pr checks <N>`, `gh pr diff <N>`, and `gh api --paginate repos/<owner>/<repo>/pulls/<N>/comments`.
2. **Stage and check:** write `review_payload.json` with valid `RIGHT`-side diff hunk anchors (`path`, `line`, `side: "RIGHT"`, optional single-hunk `start_line` and `start_side: "RIGHT"`). Confirm balanced code fences, `<= 40`-line suggestion blocks, and calm tone.
3. **Post after approval:** submit one batch review with `gh api repos/<owner>/<repo>/pulls/<N>/reviews --method POST --input <payload.json>`.
4. **Respect ownership:** never push commits to a teammate's PR branch, edit their PR body, close their PR, or merge any PR on the user's behalf.
5. **Reply individually:** when addressing feedback on your own PR, fix confirmed issues with tests and signed commits, push, and reply to each thread separately with the commit SHA.
