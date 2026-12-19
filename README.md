<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-inline-dark.svg">
    <img alt="Flow" src="assets/banner-inline-light.svg" width="360">
  </picture>
  <p><strong>Measure twice, code once.</strong></p>
</div>

Flow helps you plan a change with your coding agent, review the spec, and run independent tasks in parallel. Specs and progress live in Markdown alongside your code, so you can pick up where you left off in another session or editor.

## Install

Choose your agent.

| Agent | Installation |
| --- | --- |
| Antigravity | `agy plugin install https://github.com/cofin/flow` |
| Claude Code | `claude plugin marketplace add cofin/flow` then `claude plugin install flow@flow-marketplace` |
| Codex | `codex plugin marketplace add cofin/flow` then enable Flow in `/plugins` |
| Cursor | Install [cofin/flow](https://github.com/cofin/flow) as an agent plugin |
| OpenCode | `opencode plugin add github:cofin/flow` |
| VS Code / Copilot | Use **Chat: Install Plugin From Source** with the extracted [Flow Copilot package](https://github.com/cofin/flow/releases/latest) |

## Try it

Open your repository and ask your agent to set up Flow (`/flow setup` in Antigravity). Then give it a goal.

> Use Flow to plan passwordless sign-in. Keep existing sessions working and include an account recovery path.

Read the spec and ask for changes. When you're ready, tell the agent to approve and implement the plan. Flow schedules tasks that can run together and reviews each chapter before dependent work starts.

## Flow Studio

Edit a section, compare changes, leave a review note, or see why a task is waiting. Open Studio in Antigravity or run it locally from your project.

```bash
npx --yes --package github:cofin/flow flow-studio
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/agy-studio-dark.png">
  <img alt="Flow Studio showing a passwordless sign-in spec and its tasks" src="assets/screenshots/agy-studio-light.png">
</picture>

[Editor extension](vscode-extension/README.md) · [Studio guide](skills/flow/references/studio.md) · [Commands](skills/flow/SKILL.md) · [Knowledge bundles](skills/flow/guides/okf.md) · [Contributing](CONTRIBUTING.md) · [License](LICENSE)
