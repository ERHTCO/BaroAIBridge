"""Build the Phase 4 official room modules and modular assembly plan.

Rooms are sliced from Barsuk.sub by Hull ID, then annotated with explicit
passagePort/netPort metadata. The assembly plan connects:
  reactor --door-- gunnery --door-- command
                         \\--hatch-- ballast

Run:
  python tools/build_phase4_modules.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compiler.module_extractor import extract_module, write_module  # noqa: E402

GAME = Path(r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma")
Barsuk = GAME / "Content" / "Submarines" / "Barsuk.sub"
MODULES = ROOT / "modules"

ROOM_IDS = {
    "barsuk_reactor": ["36", "61"],
    "barsuk_gunnery": ["39"],
    "barsuk_command": ["40"],
    "barsuk_ballast": ["41"],
}


def _find_structure_ids(module: dict, normal: str, anchor: dict, half_span: float) -> list[str]:
    ids: list[str] = []
    ax, ay = anchor["x"], anchor["y"]
    for structure in module["structures"]:
        rect = structure["rect"]
        cx = rect["x"] + rect["width"] / 2.0
        cy = rect["y"] + rect["height"] / 2.0
        if normal == "left":
            if cx <= ax + 48 and abs(cy - ay) <= half_span + 160:
                ids.append(structure["id"])
        elif normal == "right":
            if cx >= ax - 48 and abs(cy - ay) <= half_span + 160:
                ids.append(structure["id"])
        elif normal == "up":
            if cy >= ay - 48 and abs(cx - ax) <= half_span + 160:
                ids.append(structure["id"])
        elif normal == "down":
            if cy <= ay + 48 and abs(cx - ax) <= half_span + 160:
                ids.append(structure["id"])
    return ids


def _port(
    module: dict,
    port_id: str,
    kind: str,
    anchor: dict,
    normal: str,
    width: int,
    door_id: str | None,
    gap_id: str | None,
    remove_ids: list[str] | None = None,
    when_sealed: dict | None = None,
) -> dict:
    return {
        "id": port_id,
        "kind": kind,
        "anchor": anchor,
        "normal": normal,
        "width": width,
        "gapId": gap_id,
        "doorId": door_id,
        "ladderItemId": None,
        "whenConnected": {
            "keepWallOn": "from",
            "removeIds": remove_ids or [],
        },
        "whenSealed": when_sealed or {"removeIds": [], "addWalls": []},
    }


def _net_port(port_id: str, item_id: str, connection: str, route: list[dict], exit_point: dict) -> dict:
    return {
        "id": port_id,
        "pins": [
            {
                "itemId": item_id,
                "connection": connection,
                "route": route,
                "exit": exit_point,
            }
        ],
    }


def main() -> int:
    MODULES.mkdir(parents=True, exist_ok=True)
    extracted: dict[str, dict] = {}
    for module_id, hull_ids in ROOM_IDS.items():
        module = extract_module(Barsuk, hull_ids=hull_ids, module_id=module_id, name=module_id)
        extracted[module_id] = module

    reactor = extracted["barsuk_reactor"]
    gunnery = extracted["barsuk_gunnery"]
    command = extracted["barsuk_command"]
    ballast = extracted["barsuk_ballast"]

    # ---- Reactor room: right door to gunnery, left door sealed when unused.
    reactor["passagePorts"] = [
        _port(
            reactor, "p_reactor_right", "door", {"x": 760, "y": 328}, "right", 208,
            "i136", "g139",
        ),
        _port(
            reactor, "p_reactor_left_sealed", "door", {"x": 8, "y": 328}, "left", 208,
            "i178", "g181",
            when_sealed={
                "removeIds": ["i178", "g181"],
                "addWalls": [
                    {"prefab": "ff_y_wall", "rect": {"x": 0, "y": 224, "width": 16, "height": 208}}
                ],
            },
        ),
    ]
    # ---- Gunnery room: left/right doors, floor hatch down to ballast.
    gunnery_remove_left = ["i136", "g139"] + _find_structure_ids(
        gunnery, "left", {"x": 8, "y": 72}, 104
    )
    gunnery_remove_bottom = _find_structure_ids(
        gunnery, "down", {"x": 176, "y": 16}, 64
    )
    gunnery["passagePorts"] = [
        _port(
            gunnery, "p_gunnery_left", "door", {"x": 8, "y": 72}, "left", 208,
            "i136", "g139", remove_ids=gunnery_remove_left,
        ),
        _port(
            gunnery, "p_gunnery_right", "door", {"x": 904, "y": 72}, "right", 208,
            "i148", "g151",
        ),
        _port(
            gunnery, "p_gunnery_bottom", "hatch", {"x": 176, "y": 16}, "down", 128,
            "i156", "g159", remove_ids=gunnery_remove_bottom,
        ),
    ]
    # ---- Command room: left door from gunnery.
    command_remove = ["i148", "g151"] + _find_structure_ids(
        command, "left", {"x": 24, "y": 88}, 104
    )
    command["passagePorts"] = [
        _port(
            command, "p_command_left", "door", {"x": 24, "y": 88}, "left", 208,
            "i148", "g151", remove_ids=command_remove,
        )
    ]
    # ---- Ballast room: top port receives the gunnery floor hatch. There is no
    # door on this side, so the to-side top wall is removed by the connection.
    ballast_remove_top = _find_structure_ids(
        ballast, "up", {"x": 224, "y": 240}, 64
    )
    ballast["passagePorts"] = [
        _port(
            ballast, "p_ballast_top", "hatch", {"x": 224, "y": 240}, "up", 128,
            None, None, remove_ids=ballast_remove_top,
        )
    ]

    # ---- netPorts: reactor power distributions into gunnery and command.
    reactor["netPorts"] = list(reactor.get("netPorts", [])) + [
        _net_port(
            "net_reactor_gunnery_power", "i52", "power",
            [{"x": 324, "y": 239}], {"x": 760, "y": 328},
        ),
        _net_port(
            "net_reactor_command_power", "i52", "power",
            [{"x": 324, "y": 239}], {"x": 760, "y": 328},
        ),
    ]
    gunnery["netPorts"] = list(gunnery.get("netPorts", [])) + [
        _net_port(
            "net_gunnery_power_in", "i74", "power",
            [{"x": 418, "y": 67}], {"x": 8, "y": 72},
        ),
    ]
    command["netPorts"] = list(command.get("netPorts", [])) + [
        _net_port(
            "net_command_power_in", "i6", "power_in",
            [{"x": 433, "y": 46}], {"x": 24, "y": 88},
        ),
    ]
    # Ballast carries an unconnected standby power inlet; no net connection is
    # made in this first assembly, which exercises netPort metadata validation.
    ballast["netPorts"] = list(ballast.get("netPorts", [])) + [
        _net_port(
            "net_ballast_standby", "i19", "power",
            [{"x": 139, "y": 239}], {"x": 224, "y": 240},
        ),
    ]

    for module_id, module in extracted.items():
        module["name"] = {
            "barsuk_reactor": "Official Barsuk Reactor/Power Room",
            "barsuk_gunnery": "Official Barsuk Gunnery/Weapon Room",
            "barsuk_command": "Official Barsuk Command Room",
            "barsuk_ballast": "Official Barsuk Ballast Room",
        }[module_id]
        module["metadata"] = {
            "sourceSubmarine": "Barsuk.sub",
            "moduleKind": module_id.removeprefix("barsuk_"),
            "assemblyRole": {
                "barsuk_reactor": "power",
                "barsuk_gunnery": "weapon",
                "barsuk_command": "command",
                "barsuk_ballast": "ballast",
            }[module_id],
        }
        write_module(module, MODULES / f"{module_id}.json")

    plan = {
        "schemaVersion": 1,
        "name": "Barsuk_Modular_4Room",
        "modules": [
            {"instanceId": "reactor", "module": "modules/barsuk_reactor.json", "origin": {"x": 0, "y": 0}},
            {"instanceId": "gunnery", "module": "modules/barsuk_gunnery.json"},
            {"instanceId": "command", "module": "modules/barsuk_command.json"},
            {"instanceId": "ballast", "module": "modules/barsuk_ballast.json"},
        ],
        "connections": [
            {
                "fromModule": "reactor", "fromPort": "p_reactor_right",
                "toModule": "gunnery", "toPort": "p_gunnery_left",
            },
            {
                "fromModule": "gunnery", "fromPort": "p_gunnery_right",
                "toModule": "command", "toPort": "p_command_left",
            },
            {
                "fromModule": "gunnery", "fromPort": "p_gunnery_bottom",
                "toModule": "ballast", "toPort": "p_ballast_top",
            },
        ],
        "netConnections": [
            {
                "fromModule": "reactor", "fromPort": "net_reactor_command_power",
                "toModule": "command", "toPort": "net_command_power_in",
                "fromPin": "i52", "toPin": "i6",
            },
        ],
    }
    (MODULES / "assembly_plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for module_id, module in extracted.items():
        print(
            f"{module_id}: hulls={len(module['hulls'])} structures={len(module['structures'])} "
            f"items={len(module['items'])} gaps={len(module['gaps'])} wires={len(module['wires'])} "
            f"waypoints={len(module['waypoints'])} ports={len(module['passagePorts'])} "
            f"netPorts={len(module['netPorts'])}"
        )
    print("wrote modules/assembly_plan.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
