"""Phase 5B-P0 negative geometry tests and modular_mk1 acceptance runner.

Run from the project root:
  python tools/test_phase5b_p0.py --log-dir logs/phase5b_p0

The four negative plans exercise externalDockOnly rejection, keel baseline,
bow/stern closure and mixed-hullStyle rejection. Then it compiles the valid
modular_mk1 plan, optionally preflights an empty editor canvas via clear_all and
runs the live generate_sub CLI with autosave verification.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.bridge_client import BridgeClient  # noqa: E402
from agent.presets import get_modular_preset  # noqa: E402
from compiler.module_assembler import AssemblyError, assemble  # noqa: E402

CSharp_DLL = Path(r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma\LocalMods\BaroAIBridge\Windows\Client\BaroAIBridgeClient.dll")
EXPECTED_CSharp_MD5 = "236BE4EB7F2BEE203A4DF26A736A2574"


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _plan_path(log_dir: Path, name: str, plan: dict) -> Path:
    path = log_dir / f"negative_{name}_plan.json"
    _write(path, plan)
    return path


def _remove_module(plan: dict, instance_id: str) -> None:
    plan["modules"] = [m for m in plan["modules"] if m["instanceId"] != instance_id]
    plan["connections"] = [
        c for c in plan.get("connections", [])
        if c["fromModule"] != instance_id and c["toModule"] != instance_id
    ]


def _expect_failure(name: str, plan: dict, expected_substring: str, log_dir: Path, results: list[dict]) -> None:
    path = _plan_path(log_dir, name, plan)
    try:
        assemble(str(path), root=ROOT)
    except AssemblyError as exc:
        message = str(exc)
        ok = expected_substring.lower() in message.lower()
        results.append(
            {
                "name": name,
                "ok": ok,
                "expected": expected_substring,
                "error": message,
                "plan": str(path),
            }
        )
        print(f"{'OK' if ok else 'FAIL'} negative/{name}: {message}")
        if not ok:
            raise SystemExit(f"negative test {name!r} raised wrong error: {message}")
        return
    results.append({"name": name, "ok": False, "expected": expected_substring, "error": "NO ERROR RAISED", "plan": str(path)})
    print(f"FAIL negative/{name}: no error raised")
    raise SystemExit(f"negative test {name!r} was accepted")


def _bridge_available(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log-dir", default=str(ROOT / "logs" / "phase5b_p0"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47621)
    parser.add_argument("--wait-autosave", type=float, default=420.0)
    parser.add_argument("--no-live", action="store_true", help="force compile-only")
    args = parser.parse_args()
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    valid = get_modular_preset("modular_mk1")
    results: list[dict] = []

    # 1) externalDockOnly port connection.
    bad = copy.deepcopy(valid)
    bad["connections"].append(
        {"fromModule": "airlock", "fromPort": "p_external_dock", "toModule": "gunnery", "toPort": "p_left"}
    )
    _expect_failure("external_dock", bad, "externalDockOnly", log_dir, results)

    # 2) midship below the keel baseline. Minimal explicit-origin plan keeps the
    #    test independent of connection origin solving.
    bad = {
        "schemaVersion": 1,
        "name": "Bad_Keel_Baseline",
        "allowMixedHullStyle": False,
        "modules": [
            {"instanceId": "keel", "module": "modules/remora_keel.json", "origin": {"x": 0, "y": 0}},
            {"instanceId": "reactor", "module": "modules/remora_reactor.json", "origin": {"x": 0, "y": -1000}},
        ],
        "connections": [],
        "netConnections": [],
    }
    _expect_failure("keel_baseline", bad, "keel", log_dir, results)

    # 3) missing bow closure.
    bad = copy.deepcopy(valid)
    _remove_module(bad, "bow")
    _expect_failure("missing_bow", bad, "bow", log_dir, results)

    # 4) mixed hull styles (Remora + Barsuk) with allowMixedHullStyle=false.
    bad = copy.deepcopy(valid)
    bad["modules"].append(
        {"instanceId": "mixed_style", "module": "modules/barsuk_reactor.json", "origin": {"x": 0, "y": 1000}}
    )
    _expect_failure("mixed_style", bad, "hullStyle", log_dir, results)

    # Valid plan must compile and carry geometry metadata.
    valid_path = log_dir / "modular_mk1_valid_plan.json"
    _write(valid_path, valid)
    payload, report = assemble(str(valid_path), root=ROOT)
    valid_ok = (
        report.ok
        and bool(report.geometryValidation)
        and len(report.geometryValidation.get("hullStyle", [])) == 1
        and not report.hullOverlaps
    )
    _write(log_dir / "valid_assembly_report.json", report.to_dict())
    _write(log_dir / "valid_payload.json", payload)
    print(f"{'OK' if valid_ok else 'FAIL'} valid plan: hulls={len(payload['hulls'])} style={report.geometryValidation.get('hullStyle')}")
    if not valid_ok:
        raise SystemExit("valid modular_mk1 plan failed")

    # Compile-only CLI (always).
    compile_cmd = [
        sys.executable, str(ROOT / "tools" / "generate_sub.py"),
        "--preset", "modular_mk1", "--compile-only", "--log-dir", str(log_dir),
    ]
    compile_run = subprocess.run(compile_cmd, cwd=ROOT, capture_output=True, text=True, timeout=300)
    (log_dir / "compile_only_stdout.log").write_text(compile_run.stdout, encoding="utf-8")
    (log_dir / "compile_only_stderr.log").write_text(compile_run.stderr, encoding="utf-8")
    if compile_run.returncode != 0:
        print(compile_run.stdout)
        print(compile_run.stderr, file=sys.stderr)
        raise SystemExit(f"compile-only failed: {compile_run.returncode}")

    live_ok = False
    live_reason = "editor bridge unavailable or --no-live"
    if not args.no_live and _bridge_available(args.host, args.port):
        # Explicit preflight: clear the editor and prove the canvas is empty before
        # the real build, avoiding overlaps with the default loaded submarine.
        bridge = BridgeClient(host=args.host, port=args.port)
        bridge.clear_all()
        empty_snapshot = bridge.get_snapshot()
        empty_counts = empty_snapshot.get("counts") or {}
        expected_zero = {key: 0 for key in ("hulls", "structures", "gaps", "items", "wires", "waypoints")}
        empty_ok = all(int(empty_counts.get(key, -1)) == 0 for key in expected_zero)
        _write(log_dir / "preflight_empty_editor.json", {"ok": empty_ok, "counts": empty_counts})
        if not empty_ok:
            raise SystemExit(f"editor canvas is not empty after clear_all: {empty_counts}")

        live_cmd = [
            sys.executable, str(ROOT / "tools" / "generate_sub.py"),
            "--preset", "modular_mk1", "--log-dir", str(log_dir),
            "--host", args.host, "--port", str(args.port),
            "--wait-autosave", str(args.wait_autosave),
        ]
        live_run = subprocess.run(live_cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
        (log_dir / "live_stdout.log").write_text(live_run.stdout, encoding="utf-8")
        (log_dir / "live_stderr.log").write_text(live_run.stderr, encoding="utf-8")
        live_ok = live_run.returncode == 0
        live_reason = "generate_sub live run" if live_ok else f"live run exited {live_run.returncode}"
        print(live_run.stdout[-3000:])
        if live_run.stderr:
            print(live_run.stderr[-1000:], file=sys.stderr)
        if not live_ok:
            raise SystemExit(f"live run failed: {live_run.returncode}")
    else:
        _write(log_dir / "live_skipped.json", {"reason": live_reason})

    md5 = hashlib.md5(CSharp_DLL.read_bytes()).hexdigest().upper() if CSharp_DLL.is_file() else None
    summary = {
        "phase": "5B-P0",
        "ok": True,
        "negativeTests": results,
        "negativePassed": sum(1 for item in results if item["ok"]),
        "negativeTotal": len(results),
        "validAssembly": {
            "hullCount": len(payload["hulls"]),
            "counts": {key: len(value) for key, value in payload.items()},
            "geometryValidation": report.geometryValidation,
        },
        "compileOnly": {"returnCode": compile_run.returncode, "ok": compile_run.returncode == 0},
        "live": {"attempted": bool(not args.no_live and _bridge_available(args.host, args.port)), "ok": live_ok, "reason": live_reason},
        "csharp": {"md5": md5, "expected": EXPECTED_CSharp_MD5, "unchanged": md5 == EXPECTED_CSharp_MD5},
        "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _write(log_dir / "negative_tests.json", results)
    _write(log_dir / "p0_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
