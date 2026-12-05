"""Zuban LSP client, warm AF_UNIX daemon, and CLI check helpers.

Provides an in-process stdio JSON-RPC client for ``zuban server`` plus an
optional background ``AF_UNIX`` daemon that keeps a warm server per workspace
stamp for fast repeated queries. Falls back transparently to direct in-process
execution on platforms without ``AF_UNIX`` sockets (such as Windows).
"""

import hashlib
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from tools.health.models import HoverInfo, ToolStatus
from tools.health.serialization import decode_json, encode_json
from tools.health.tools_runner import resolve_tool

__all__ = (
    "DAEMON_IDLE_TTL_SECONDS",
    "TypeOracle",
    "ZubanDaemonClient",
    "ZubanLspClient",
    "byte_col_to_utf16",
    "daemon_socket_path",
    "daemon_status",
    "mask_file_type_ignores",
    "parse_hover_markdown",
    "run_daemon_server",
    "run_zuban_cli_check",
    "stop_daemon",
    "utf16_to_char_col",
)

DAEMON_IDLE_TTL_SECONDS = 180.0
_FILE_IGNORE_RE = re.compile(
    r"(#\s*(?:type:\s*ignore\b|mypy:\s*ignore-errors\b|pyright:\s*ignore\b|"
    r"zuban:\s*ignore-errors\b|pytype:\s*skip-file\b)[^\n]*)"
)
_FENCED_BLOCK_RE = re.compile(r"```[a-zA-Z0-9_-]*\n(.*?)```", re.DOTALL)
_HEADER_TYPE_RE = re.compile(r"^(?:\([^)]+\)\s+)?[A-Za-z_][\w.]*\s*:\s*(.+)$")


