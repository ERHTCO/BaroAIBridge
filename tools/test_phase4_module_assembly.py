"""Phase 4 modular assembly live acceptance test.

Compiles modules/assembly_plan.json with compiler.module_assembler, sends the
resulting editor.build_batch payload, snapshots the editor, optionally waits for
an autosave, and stores all evidence in logs/phase4/.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.autosave_verify import latest_autosave, save_evidence, wait_for_new_autosave  # noqa: E402
from agent.bridge_client import BridgeClient, BridgeError  # noqa: E402
from compiler.module_assembler import assemble  # noqa: E402


def _json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", default=str(ROOT / "modules" / "assembly_plan.json"))
    parser.add_argument("--log-dir", default=str(ROOT / "logs" / "phase4"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47621)
    parser.add_argument("--wait-autosave", type=float, default=420.0)
    parser.add_argument("--no-autosave", action="store_true")
    args = parser.parse_args()

    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    payload, report = assemble(args.plan)
    _json(log_dir / "module_assembly_payload.json", payload)
    _json(log_dir / "module_assembly_report.json", report.to_dict())

    bridge = BridgeClient(host=args.host, port=args.port, timeout=180.0)
    previous_autosave = None if args.no_autosave else latest_autosave()
    result: dict = {
        "phase": 4,
        "kind": "module_assembly",
        "plan": args.plan,
        "assemblyReport": report.to_dict(),
        "checks": [],
    }

    def check(name: str, ok: bool, detail: object = None) -> None:
        result["checks"].append({"name": name, "ok": bool(ok), "detail": detail})

    try:
        bridge.clear_all()
        build = bridge.build_batch(payload)
        result["build"] = build
        snapshot = bridge.get_snapshot()
        _json(log_dir / "module_assembly_snapshot.json", snapshot)
        snapshot_counts = snapshot.get("counts", {})
        expected = {
            "hulls": len(payload["hulls"]),
            "structures": len(payload["structures"]),
            "gaps": len(payload["gaps"]),
            "items": len(payload["items"]) + len(payload["wires"]),
            "waypoints": len(payload["waypoints"]),
        }
        check("buildCreatedCounts", build.get("created") == {
            "hulls": len(payload["hulls"]), "structures": len(payload["structures"]),
            "gaps": len(payload["gaps"]), "items": len(payload["items"]),
            "wires": len(payload["wires"]), "waypoints": len(payload["waypoints"]),
        }, build.get("created"))
        check("snapshotHullsStructuresGaps", all(snapshot_counts.get(k) == expected[k] for k in ("hulls", "structures", "gaps")),
              {"snapshot": snapshot_counts, "expected": expected})
        check("snapshotTotalItems", snapshot_counts.get("items", 0) + snapshot_counts.get("wires", 0) == expected["items"],
              {"snapshotItems": snapshot_counts.get("items"), "snapshotWires": snapshot_counts.get("wires"),
               "expectedTotal": expected["items"]})
        check("snapshotWaypoints", snapshot_counts.get("waypoints") == expected["waypoints"],
              {"snapshot": snapshot_counts.get("waypoints"), "expected": expected["waypoints"]})
        check("noHullOverlap", not report.hullOverlaps, report.hullOverlaps)
        check("netWireMerged", report.netWires == 1, report.netWires)
        check("sealedPortsExecuted", bool(report.sealedPorts), report.sealedPorts)
        graph_components = build.get("waypointConnectedComponents")
        check("waypointGraphReported", isinstance(graph_components, int),
              {"components": graph_components, "expected": "reported; see screenshot"})

        if not args.no_autosave:
            new_autosave = wait_for_new_autosave(previous_autosave, timeout=args.wait_autosave)
            if new_autosave is None:
                check("autosaveArrived", False, "timeout")
            else:
                raw_copy, xml_copy = save_evidence(new_autosave, log_dir, stem="module_assembly")
                result["autosave"] = str(new_autosave)
                result["savedEvidence"] = {"raw": str(raw_copy), "xml": str(xml_copy)}
                check("autosaveArrived", True, new_autosave.name)
    except BridgeError as exc:
        check("bridgeCall", False, exc.summary())
        result["error"] = exc.summary()
    except Exception as exc:  # noqa: BLE001
        check("unexpected", False, f"{type(exc).__name__}: {exc}")
        result["error"] = traceback.format_exc()

    result["ok"] = bool(result["checks"]) and all(item["ok"] for item in result["checks"])
    _json(log_dir / "module_assembly_result.json", result)
    print(json.dumps({k: v for k, v in result.items() if k != "checks"}, ensure_ascii=False, indent=2))
    for item in result["checks"]:
        print(("OK  " if item["ok"] else "FAIL") + " " + item["name"] + " " +
              json.dumps(item["detail"], ensure_ascii=False))
    if not result["ok"]:
        print(f"MODULE ASSEMBLY FAILED: {sum(1 for c in result['checks'] if not c['ok'])} check(s)")
        return 2
    print(f"MODULE ASSEMBLY PASSED: {len(result['checks'])} checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
