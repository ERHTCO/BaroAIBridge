#!/usr/bin/env python3
"""BaroAIBridge Phase 2A smoke test.

Sequence:
  1. editor.clear_all   - wipe the current Submarine Editor canvas.
  2. editor.build_batch - build a minimal two-compartment test submarine
                          (dry room + ballast tank, outer walls, partition + door,
                           reactor/junction box/nav terminal/pump, three dual-ended
                           wires, and a connected waypoint graph through the door).
  3. editor.get_snapshot - pull a health summary and assert all expected values.

Standard library only.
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
TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 512 * 1024

PROTOCOL_VERSION = 1

# ---------------------------------------------------------------------------
# Minimal two-compartment test submarine (all coordinates are submarine-local;
# the C# executor applies Submarine.HiddenSubPosition internally).
# Layout: dry room x[-600,-100] y[0,300], ballast tank x[-100,300] y[0,300].
# ---------------------------------------------------------------------------

CLEAR_ALL_REQUEST = {
    "protocolVersion": PROTOCOL_VERSION,
    "requestId": "phase2a-clear-0001",
    "command": "editor.clear_all",
    "payload": {},
}

BUILD_BATCH_REQUEST = {
    "protocolVersion": PROTOCOL_VERSION,
    "requestId": "phase2a-build-0001",
    "command": "editor.build_batch",
    "payload": {
        "hulls": [
            {"id": "hull_dry", "rect": {"x": -600, "y": 300, "width": 500, "height": 300},
             "roomName": "RoomName.CommandRoom"},
            {"id": "hull_ballast", "rect": {"x": -100, "y": 300, "width": 400, "height": 300},
             "roomName": "RoomName.Ballast"},
        ],
        "structures": [
            {"id": "wall_top", "prefab": "ff_x_wall", "rect": {"x": -632, "y": 332, "width": 1064, "height": 32}},
            {"id": "wall_bottom", "prefab": "ff_x_wall", "rect": {"x": -632, "y": 0, "width": 1064, "height": 32}},
            {"id": "wall_left", "prefab": "ff_y_wall", "rect": {"x": -632, "y": 332, "width": 32, "height": 364}},
            {"id": "wall_right", "prefab": "ff_y_wall", "rect": {"x": 300, "y": 332, "width": 32, "height": 364}},
            # The partition is split around the door opening (wall bodies are solid;
            # a Gap only makes the hull boundary passable, it does not cut a hole in a wall).
            {"id": "wall_partition_top", "prefab": "ff_y_wall", "rect": {"x": -124, "y": 300, "width": 32, "height": 46}},
            {"id": "wall_partition_bottom", "prefab": "ff_y_wall", "rect": {"x": -124, "y": 46, "width": 32, "height": 46}},
        ],
        "gaps": [
            {"id": "gap_door", "rect": {"x": -120, "y": 254, "width": 24, "height": 208}, "isHorizontal": True},
        ],
        "items": [
            {"id": "reactor_1", "prefab": "reactor1", "position": {"x": -480, "y": 150}},
            {"id": "jb_1", "prefab": "junctionbox", "position": {"x": -330, "y": 150}},
            {"id": "nav_1", "prefab": "navterminal", "position": {"x": -200, "y": 110}},
            {"id": "pump_1", "prefab": "pump", "position": {"x": 100, "y": 150}},
            {"id": "door_1", "prefab": "door", "position": {"x": -108, "y": 150}, "linkedTo": ["gap_door"]},
        ],
        "wires": [
            {"id": "wire_power_reactor", "prefab": "wire",
             "from": {"itemId": "reactor_1", "connectionName": "power_out"},
             "to": {"itemId": "jb_1", "connectionName": "power"},
             "nodes": [{"x": -480, "y": 150}, {"x": -330, "y": 150}]},
            {"id": "wire_power_pump", "prefab": "wire",
             "from": {"itemId": "jb_1", "connectionName": "power"},
             "to": {"itemId": "pump_1", "connectionName": "power_in"},
             "nodes": [{"x": -330, "y": 150}, {"x": 100, "y": 150}]},
            {"id": "wire_signal_pump", "prefab": "wire",
             "from": {"itemId": "nav_1", "connectionName": "velocity_y_out"},
             "to": {"itemId": "pump_1", "connectionName": "set_targetlevel"},
             "nodes": [{"x": -200, "y": 110}, {"x": 100, "y": 150}]},
        ],
        "waypoints": [
            {"id": "wp_dry_a", "position": {"x": -560, "y": 150}, "spawnType": "Path",
             "connections": [
                 ["wp_dry_a", "wp_dry_b"],
                 ["wp_dry_b", "wp_door"],
                 ["wp_door", "wp_ballast_a"],
                 ["wp_ballast_a", "wp_ballast_b"],
             ]},
            {"id": "wp_dry_b", "position": {"x": -330, "y": 150}, "spawnType": "Path"},
            {"id": "wp_door", "position": {"x": -108, "y": 150}, "spawnType": "Path", "doorId": "door_1"},
            {"id": "wp_ballast_a", "position": {"x": 0, "y": 150}, "spawnType": "Path"},
            {"id": "wp_ballast_b", "position": {"x": 200, "y": 150}, "spawnType": "Path"},
        ],
    },
}

SNAPSHOT_REQUEST = {
    "protocolVersion": PROTOCOL_VERSION,
    "requestId": "phase2a-snapshot-0001",
    "command": "editor.get_snapshot",
    "payload": {},
}

EXPECTED = {
    "hulls": 2,
    "structures": 6,
    "gaps": 1,
    "items": 5,
    "wires": 3,
    "waypoints": 5,
    "total_hull_area": 270000.0,
    "ballast_area": 120000.0,
    "ballast_ratio": 120000.0 / 270000.0,
    "waypoint_components": 1,
}


def log_directory() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local_app_data, "BarotraumaAI", "logs")


def setup_logging() -> str:
    directory = log_directory()
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "phase2a_smoke.log")
    logging.basicConfig(
        filename=path,
        filemode="a",
        level=logging.DEBUG,
        format="%(asctime)s.%(msecs)03d UTC %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        encoding="utf-8",
    )
    return path


def read_one_line(sock: socket.socket) -> str:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError("connection closed before a complete response line was received")
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise ValueError(f"response exceeds the {MAX_RESPONSE_BYTES} byte safety limit")
        newline = chunk.find(b"\n")
        if newline >= 0:
            chunks.append(chunk[:newline])
            break
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="strict").rstrip("\r")


def send_command(request: dict) -> dict:
    request_id = request["requestId"]
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
    logging.info("-> %s (%d bytes)", request_id, len(payload))
    with socket.create_connection((HOST, PORT), timeout=TIMEOUT_SECONDS) as sock:
        sock.settimeout(TIMEOUT_SECONDS)
        sock.sendall(payload)
        raw = read_one_line(sock)
    logging.info("<- %s", raw)
    response = json.loads(raw)
    if response.get("protocolVersion") != PROTOCOL_VERSION:
        raise AssertionError(f"unexpected protocolVersion: {response.get('protocolVersion')}")
    if response.get("requestId") != request_id:
        raise AssertionError(f"requestId mismatch: expected {request_id}, got {response.get('requestId')}")
    if response.get("ok") is not True:
        error = response.get("error") or {}
        raise AssertionError(
            f"command {request_id} failed: {error.get('code')} - {error.get('message')} "
            f"(step={error.get('step')}, entityId={error.get('entityId')}, detail={error.get('detail')})"
        )
    return response


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> int:
    log_path = setup_logging()
    logging.info("=== Phase 2A smoke test start (log=%s) ===", log_path)
    print(f"[phase2a] log: {log_path}")

    try:
        # 1) clear_all
        clear_response = send_command(CLEAR_ALL_REQUEST)
        clear_result = clear_response["result"]
        print("[phase2a] clear_all:", json.dumps(clear_result, ensure_ascii=False))
        remaining = clear_result["remaining"]
        for key in ("hulls", "structures", "gaps", "items", "wires", "waypoints"):
            check(remaining.get(key) == 0, f"clear_all left {key}={remaining.get(key)} on the submarine")
        logging.info("clear_all OK: %s", json.dumps(clear_result, ensure_ascii=False))

        # 2) build_batch
        build_response = send_command(BUILD_BATCH_REQUEST)
        build_result = build_response["result"]
        print("[phase2a] build_batch:", json.dumps(build_result, ensure_ascii=False))
        created = build_result["created"]
        for key in ("hulls", "structures", "gaps", "items", "wires", "waypoints"):
            check(created.get(key) == EXPECTED[key],
                  f"build_batch created {key}={created.get(key)}, expected {EXPECTED[key]}")
        check(len(build_result.get("wires", [])) == EXPECTED["wires"],
              f"build_batch wire results count={len(build_result.get('wires', []))}")
        for wire in build_result["wires"]:
            check(wire.get("connected") is True and wire.get("connectedEndCount") == 2,
                  f"wire {wire.get('id')} is not dual-ended: {wire}")
        check(build_result.get("waypointConnectedComponents") == 1,
              f"build_batch waypoint components={build_result.get('waypointConnectedComponents')}")
        check(abs(float(build_result.get("totalHullArea", -1)) - EXPECTED["total_hull_area"]) < 0.5,
              f"totalHullArea={build_result.get('totalHullArea')}")
        logging.info("build_batch OK: %s", json.dumps(build_result, ensure_ascii=False))

        # 3) get_snapshot
        snapshot_response = send_command(SNAPSHOT_REQUEST)
        snapshot = snapshot_response["result"]
        print("[phase2a] snapshot:", json.dumps(snapshot, ensure_ascii=False, indent=2))
        logging.info("snapshot: %s", json.dumps(snapshot, ensure_ascii=False))

        counts = snapshot["counts"]
        for key in ("hulls", "structures", "gaps", "items", "wires", "waypoints"):
            check(counts.get(key) == EXPECTED[key],
                  f"snapshot counts.{key}={counts.get(key)}, expected {EXPECTED[key]}")

        hulls = snapshot["hulls"]
        check(hulls["count"] == EXPECTED["hulls"], f"snapshot hulls.count={hulls['count']}")
        check(abs(float(hulls["totalArea"]) - EXPECTED["total_hull_area"]) < 0.5,
              f"snapshot hulls.totalArea={hulls['totalArea']}")
        check(abs(float(hulls["ballastArea"]) - EXPECTED["ballast_area"]) < 0.5,
              f"snapshot hulls.ballastArea={hulls['ballastArea']}")
        check(abs(float(hulls["ballastAreaRatio"]) - EXPECTED["ballast_ratio"]) < 0.001,
              f"snapshot hulls.ballastAreaRatio={hulls['ballastAreaRatio']}")

        wires = snapshot["wires"]
        check(wires["total"] == EXPECTED["wires"], f"snapshot wires.total={wires['total']}")
        check(wires["dualEnded"] == EXPECTED["wires"], f"snapshot wires.dualEnded={wires['dualEnded']}")

        graph = snapshot["waypointGraph"]
        check(graph["count"] == EXPECTED["waypoints"], f"snapshot waypointGraph.count={graph['count']}")
        check(graph["componentCount"] == EXPECTED["waypoint_components"],
              f"snapshot waypointGraph.componentCount={graph['componentCount']}")
        check(not graph.get("isolatedWaypoints"),
              f"snapshot has isolated waypoints: {graph.get('isolatedWaypoints')}")

        panels = {panel["identifier"]: panel for panel in snapshot["connectionPanels"]}
        check(not any(panel["overLimit"] for panel in snapshot["connectionPanels"]),
              "some connection panel exceeds its pin limit")
        check(panels.get("reactor1", {}).get("usedWires") == 1,
              f"reactor usedWires={panels.get('reactor1', {}).get('usedWires')}")
        check(panels.get("junctionbox", {}).get("usedWires") == 2,
              f"junctionbox usedWires={panels.get('junctionbox', {}).get('usedWires')}")
        check(panels.get("pump", {}).get("usedWires") == 2,
              f"pump usedWires={panels.get('pump', {}).get('usedWires')}")
        check(panels.get("navterminal", {}).get("usedWires") == 1,
              f"navterminal usedWires={panels.get('navterminal', {}).get('usedWires')}")
        check(panels.get("door", {}).get("usedWires") == 0,
              f"door usedWires={panels.get('door', {}).get('usedWires')}")

        print("\n[phase2a] ALL ASSERTIONS PASSED")
        print(f"[phase2a] log file: {log_path}")
        logging.info("=== Phase 2A smoke test PASSED ===")
        return 0
    except (ConnectionRefusedError, socket.timeout, ConnectionError, OSError) as exc:
        logging.error("network error: %s\n%s", exc, traceback.format_exc())
        print(f"\n[phase2a] NETWORK ERROR: {exc}")
        print(f"[phase2a] log file: {log_path}")
        return 1
    except Exception as exc:  # noqa: BLE001 - explicit catch-all per task requirements
        logging.error("smoke test failure: %s\n%s", exc, traceback.format_exc())
        print(f"\n[phase2a] FAILED: {exc}")
        print(f"[phase2a] log file: {log_path}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
