"""Phase 5C layer/shell closure test.

1. Full clear, then let the normal modular_mk1 CLI build the auto-shelled ship.
2. Add User_Decor entities through editor.build_batch.
3. Selectively clear AI_Core + AI_BasicShell only, rebuild the AI layers.
4. Verify the User_Decor entities are byte-for-byte unchanged and snapshot layers
   report all three layer groups correctly.

Run:
  python tools/test_phase5c_layers.py --log-dir logs/phase5c --wait-autosave 420
"""

from __future__ import annotations

import argparse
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
from compiler.module_assembler import assemble  # noqa: E402

AI_LAYERS = ["AI_Core", "AI_BasicShell"]


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _bridge_available(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def _layers(snapshot: dict) -> dict:
    return snapshot.get("layers") or {}


def _decor_rows(snapshot: dict) -> list[dict]:
    rows = [
        {
            "id": row.get("id"),
            "kind": row.get("kind"),
            "layer": row.get("layer"),
            "prefab": row.get("prefab"),
            "rect": row.get("rect"),
            "flippedX": row.get("flippedX"),
            "flippedY": row.get("flippedY"),
            "rotation": row.get("rotation"),
        }
        for row in snapshot.get("layerEntities") or []
        if row.get("layer") == "User_Decor"
    ]
    return sorted(rows, key=lambda row: (row.get("kind"), row.get("id")))


def _ai_counts(snapshot: dict) -> dict:
    layers = _layers(snapshot)
    return {
        key: sum(int((layers.get(layer) or {}).get(key, 0) or 0) for layer in AI_LAYERS)
        for key in ("hulls", "structures", "gaps", "items", "wires", "waypoints")
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log-dir", default=str(ROOT / "logs" / "phase5c"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47621)
    parser.add_argument("--wait-autosave", type=float, default=420.0)
    args = parser.parse_args()
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    if not _bridge_available(args.host, args.port):
        raise SystemExit(f"editor bridge not available at {args.host}:{args.port}")

    bridge = BridgeClient(host=args.host, port=args.port)
    bridge.clear_all()
    empty = bridge.get_snapshot()
    _write(log_dir / "preflight_empty_editor.json", empty)
    if any(int((empty.get("counts") or {}).get(key, -1)) != 0 for key in
           ("hulls", "structures", "gaps", "items", "wires", "waypoints")):
        raise SystemExit(f"editor not empty after full clear: {empty.get('counts')}")

    # Normal CLI path builds the auto-shelled AI layers and verifies autosave.
    cmd = [
        sys.executable, str(ROOT / "tools" / "generate_sub.py"),
        "--preset", "modular_mk1", "--log-dir", str(log_dir),
        "--host", args.host, "--port", str(args.port),
        "--wait-autosave", str(args.wait_autosave),
    ]
    run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
    (log_dir / "cli_stdout.log").write_text(run.stdout, encoding="utf-8")
    (log_dir / "cli_stderr.log").write_text(run.stderr, encoding="utf-8")
    if run.returncode != 0:
        print(run.stdout[-4000:])
        print(run.stderr[-2000:], file=sys.stderr)
        raise SystemExit(f"modular CLI build failed: {run.returncode}")

    plan = get_modular_preset("modular_mk1")
    payload, report = assemble(str(ROOT / "modules" / "assembly_plan_modular_mk1.json"), root=ROOT)
    _write(log_dir / "final_plan.json", plan)
    _write(log_dir / "final_payload.json", payload)
    _write(log_dir / "final_assembly_report.json", report.to_dict())
    initial = bridge.get_snapshot()
    _write(log_dir / "initial_snapshot.json", initial)
    initial_ai = _ai_counts(initial)
    expected = {key: len(payload[key]) for key in ("hulls", "structures", "gaps", "items", "wires", "waypoints")}
    if initial_ai != expected:
        raise SystemExit(f"initial AI layer counts mismatch: {initial_ai} != {expected}")
    shell_count = sum(1 for structure in payload["structures"] if structure.get("layer") == "AI_BasicShell")
    if shell_count <= 0:
        raise SystemExit("auto-shell produced no AI_BasicShell structures")

    # Add real editor decorations on the preserved layer.
    decor_payload = {
        "structures": [
            {
                "id": "decor_wall",
                "prefab": "ff_x_wall",
                "rect": {"x": 1200, "y": -80, "width": 256, "height": 32},
                "flippedX": False,
                "flippedY": False,
                "scale": 0.5,
                "layer": "User_Decor",
            }
        ],
        "items": [
            {
                "id": "decor_label",
                "prefab": "label",
                "position": {"x": 1300, "y": -40},
                "rotation": 23.5,
                "flippedX": True,
                "flippedY": False,
                "scale": 1.0,
                "layer": "User_Decor",
            }
        ],
        "wires": [],
        "waypoints": [],
        "gaps": [],
        "hulls": [],
    }
    _write(log_dir / "decor_payload.json", decor_payload)
    decor_build = bridge.build_batch(decor_payload)
    _write(log_dir / "decor_build.json", decor_build)
    before = bridge.get_snapshot()
    _write(log_dir / "decor_before_snapshot.json", before)
    before_rows = _decor_rows(before)
    if len(before_rows) != 2:
        raise SystemExit(f"expected 2 User_Decor entities, got {before_rows}")

    # Selective clear: only AI layers may disappear.
    clear = bridge.clear_all(layers=AI_LAYERS)
    _write(log_dir / "selective_clear_result.json", clear)
    after_clear = bridge.get_snapshot()
    _write(log_dir / "after_selective_clear_snapshot.json", after_clear)
    after_clear_ai = _ai_counts(after_clear)
    if any(after_clear_ai[key] != 0 for key in after_clear_ai):
        raise SystemExit(f"AI layers not cleared: {after_clear_ai}")
    if _decor_rows(after_clear) != before_rows:
        raise SystemExit("User_Decor changed during selective clear")

    # Rebuild AI layers; User_Decor must remain untouched.
    rebuild = bridge.build_batch(payload)
    _write(log_dir / "rebuild_build.json", rebuild)
    after = bridge.get_snapshot()
    _write(log_dir / "decor_after_snapshot.json", after)
    after_rows = _decor_rows(after)
    after_ai = _ai_counts(after)
    if after_rows != before_rows:
        raise SystemExit(f"User_Decor changed after rebuild:\nbefore={before_rows}\nafter={after_rows}")
    if after_ai != expected:
        raise SystemExit(f"rebuilt AI layer counts mismatch: {after_ai} != {expected}")

    shell_after = int((_layers(after).get("AI_BasicShell") or {}).get("structures", 0))
    if shell_after != shell_count:
        raise SystemExit(f"AI_BasicShell count changed: {shell_after} != {shell_count}")

    turret = next((item for item in payload["items"] if item.get("prefab") == "coilgun"), None)
    turret_snapshot = next(
        (row for row in (after.get("layerEntities") or [])
         if turret and row.get("kind") == "item" and row.get("prefab") == "coilgun"),
        None,
    )
    mirror_check = {
        "planMirrorModules": [m["instanceId"] for m in plan["modules"] if m.get("mirrorX")],
        "turretPayload": turret,
        "turretSnapshot": turret_snapshot,
        "ok": bool(turret and not turret.get("flippedX") and turret_snapshot
                  and abs(float(turret_snapshot.get("rotation")) - float(turret.get("rotation"))) <= 1e-4),
    }

    summary = {
        "ok": True,
        "phase": "5C",
        "initialAiCounts": initial_ai,
        "expectedCounts": expected,
        "autoShellStructures": shell_count,
        "decorBefore": before_rows,
        "decorAfter": after_rows,
        "decorPreserved": before_rows == after_rows,
        "aiAfterSelectiveClear": after_clear_ai,
        "aiAfterRebuild": after_ai,
        "snapshotLayers": _layers(after),
        "mirrorCheck": mirror_check,
        "selectiveClear": clear,
        "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _write(log_dir / "layer_preservation_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not mirror_check["ok"]:
        raise SystemExit("mirrored turret rotation did not survive C# item creation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
