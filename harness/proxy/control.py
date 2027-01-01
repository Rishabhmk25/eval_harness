"""Private, bounded Unix socket exchanges between the runner and its gateway."""

from __future__ import annotations

import json
import socket
import socketserver
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from harness.budgets import RecoveryError


def rpc(path: Path, action: str, *, timeout_s: float = 30, **data: Any) -> Any:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout_s)
        conn.connect(str(path))
        conn.sendall(json.dumps({"action": action, **data}, allow_nan=False).encode() + b"\n")
        with conn.makefile("rb") as stream:
            line = stream.readline(32 * 1024 * 1024)
        if not line.endswith(b"\n"):
            raise RecoveryError("Incomplete gateway control response")
        result = json.loads(line)
        if "ok" not in result:
            raise RecoveryError("Gateway control request failed")
        return result["ok"]


@contextmanager
def listen(path: Path, dispatch: Callable[[dict[str, Any]], Any]) -> Iterator[None]:
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.request.settimeout(30)
            try:
                request = json.loads(self.rfile.readline(2 * 1024 * 1024))
                response = json.dumps({"ok": dispatch(request)}, allow_nan=False)
            except Exception:
                response = '{"error":true}'
            try:
                self.wfile.write(response.encode() + b"\n")
            except BrokenPipeError:
                return

    with socketserver.UnixStreamServer(str(path), Handler) as server:
        path.chmod(0o600)
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            yield
        finally:
            server.shutdown()
            worker.join()
            path.unlink(missing_ok=True)
