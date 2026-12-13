"""Phase 5C rework acceptance checks (static + live evidence).

Run after the live generate_sub/test_phase5c_layers run:
  python tools/test_phase5c_rework.py
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compiler.module_assembler import assemble  # noqa: E402

PLAN = ROOT / "modules" / "assembly_plan_modular_mk1.json"
LOG = ROOT / "logs" / "phase5c_rework"


def _rect(element: ET.Element) -> list[float]:
    return [float(v) for v in element.get("rect", "0,0,0,0").split(",")]


def _center(element: ET.Element) -> tuple[float, float]:
    r = _rect(element)
    return r[0] + r[2] / 2.0, r[1] - r[3] / 2.0


def main() -> int:
    payload, report = assemble(str(PLAN))
    d = report.to_dict()
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: object) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    check("doorGapAlignment", all(c["aligned"] for c in d["doorGapValidation"]["checks"]), d["doorGapValidation"])
    check("nonWhitelistItemsOutside", not d["hullContainment"]["outsideItems"], d["hullContainment"]["outsideItems"])
    check("waypointsOutside", not d["hullContainment"]["outsideWaypoints"], d["hullContainment"]["outsideWaypoints"])
    check("powerSinksReachable", not d["powerValidation"]["unreachable"], d["powerValidation"])
    check("crossModuleNetWires", d["netWires"] >= 6, {"netWires": d["netWires"]})
    check("autoShell", d["autoShellStructures"] > 0, {"autoShellStructures": d["autoShellStructures"], "equipmentOpenings": d["equipmentOpenings"]})
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    mirror_modules = [module["instanceId"] for module in plan["modules"] if module.get("mirrorX")]
    check("mirrorTilt", "gunnery" in mirror_modules, {"mirrorModules": mirror_modules})

    turret = next((item for item in payload["items"] if item["prefab"] == "coilgun"), None)
    check("officialTurretAngle", bool(turret and abs(float(turret["rotation"]) - (-21.10008)) < 1e-4),
          {"rotation": turret.get("rotation") if turret else None})
    expected_limits = [-185.44969, -13.29836]
    actual_limits = turret.get("turretRotationLimits") if turret else None
    check("officialTurretLimits", bool(actual_limits and all(abs(a - b) < 1e-4 for a, b in zip(actual_limits, expected_limits))),
          {"actual": actual_limits, "expected": expected_limits})

    snapshot_path = LOG / "decor_after_snapshot.json"
    if snapshot_path.is_file():
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        turret_row = next(
            (row for row in snapshot.get("layerEntities", [])
             if row.get("prefab") == "coilgun"),
            None,
        )
        check("snapshotTurretPosture", bool(
            turret_row
            and abs(float(turret_row.get("rotation")) - (-21.10008)) < 1e-4
            and turret_row.get("flippedX") is False
            and turret_row.get("turretBaseRotation") is not None
            and abs(float(turret_row.get("turretBaseRotation")) - (-21.10008)) < 1e-4
        ), turret_row)

    autosave_path = LOG / "autosave_modular_mk1_extracted.xml"
    if autosave_path.is_file():
        xml = ET.fromstring(autosave_path.read_text(encoding="utf-8"))
        doors = [i for i in xml.findall("Item") if i.get("identifier") in
                 ("door", "doorwbuttons", "windoweddoor", "windoweddoorwbuttons", "hatch", "hatchwbuttons")]
        gaps = xml.findall("Gap")
        mismatches = []
        for door in doors:
            dc = _center(door)
            best = min(gaps, key=lambda gap: abs(_center(gap)[0] - dc[0]) + abs(_center(gap)[1] - dc[1]))
            gc = _center(best)
            if abs(gc[0] - dc[0]) > 24 or abs(gc[1] - dc[1]) > 12:
                mismatches.append((door.get("ID"), dc, best.get("ID"), gc))
        check("autosaveDoorGap", not mismatches, {"doors": len(doors), "mismatches": mismatches})

        hulls = [_rect(h) for h in xml.findall("Hull")]
        outside_waypoints = []
        for waypoint in xml.findall("WayPoint"):
            x, y = float(waypoint.get("x")), float(waypoint.get("y"))
            if not any(r[0] <= x <= r[0] + r[2] and r[1] - r[3] <= y <= r[1] for r in hulls):
                outside_waypoints.append(waypoint.get("ID"))
        check("autosaveWaypointsInsideHulls", not outside_waypoints, outside_waypoints)

        check("autosaveCrossModuleWires", sum(1 for i in xml.findall("Item") if i.find("Wire") is not None) >= 2,
              {"wireItems": sum(1 for i in xml.findall("Item") if i.find("Wire") is not None)})
        check("autosaveTurretSupport", all(
            any(i.get("identifier") == prefab for i in xml.findall("Item"))
            for prefab in ("coilgun", "coilgunloader", "supercapacitor")
        ), {"supportSet": True})

    result = {
        "ok": all(c["ok"] for c in checks),
        "checks": checks,
        "payloadCounts": {key: len(value) for key, value in payload.items()},
        "assemblyReport": d,
    }
    (LOG / "rework_validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
