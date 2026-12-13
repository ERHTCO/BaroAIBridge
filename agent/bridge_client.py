"""Small JSON-Lines TCP client for the BaroAIBridge editor protocol."""

from __future__ import annotations

import json
import socket
import time
import uuid
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = 1
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class BridgeError(RuntimeError):
    def __init__(self, message: str, code: str | None = None, detail: str | None = None,
                 step: str | None = None, entity_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.detail = detail
        self.step = step
        self.entity_id = entity_id

    def summary(self) -> str:
        parts = [self.code or "BRIDGE_ERROR", str(self)]
        if self.step:
            parts.append(f"step={self.step}")
        if self.entity_id:
            parts.append(f"entityId={self.entity_id}")
        if self.detail:
            parts.append(str(self.detail))
        return " | ".join(parts)


@dataclass
class BridgeClient:
    host: str = "127.0.0.1"
    port: int = 47621
    timeout: float = 30.0

    def _request(self, command: str, payload: dict | None = None, request_id: str | None = None) -> dict:
        request = {
            "protocolVersion": PROTOCOL_VERSION,
            "requestId": request_id or f"phase3-{uuid.uuid4().hex[:12]}",
            "command": command,
            "payload": payload if payload is not None else {},
        }
        raw = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
            sock.settimeout(self.timeout)
            sock.sendall(raw)
            chunks = b""
            while b"\n" not in chunks:
                chunk = sock.recv(65536)
                if not chunk:
                    raise BridgeError("bridge closed the connection before responding")
                chunks += chunk
                if len(chunks) > MAX_RESPONSE_BYTES:
                    raise BridgeError("bridge response exceeds the safety limit")
        response = json.loads(chunks.split(b"\n", 1)[0].decode("utf-8"))
        if response.get("protocolVersion") != PROTOCOL_VERSION:
            raise BridgeError(f"unexpected protocolVersion {response.get('protocolVersion')!r}")
        if response.get("ok") is not True:
            error = response.get("error") or {}
            raise BridgeError(
                error.get("message") or "bridge command failed",
                code=error.get("code"),
                detail=error.get("detail"),
                step=error.get("step"),
                entity_id=error.get("entityId"),
            )
        return response.get("result") or {}

    def clear_all(self, layers: list[str] | None = None) -> dict:
        """Clear all entities, or only entities whose Layer matches `layers`.

        `layers=None` and `layers=[]` keep the legacy full-clear behavior.
        """
        payload = {} if layers is None else {"layers": list(layers)}
        return self._request("editor.clear_all", payload)

    def build_batch(self, payload: dict) -> dict:
        return self._request("editor.build_batch", payload)

    def get_snapshot(self) -> dict:
        return self._request("editor.get_snapshot")

    def wait_until_listening(self, timeout: float = 30.0, poll_interval: float = 0.5) -> None:
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                self.get_snapshot()
                return
            except BridgeError as exc:
                if exc.code not in ("NOT_IN_SUB_EDITOR",):
                    raise
                last_error = exc
            except OSError as exc:
                last_error = exc
            time.sleep(poll_interval)
        raise BridgeError(f"bridge did not become ready within {timeout:.0f}s: {last_error}")
