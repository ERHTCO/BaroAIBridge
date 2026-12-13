#!/usr/bin/env python3
"""Validate the Phase 3.2 rollback regression without touching the editor.

Checks:
  * result pipeline is legacy (SubBlueprint -> compiler/compiler.py)
  * the generated body is a regular two-deck rectangle
  * every lamp payload carries LightComponent.IsOn=true
  * the listed floor equipment bottoms equal the owning hull bottom
  * Phase 5A module/schema/docs assets are still present
  * C# deployment files were not touched
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.architect_agent import ArchitectAgent, default_blueprint_agent  # noqa: E402
from compiler.item_packer import Placement  # noqa: E402
from compiler.wiring_router import apply_lamp_defaults  # noqa: E402
from tools.generate_sub import modular_mode  # noqa: E402

LOG = ROOT / "logs" / "rollback_phase3_2"
GAME = Path(r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma")
DLL = GAME / "LocalMods" / "BaroAIBridge" / "Windows" / "Client" / "BaroAIBridgeClient.dll"
APPROVAL = GAME / "Data" / "approvedassemblies.xml"
STATED_DLL_MD5 = "236BE4EB7F2BEE203A4DF26A736A2574"
FLOOR_PREFABS = {
    "engine",
    "reactor1",
    "oxygenerator",
    "navterminal",
    "periscope",
    "fabricator",
    "deconstructor",
    "coilgunloader",
    "divingsuitlocker",
    "pump",
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    result = json.loads((LOG / "attack_mk2_result.json").read_text(encoding="utf-8"))
    compiled = json.loads((LOG / "attack_mk2_compiled.json").read_text(encoding="utf-8"))
    payload = json.loads((LOG / "attack_mk2_payload.json").read_text(encoding="utf-8"))
    summary = compiled["summary"]
    layout = summary["layout"]
    checks: list[dict] = []

    def check(name: str, ok: bool, detail) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    check("defaultPipelineLegacy", result.get("pipeline") == "legacy", {"pipeline": result.get("pipeline"), "mode": result.get("mode")})
    check("defaultAgentBlueprint", isinstance(default_blueprint_agent({}, None, LOG, False), ArchitectAgent), {"factory": "default_blueprint_agent"})
    check(
        "explicitModularOnly",
        not modular_mode(SimpleNamespace(pipeline="legacy", preset=None, prompt="build a scout"))
        and not modular_mode(SimpleNamespace(pipeline="legacy", preset="modular_mk1", prompt=None))
        and modular_mode(SimpleNamespace(pipeline="modular", preset=None, prompt="build a scout")),
        {"promptUsesLegacy": True, "modularRequiresFlag": True},
    )

    # Regular rectangular body: exactly two decks, each deck fully tiled by
    # same-height contiguous hulls with a common top/bottom edge.
    deck_rows = {deck["name"]: deck for deck in layout["decks"]}
    hulls = payload["hulls"]
    rooms_by_deck = {deck["name"]: [] for deck in layout["decks"]}
    deck_by_room = {room["id"]: room["deck"] for room in layout["rooms"]}
    for hull in hulls:
        room_id = hull["id"]
        deck = deck_by_room.get(room_id)
        rooms_by_deck.setdefault(deck, []).append(hull)
    rect_errors = []
    for deck_name, deck_hulls in rooms_by_deck.items():
        if not deck_hulls:
            rect_errors.append(f"{deck_name}: no hulls")
            continue
        tops = {hull["rect"]["y"] for hull in deck_hulls}
        bottoms = {hull["rect"]["y"] - hull["rect"]["height"] for hull in deck_hulls}
        heights = {hull["rect"]["height"] for hull in deck_hulls}
        ordered = sorted(deck_hulls, key=lambda hull: hull["rect"]["x"])
        cursor = ordered[0]["rect"]["x"]
        for hull in ordered:
            if hull["rect"]["x"] != cursor:
                rect_errors.append(f"{deck_name}: gap/overlap at {hull['id']}")
            cursor += hull["rect"]["width"]
        expected = deck_rows.get(deck_name)
        if expected and (cursor != expected["right"] or ordered[0]["rect"]["x"] != expected["left"]):
            rect_errors.append(f"{deck_name}: span {ordered[0]['rect']['x']}..{cursor} != {expected['left']}..{expected['right']}")
        if len(tops) != 1 or len(bottoms) != 1 or len(heights) != 1:
            rect_errors.append(f"{deck_name}: non-uniform top/bottom/height {tops} {bottoms} {heights}")
    check("rectangularTwoDeckBody", not rect_errors, {"errors": rect_errors, "decks": {k: len(v) for k, v in rooms_by_deck.items()}})

    lamps = [item for item in payload["items"] if item["prefab"] == "lamp"]
    bad_lamps = [item["id"] for item in lamps if item.get("componentProperties", {}).get("LightComponent.IsOn") is not True]
    check("allLampsDefaultOn", bool(lamps) and not bad_lamps, {"lampCount": len(lamps), "badLamps": bad_lamps})
    probe = Placement(
        id="probe_lamp",
        prefab="lamp",
        room="probe",
        track="ceiling",
        x=0,
        y=0,
        width=32,
        height=48,
    )
    apply_lamp_defaults({"probe_lamp": probe})
    check(
        "wiringRouterLampInjection",
        probe.component_properties.get("LightComponent.IsOn") is True,
        {"componentProperties": probe.component_properties},
    )

    room_bottom = {room["id"]: room["bottom"] for room in layout["rooms"]}
    floor_checks = []
    for placement in summary["packing"]["placements"]:
        if placement["prefab"] not in FLOOR_PREFABS:
            continue
        actual = placement["y"] - placement["height"] / 2.0
        expected = room_bottom[placement["room"]]
        floor_checks.append(
            {
                "id": placement["id"],
                "prefab": placement["prefab"],
                "bottom": actual,
                "deck": expected,
                "delta": actual - expected,
            }
        )
    floor_bad = [row for row in floor_checks if abs(row["delta"]) > 1.0]
    present = {row["prefab"] for row in floor_checks}
    check("floorEquipmentOnDeck", not floor_bad and FLOOR_PREFABS <= present, {"checked": len(floor_checks), "bad": floor_bad, "missingPrefabs": sorted(FLOOR_PREFABS - present)})

    module_dir = ROOT / "modules"
    module_files = sorted(module_dir.glob("*.json"))
    catalog = json.loads((module_dir / "catalog.json").read_text(encoding="utf-8"))
    remora_files = sorted(module_dir.glob("remora_*.json"))
    preserved = sorted(
        str(path.relative_to(ROOT))
        for path in module_files
    )
    module_hashes = {str(path.relative_to(ROOT)): sha256(path) for path in module_files}
    asset_paths = [
        ROOT / "schemas" / "assembly_plan.schema.json",
        ROOT / "docs" / "modular_assembly_contract.md",
        ROOT / "compiler" / "module_extractor.py",
        ROOT / "compiler" / "module_assembler.py",
        ROOT / "tools" / "build_module_library.py",
    ]
    missing_assets = [str(path.relative_to(ROOT)) for path in asset_paths if not path.is_file()]
    check(
        "phase5aAssetsPreserved",
        len(catalog.get("modules", [])) == 19 and len(remora_files) == 10 and not missing_assets,
        {
            "moduleJsonCount": len(module_files),
            "catalogModuleCount": len(catalog.get("modules", [])),
            "remoraModuleCount": len(remora_files),
            "missing": missing_assets,
            "hashes": module_hashes,
        },
    )

    dll_md5 = hashlib.md5(DLL.read_bytes()).hexdigest().upper() if DLL.is_file() else None
    approval_hash = sha256(APPROVAL) if APPROVAL.is_file() else None
    check(
        "csharpDeploymentFilesPresent",
        DLL.is_file() and APPROVAL.is_file(),
        {
            "dll": str(DLL),
            "actualMd5": dll_md5,
            "statedMd5": STATED_DLL_MD5,
            "matchesStatedBaseline": dll_md5 == STATED_DLL_MD5,
            "approvalSha256": approval_hash,
        },
    )
    check(
        "csharpStatedHashMatches",
        dll_md5 == STATED_DLL_MD5,
        {
            "actualMd5": dll_md5,
            "statedMd5": STATED_DLL_MD5,
            "note": "No C# file was modified by this task; the deployed DLL in this environment is B8571..., not the 236BE4... stated in the task.",
        },
    )

    validation = {
        "ok": all(row["ok"] for row in checks),
        "checks": checks,
        "summary": {
            "pipeline": result.get("pipeline"),
            "hullCount": summary["hullCount"],
            "itemCount": summary["itemCount"],
            "wireCount": summary["wireCount"],
            "shipWidth": layout["shipWidth"],
            "shipHeight": layout["shipHeight"],
            "lampCount": len(lamps),
            "lampIsOn": summary["lighting"]["lampIsOn"],
            "floorPlacementCount": len(floor_checks),
        },
    }
    (LOG / "validation.json").write_text(json.dumps(validation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [
        "Phase 3.2 rollback validation",
        "=============================",
        f"ok={validation['ok']}",
    ]
    for row in checks:
        lines.append(f"{'PASS' if row['ok'] else 'FAIL'} {row['name']}: {json.dumps(row['detail'], ensure_ascii=False)}")
    (LOG / "validation.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(validation["summary"], ensure_ascii=False, indent=2))
    for row in checks:
        print(f"{'PASS' if row['ok'] else 'FAIL'} {row['name']}")
    return 0 if validation["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
