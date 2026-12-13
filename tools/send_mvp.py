#!/usr/bin/env python3
"""BaroAIBridge Phase 1 MVP test client.

Sends one fixed MVP request to the locally running Barotrauma bridge
(127.0.0.1:47621, JSON Lines over TCP), then prints the formatted response.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
import traceback

HOST = "127.0.0.1"
PORT = 47621
TIMEOUT_SECONDS = 10.0
MAX_RESPONSE_BYTES = 256 * 1024

REQUEST = {
    "protocolVersion": 1,
    "requestId": "phase1-0001",
    "command": "mvp.create_layout",
    "payload": {
        "wallRect": {
            "x": -300,
            "y": 100,
            "width": 192,
            "height": 32,
        },
        "junctionBoxPosition": {
            "x": 0,
            "y": 0,
        },
        "wire": {
            "connectionName": "power",
            "freeEnd": {
                "x": 220,
                "y": -80,
            },
        },
    },
}


def log_directory() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        local_app_data = os.path.expanduser("~")
    return os.path.join(local_app_data, "BarotraumaAI", "logs")


def setup_logging() -> str:
    directory = log_directory()
    os.makedirs(directory, exist_ok=True)
    log_path = os.path.join(directory, "python_client.log")
    logging.basicConfig(
        filename=log_path,
        filemode="a",
        level=logging.DEBUG,
        format="%(asctime)s.%(msecs)03d UTC %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        encoding="utf-8",
    )
    return log_path


def read_one_line(sock: socket.socket) -> str:
    """Reads bytes until the first newline (JSON Lines framing)."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("connection closed before a complete response line was received")
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise ValueError(f"response exceeds the {MAX_RESPONSE_BYTES} byte safety limit")
        newline_index = chunk.find(b"\n")
        if newline_index >= 0:
            chunks.append(chunk[:newline_index])
            break
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="strict").rstrip("\r")


def main() -> int:
    log_path = setup_logging()
    request_id = REQUEST["requestId"]
    logging.info("python client starting; log file = %s", log_path)
    logging.info("sending requestId=%s payload=%s", request_id, json.dumps(REQUEST, ensure_ascii=False))

    try:
        payload = json.dumps(REQUEST, ensure_ascii=False).encode("utf-8") + b"\n"
        logging.info("connecting to %s:%d (timeout %.1fs)", HOST, PORT, TIMEOUT_SECONDS)
        with socket.create_connection((HOST, PORT), timeout=TIMEOUT_SECONDS) as sock:
            sock.settimeout(TIMEOUT_SECONDS)
            sock.sendall(payload)
            logging.info("request sent (%d bytes), waiting for a single response line", len(payload))

            response_text = read_one_line(sock)
            logging.info("raw response: %s", response_text)

        try:
            response = json.loads(response_text)
        except json.JSONDecodeError:
            logging.error("response was not valid JSON:\n%s", traceback.format_exc())
            print("ERROR: the bridge returned a response that is not valid JSON:", file=sys.stderr)
            print(response_text, file=sys.stderr)
            return 1

        logging.info("response JSON: %s", json.dumps(response, ensure_ascii=False))
        print(json.dumps(response, indent=2, ensure_ascii=False))

        if response.get("ok") is True:
            print("\nSUCCESS: BaroAIBridge created the Phase 1 MVP layout.")
            logging.info("request %s succeeded", response.get("requestId", request_id))
            return 0

        error = response.get("error") or {}
        print(
            f"\nFAILURE: {error.get('code', 'UNKNOWN_ERROR')} - {error.get('message', '')}",
            file=sys.stderr,
        )
        logging.error("request %s failed: %s", response.get("requestId", request_id), error)
        return 1

    except ConnectionRefusedError:
        logging.error("connection refused - is the bridge plugin loaded?\n%s", traceback.format_exc())
        print(f"ERROR: connection to {HOST}:{PORT} was refused. Is the Barotrauma plugin running?", file=sys.stderr)
        return 1
    except socket.timeout:
        logging.error("socket timeout\n%s", traceback.format_exc())
        print(f"ERROR: timed out while talking to {HOST}:{PORT}.", file=sys.stderr)
        return 1
    except (ConnectionError, OSError) as exc:
        logging.error("connection error: %s\n%s", exc, traceback.format_exc())
        print(f"ERROR: connection to {HOST}:{PORT} failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - explicit catch-all per task requirements
        logging.error("unexpected error: %s\n%s", exc, traceback.format_exc())
        print(f"ERROR: unexpected failure: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