class TypeOracle(Protocol):
    """Minimal typing query interface satisfied by ``ZubanLspClient`` and fakes."""

    def open_document(self, path: Path, text: str | None = None, *, mask_ignores: bool = True) -> str:
        """Open ``path`` in the type server and return its document URI."""
        ...

    def close_document(self, uri: str) -> None:
        """Close a previously opened document URI."""
        ...

    def hover(self, uri: str, line: int, character: int) -> HoverInfo | None:
        """Return parsed hover details for a 0-based LSP line and UTF-16 character."""
        ...

    def completion(self, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Return completion items at a 0-based LSP line and UTF-16 character."""
        ...

    def definition(self, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Return definition locations at a 0-based position."""
        ...

    def type_definition(self, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Return type definition locations at a 0-based position."""
        ...

    def declaration(self, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Return declaration locations at a 0-based position."""
        ...

    def signature_help(self, uri: str, line: int, character: int) -> dict[str, Any] | None:
        """Return active signature help at a 0-based position."""
        ...

    def document_symbols(self, uri: str) -> list[dict[str, Any]]:
        """Return document symbols for ``uri``."""
        ...

    def diagnostics(self, uri: str) -> list[dict[str, Any]]:
        """Return pull or cached push diagnostics for ``uri``."""
        ...

    def close(self) -> None:
        """Shut down the underlying type server cleanly."""
        ...


class ZubanLspClient:
    """Synchronous JSON-RPC stdio client for ``zuban server``."""

    def __init__(
        self,
        workspace: Path,
        command: tuple[str, ...],
        *,
        mode: str = "auto",
        python_executable: str | None = None,
        timeout: float = 15.0,
    ) -> None:
        """Launch ``zuban server`` rooted at ``workspace`` and perform LSP initialize."""
        self.workspace = workspace.resolve()
        self.command = command
        self.mode = mode
        self.python_executable = python_executable or sys.executable
        self.timeout = timeout
        self._next_id = 1
        self._versions: dict[str, int] = {}
        self._published_diagnostics: dict[str, list[dict[str, Any]]] = {}
        self._closed = False
        self._proc = subprocess.Popen(
            [*command, "server"],
            cwd=str(self.workspace),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self._initialize()

    def __enter__(self) -> "ZubanLspClient":
        """Enter context manager returning this active client."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Exit context manager and terminate the server process."""
        self.close()

    def open_document(self, path: Path, text: str | None = None, *, mask_ignores: bool = True) -> str:
        """Send ``textDocument/didOpen`` or ``didChange`` for ``path``."""
        resolved = path.resolve()
        uri = resolved.as_uri()
        raw_text = text if text is not None else resolved.read_text(encoding="utf-8", errors="replace")
        content = mask_file_type_ignores(raw_text) if mask_ignores else raw_text
        if uri in self._versions:
            version = self._versions[uri] + 1
            self._versions[uri] = version
            self._notify(
                "textDocument/didChange",
                {
                    "textDocument": {"uri": uri, "version": version},
                    "contentChanges": [{"text": content}],
                },
            )
        else:
            self._versions[uri] = 1
            self._notify(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": "python",
                        "version": 1,
                        "text": content,
                    }
                },
            )
        return uri

    def close_document(self, uri: str) -> None:
        """Send ``textDocument/didClose`` when ``uri`` is open."""
        if uri not in self._versions:
            return
        del self._versions[uri]
        self._published_diagnostics.pop(uri, None)
        self._notify("textDocument/didClose", {"textDocument": {"uri": uri}})

    def hover(self, uri: str, line: int, character: int) -> HoverInfo | None:
        """Query ``textDocument/hover`` and parse its markdown contents."""
        result = self._request(
            "textDocument/hover",
            {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}},
        )
        if not isinstance(result, dict):
            return None
        markdown = self._extract_hover_text(result.get("contents"))
        if not markdown:
            return None
        return parse_hover_markdown(markdown)

    def completion(self, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Query ``textDocument/completion`` and normalize to a list of items."""
        result = self._request(
            "textDocument/completion",
            {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}},
        )
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        if isinstance(result, dict) and isinstance(result.get("items"), list):
            return [item for item in result["items"] if isinstance(item, dict)]
        return []

    def definition(self, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Query ``textDocument/definition`` and normalize to a list of locations."""
        return self._location_request("textDocument/definition", uri, line, character)

    def type_definition(self, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Query ``textDocument/typeDefinition`` and normalize to a list of locations."""
        return self._location_request("textDocument/typeDefinition", uri, line, character)

    def declaration(self, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Query ``textDocument/declaration`` and normalize to a list of locations."""
        return self._location_request("textDocument/declaration", uri, line, character)

    def signature_help(self, uri: str, line: int, character: int) -> dict[str, Any] | None:
        """Query ``textDocument/signatureHelp``."""
        result = self._request(
            "textDocument/signatureHelp",
            {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}},
        )
        return result if isinstance(result, dict) else None

    def document_symbols(self, uri: str) -> list[dict[str, Any]]:
        """Query ``textDocument/documentSymbol``."""
        result = self._request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        return []

    def diagnostics(self, uri: str) -> list[dict[str, Any]]:
        """Query pull ``textDocument/diagnostic`` falling back to cached push diagnostics."""
        result = self._request("textDocument/diagnostic", {"textDocument": {"uri": uri}})
        if isinstance(result, dict) and isinstance(result.get("items"), list):
            return [item for item in result["items"] if isinstance(item, dict)]
        return list(self._published_diagnostics.get(uri, ()))

    def close(self) -> None:
        """Send LSP shutdown/exit notifications and reap the child process."""
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.poll() is None:
                self._request("shutdown", None, timeout=2.0)
                self._notify("exit", None)
        except (OSError, RuntimeError, TimeoutError, ValueError):
            pass
        for stream in (self._proc.stdin, self._proc.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            self._proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=2.0)

    def _initialize(self) -> None:
        """Send LSP ``initialize`` and ``initialized`` handshake."""
        init_options: dict[str, Any] = {
            "typeCheckingMode": self.mode,
            "diagnosticMode": "openFilesOnly",
            "pythonExecutable": self.python_executable,
        }
        self._request(
            "initialize",
            {
                "processId": os.getpid(),
                "rootUri": self.workspace.as_uri(),
                "rootPath": str(self.workspace),
                "capabilities": {
                    "textDocument": {
                        "hover": {"contentFormat": ["markdown", "plaintext"]},
                        "completion": {"completionItem": {"snippetSupport": False}},
                        "publishDiagnostics": {},
                        "diagnostic": {},
                    }
                },
                "initializationOptions": init_options,
            },
        )
        self._notify("initialized", {})

    def _location_request(self, method: str, uri: str, line: int, character: int) -> list[dict[str, Any]]:
        """Normalize LSP location, location list, or location link payloads."""
        result = self._request(
            method,
            {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}},
        )
        if isinstance(result, dict):
            return [result]
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        return []

    def _notify(self, method: str, params: object) -> None:
        """Write a JSON-RPC notification frame without expecting a response."""
        payload: dict[str, object] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._write_message(payload)

    def _request(self, method: str, params: object, *, timeout: float | None = None) -> Any:
        """Send a JSON-RPC request and read messages until its response arrives."""
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._write_message(payload)
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        while time.monotonic() < deadline:
            msg = self._read_message(max(0.05, deadline - time.monotonic()))
            if msg is None:
                continue
            if "method" in msg and "id" not in msg:
                self._handle_notification(msg)
                continue
            if "method" in msg and "id" in msg:
                self._write_message({"jsonrpc": "2.0", "id": msg["id"], "result": None})
                continue
            if msg.get("id") == req_id:
                if "error" in msg:
                    return None
                return msg.get("result")
        raise TimeoutError(f"Zuban LSP request timed out for {method}")

    def _handle_notification(self, msg: dict[str, Any]) -> None:
        """Cache push ``publishDiagnostics`` updates received during requests."""
        if msg.get("method") == "textDocument/publishDiagnostics":
            params = msg.get("params")
            if isinstance(params, dict) and isinstance(params.get("uri"), str):
                items = params.get("diagnostics")
                if isinstance(items, list):
                    self._published_diagnostics[params["uri"]] = [d for d in items if isinstance(d, dict)]

    def _write_message(self, payload: dict[str, object]) -> None:
        """Frame and write a single LSP message to child stdin."""
        stdin = self._proc.stdin
        if stdin is None or self._proc.poll() is not None:
            raise RuntimeError("Zuban LSP process is not running")
        body = encode_json(payload).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        stdin.write(header + body)
        stdin.flush()

    def _read_message(self, timeout: float) -> dict[str, Any] | None:
        """Read one Content-Length framed JSON-RPC message within ``timeout``."""
        stdout = self._proc.stdout
        if stdout is None:
            return None
        result_box: list[dict[str, Any] | None] = []
        error_box: list[BaseException] = []

        def _reader() -> None:
            try:
                content_length = 0
                while True:
                    line = stdout.readline()
                    if not line:
                        result_box.append(None)
                        return
                    if line in (b"\r\n", b"\n"):
                        break
                    decoded = line.decode("ascii", errors="ignore").strip()
                    if decoded.lower().startswith("content-length:"):
                        content_length = int(decoded.split(":", 1)[1].strip())
                if content_length <= 0:
                    result_box.append(None)
                    return
                body = stdout.read(content_length)
                parsed = decode_json(body)
                result_box.append(parsed if isinstance(parsed, dict) else None)
            except (OSError, ValueError) as exc:
                error_box.append(exc)

        thread = threading.Thread(target=_reader, daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            raise TimeoutError("Timed out reading Zuban LSP response")
        if error_box:
            raise RuntimeError(str(error_box[0])) from error_box[0]
        return result_box[0] if result_box else None

    @classmethod
    def _extract_hover_text(cls, contents: object) -> str:
        """Normalize LSP hover ``contents`` union variants into plain markdown text."""
        if isinstance(contents, str):
            return contents
        if isinstance(contents, dict):
            val = contents.get("value")
            return str(val) if val is not None else ""
        if isinstance(contents, list):
            parts = [cls._extract_hover_text(item) for item in contents]
            return "\n\n".join(part for part in parts if part)
        return ""


class ZubanDaemonClient:
    """Thin client talking to a warm ``AF_UNIX`` Zuban daemon socket."""

    def __init__(self, sock_path: Path, *, timeout: float = 15.0) -> None:
        """Bind to ``sock_path`` for newline-delimited JSON RPC queries."""
        self.sock_path = sock_path
        self.timeout = timeout

    def call(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one daemon command and return its decoded JSON response."""
        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
            raise RuntimeError("AF_UNIX sockets are not supported on this platform")
        payload = f"{encode_json({'action': action, 'params': params or {}})}\n".encode()
        with socket.socket(af_unix, socket.SOCK_STREAM) as conn:
            conn.settimeout(self.timeout)
            conn.connect(str(self.sock_path))
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
            chunks: list[bytes] = []
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        raw = b"".join(chunks).decode("utf-8").strip()
        decoded = decode_json(raw) if raw else {}
        return decoded if isinstance(decoded, dict) else {"ok": False, "error": "invalid response"}


def byte_col_to_utf16(line_text: str, byte_col: int) -> int:
    """Convert a UTF-8 byte column offset (such as ``ast.Node.col_offset``) to UTF-16 code units."""
    raw = line_text.encode("utf-8")
    clamped = max(0, min(byte_col, len(raw)))
    prefix = raw[:clamped].decode("utf-8", errors="ignore")
    return len(prefix.encode("utf-16-le")) // 2


def utf16_to_char_col(line_text: str, utf16_col: int) -> int:
    """Convert a 0-based UTF-16 LSP column offset to a Python character index."""
    encoded = line_text.encode("utf-16-le")
    clamped = max(0, min(utf16_col * 2, len(encoded)))
    return len(encoded[:clamped].decode("utf-16-le", errors="ignore"))


def mask_file_type_ignores(source: str) -> str:
    """Replace type-checker disable comments with equal-length spaces in memory."""

    def _replace(match: re.Match[str]) -> str:
        return " " * len(match.group(1))

    return _FILE_IGNORE_RE.sub(_replace, source)


def parse_hover_markdown(markdown: str) -> HoverInfo:
    """Extract signature header, normalized type string, and docstring from LSP hover markdown."""
    text = markdown.strip()
    blocks = _FENCED_BLOCK_RE.findall(text)
    header = blocks[0].strip() if blocks else (text.splitlines()[0].strip() if text else "")
    first_line = header.splitlines()[0].strip() if header else ""
    type_text = first_line
    match = _HEADER_TYPE_RE.match(first_line)
    if match:
        type_text = match.group(1).strip()
    elif first_line.startswith("(function) ") or first_line.startswith("(method) "):
        type_text = first_line.split(" ", 1)[1].strip()
    doc_part = _FENCED_BLOCK_RE.sub("", text).strip()
    doc_lines = [line.strip() for line in doc_part.splitlines() if line.strip() != "---"]
    doc = "\n".join(doc_lines).strip()
    return HoverInfo(raw_markdown=text, header=header, type_text=type_text, doc=doc)


def daemon_socket_path(workspace: Path, *, mode: str = "auto", python_executable: str | None = None) -> Path:
    """Compute a deterministic, user-private socket path keyed by workspace config stamp."""
    root = workspace.resolve()
    py_exe = python_executable or sys.executable
    hasher = hashlib.sha256()
    hasher.update(root.as_posix().encode("utf-8"))
    hasher.update(mode.encode("utf-8"))
    hasher.update(py_exe.encode("utf-8"))
    for fname in ("pyproject.toml", "mypy.ini", ".flow-health.toml"):
        cand = root / fname
        if cand.is_file():
            try:
                stat = cand.stat()
                hasher.update(f"{fname}:{stat.st_mtime_ns}:{stat.st_size}".encode("ascii"))
            except OSError:
                continue
    digest = hasher.hexdigest()[:16]
    base_dir = Path(tempfile.gettempdir()) / f"flow-zuban-{_user_token()}"
    base_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base_dir / f"{digest}.sock"


def daemon_status(workspace: Path, *, mode: str = "auto") -> dict[str, Any]:
    """Return status information for the workspace's warm Zuban daemon."""
    if not hasattr(socket, "AF_UNIX"):
        return {"supported": False, "running": False, "reason": "AF_UNIX unavailable on this platform"}
    sock_path = daemon_socket_path(workspace, mode=mode)
    if not sock_path.exists():
        return {"supported": True, "running": False, "socket": sock_path.as_posix()}
    try:
        resp = ZubanDaemonClient(sock_path, timeout=2.0).call("status")
        return {"supported": True, "running": True, "socket": sock_path.as_posix(), **resp}
    except (OSError, RuntimeError, ValueError):
        return {"supported": True, "running": False, "socket": sock_path.as_posix(), "stale": True}


def stop_daemon(workspace: Path, *, mode: str = "auto") -> dict[str, Any]:
    """Stop a running warm Zuban daemon and remove any stale socket file."""
    if not hasattr(socket, "AF_UNIX"):
        return {"stopped": False, "reason": "AF_UNIX unavailable on this platform"}
    sock_path = daemon_socket_path(workspace, mode=mode)
    if not sock_path.exists():
        return {"stopped": False, "reason": "not running", "socket": sock_path.as_posix()}
    try:
        ZubanDaemonClient(sock_path, timeout=2.0).call("stop")
        return {"stopped": True, "socket": sock_path.as_posix()}
    except (OSError, RuntimeError, ValueError):
        try:
            sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        return {"stopped": True, "cleaned_stale": True, "socket": sock_path.as_posix()}


def run_daemon_server(
    workspace: Path,
    command: tuple[str, ...],
    *,
    mode: str = "auto",
    idle_ttl: float = DAEMON_IDLE_TTL_SECONDS,
) -> int:
    """Serve Zuban LSP hover and status requests over an ``AF_UNIX`` socket until idle."""
    af_unix = getattr(socket, "AF_UNIX", None)
    if af_unix is None:
        return 1
    sock_path = daemon_socket_path(workspace, mode=mode)
    sock_path.unlink(missing_ok=True)
    last_activity = time.monotonic()
    running = True
    with ZubanLspClient(workspace, command, mode=mode) as client:
        server = socket.socket(af_unix, socket.SOCK_STREAM)
        try:
            server.bind(str(sock_path))
            os.chmod(sock_path, 0o600)
            server.listen(8)
            server.settimeout(1.0)
            while running:
                if time.monotonic() - last_activity > idle_ttl:
                    break
                try:
                    conn, _ = server.accept()
                except TimeoutError:
                    continue
                last_activity = time.monotonic()
                with conn:
                    raw = conn.recv(1048576).decode("utf-8", errors="replace").strip()
                    req = decode_json(raw) if raw else {}
                    action = str(req.get("action") or "") if isinstance(req, dict) else ""
                    raw_params = req.get("params") if isinstance(req, dict) else None
                    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
                    if action == "status":
                        resp: dict[str, Any] = {"ok": True, "pid": os.getpid(), "workspace": workspace.as_posix()}
                    elif action == "stop":
                        resp = {"ok": True, "stopping": True}
                        running = False
                    elif action == "hover":
                        file_path = Path(str(params.get("file") or ""))
                        uri = client.open_document(file_path)
                        info = client.hover(uri, int(params.get("line", 0)), int(params.get("character", 0)))
                        resp = {"ok": True, "hover": info}
                    else:
                        resp = {"ok": False, "error": f"unknown action: {action}"}
                    conn.sendall(f"{encode_json(resp)}\n".encode())
        finally:
            server.close()
            sock_path.unlink(missing_ok=True)
    return 0


def run_zuban_cli_check(
    workspace: Path,
    targets: list[str],
    *,
    snippet: str | None = None,
    mode: str = "auto",
    explicit_bin: str | None = None,
    allow_ephemeral: bool = True,
    offline: bool = False,
    timeout: float = 45.0,
) -> tuple[ToolStatus, int, str]:
    """Run ``zuban check`` or ``zuban mypy`` against ``targets`` or a temporary ``snippet``."""
    status = resolve_tool(
        "zuban",
        workspace,
        explicit_bin=explicit_bin,
        allow_ephemeral=allow_ephemeral,
        offline=offline,
    )
    if not status.command:
        return status, 2, f"zuban is unavailable ({status.detail}). Install: {status.install_hint}"

    subcmd = "mypy" if mode == "mypy" else "check"
    temp_path: Path | None = None
    try:
        if snippet is not None:
            with tempfile.NamedTemporaryFile(
                mode="w",
                suffix=".py",
                prefix="flow_inspect_",
                delete=False,
                encoding="utf-8",
                newline="\n",
            ) as handle:
                handle.write(snippet)
                temp_path = Path(handle.name)
            cmd = [*status.command, subcmd, str(temp_path)]
        else:
            cmd = [*status.command, subcmd, *(targets or ["."])]
        proc = subprocess.run(
            cmd,
            cwd=str(workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return status, proc.returncode, output
    except (OSError, subprocess.SubprocessError) as exc:
        return status, 2, f"zuban execution failed: {exc}"
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _user_token() -> str:
    """Return a filesystem-safe user identifier across POSIX and Windows."""
    getuid = getattr(os, "getuid", None)
    if callable(getuid):
        return str(getuid())
    return re.sub(r"[^A-Za-z0-9_-]", "_", os.environ.get("USERNAME") or os.environ.get("USER") or "user")
