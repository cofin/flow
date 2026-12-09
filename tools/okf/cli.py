"""Zero-dependency `flow-okf` Python entry point delegating to the wheel-bundled Node ESM engine."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def resolve_flow_okf_script() -> Path:
    """Locate `flow-okf.mjs` in either an editable source checkout or a built wheel."""
    pkg_dir = Path(__file__).resolve().parent
    repo_script = pkg_dir.parent.parent / "bin" / "flow-okf.mjs"
    if repo_script.is_file():
        return repo_script
    bundled_script = pkg_dir / "_bundle" / "bin" / "flow-okf.mjs"
    if bundled_script.is_file():
        return bundled_script
    msg = f"flow-okf bundle not found at {repo_script} or {bundled_script}"
    raise FileNotFoundError(msg)


def main(argv: list[str] | None = None) -> int:
    """Execute `flow-okf.mjs` via `node` and propagate its exit code."""
    node_bin = shutil.which("node")
    if not node_bin:
        sys.stderr.write("flow-okf error: Node.js (>= 20) is required on PATH to run flow-okf.\n")
        return 2
    script = resolve_flow_okf_script()
    args = sys.argv[1:] if argv is None else argv
    proc = subprocess.run([node_bin, str(script), *args], check=False)
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
