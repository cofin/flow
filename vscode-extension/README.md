# Flow Studio for VS Code & Cursor

**Flow Studio** brings editor-native Spec-Driven Development (`OKF v0.3`) into **VS Code**, **Cursor**, **Windsurf**, and **Positron**. Specs are read straight from your working tree; there is no database, Python, or background service to install.

## Features

- **Inline Spec Review**: Add, reply to, resolve, and reopen line-anchored review notes in the gutter of any `.agents/bundles/specs/**/*.md` or bundle doc. Notes are stored in `<git-common-dir>/spec-feedback/` and dispatched to the active harness (`flow-planning` skill: `/flow:flow-planning` in VS Code / Claude, `/flow-planning` in Cursor / Antigravity, `$flow:flow-planning` in Codex).
- **Status Bar & Quick Actions**: The active spec, task progress, and open review notes, with one-click `Sync`, `Implement`, `Review`, `Revise`, `Search`, and `Open Flow Studio`.
- **Specs & Tasks Explorer**: Specs, chapters, and tasks with status icons; open any worksheet in the editor.
- **`spec.md` CodeLenses**: `Implement <chapter>`, `Review Flow`, `Sync`, `Revise (N open notes)`, and `Open in Flow Studio`.
- **Studio Webview**: The full Studio dashboard, started on demand.

## Installation

```bash
# Install into every editor CLI on PATH (code, code-insiders, cursor, windsurf, positron)
npx --yes --package github:cofin/flow flow-studio-vscode

# Or target one editor
npx --yes --package github:cofin/flow flow-studio-vscode --target cursor
```

The installer runs `<editor> --install-extension flow-studio-<version>.vsix`. Run it from a Remote-SSH, WSL, or dev-container terminal to install on that remote host. Reload the window afterwards.

### From a checkout

```bash
make install-vscode   # npm ci, bundle with esbuild, package the .vsix, install it
make vsix             # only build dist/flow-studio-<version>.vsix
```
