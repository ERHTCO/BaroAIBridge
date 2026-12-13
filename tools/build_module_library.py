"""Build the Phase 5A/5B official module library and compact retrieval catalog.

All room geometry is sliced from official .sub files with module_extractor.py.
This builder adds only metadata (hullStyle / placementZone), deterministic
synthetic boundary ports, the compact catalog and the modular_mk1 plan.

Run:
  python tools/build_module_library.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compiler.module_extractor import extract_module, load_sub_root, write_module  # noqa: E402

GAME = Path(r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma")
MODULES = ROOT / "modules"
Barsuk = GAME / "Content" / "Submarines" / "Barsuk.sub"
Dugong = GAME / "Content" / "Submarines" / "Dugong.sub"
Remora = GAME / "Content" / "Submarines" / "Remora.sub"

SIDE_PORT_WIDTH = 128
HATCH_WIDTH = 128
EXCLUDED_LOOSE_ITEMS: dict[str, set[str]] = {}


def _structures_near(module: dict, normal: str, anchor: dict, half_span: float) -> list[str]:
    result: list[str] = []
    ax, ay = anchor["x"], anchor["y"]
    for structure in module["structures"]:
        rect = structure["rect"]
        cx = rect["x"] + rect["width"] / 2.0
        cy = rect["y"] - rect["height"] / 2.0
        if normal == "left":
            hit = cx <= ax + 48 and abs(cy - ay) <= half_span + 160
        elif normal == "right":
            hit = cx >= ax - 48 and abs(cy - ay) <= half_span + 160
        elif normal == "up":
            hit = cy >= ay - 48 and abs(cx - ax) <= half_span + 160
        else:
            hit = cy <= ay + 48 and abs(cx - ax) <= half_span + 160
        if hit:
            result.append(structure["id"])
    return result


def _port(
    pid: str,
    kind: str,
    side: str,
    anchor: dict,
    width: int,
    *,
    door_id: str | None = None,
    gap_id: str | None = None,
    remove_ids: list[str] | None = None,
    external_dock_only: bool = False,
) -> dict:
    return {
        "id": pid,
        "kind": kind,
        "anchor": anchor,
        "normal": side,
        "width": width,
        "gapId": gap_id,
        "doorId": door_id,
        "ladderItemId": None,
        "externalDockOnly": bool(external_dock_only),
        "whenConnected": {"keepWallOn": "from", "removeIds": remove_ids or []},
        "whenSealed": {"removeIds": [], "addWalls": []},
    }


def _module(
    sub: Path,
    hull_ids: list[str],
    module_id: str,
    *,
    hull_style: str,
    placement_zone: str,
    role: str,
    name: str,
) -> dict:
    module = extract_module(sub, hull_ids=hull_ids, module_id=module_id, name=name)
    module["hullStyle"] = hull_style
    module["placementZone"] = placement_zone
    module["metadata"] = dict(module.get("metadata") or {})
    module["metadata"].update(
        {
            "sourceSubmarine": sub.name,
            "assemblyRole": role,
            "hullStyle": hull_style,
            "placementZone": placement_zone,
            "hullIds": hull_ids,
        }
    )
    return module


def _hull_rect(module: dict) -> dict:
    if not module.get("hulls"):
        raise ValueError(f"module {module.get('moduleId')} has no hull")
    return module["hulls"][0]["rect"]


def _side_ports(
    module: dict,
    *,
    left: bool = True,
    right: bool = True,
    external_port: bool = False,
    keel_bottom: bool = False,
) -> list[dict]:
    hull = _hull_rect(module)
    y = hull["y"] - hull["height"] + 64
    left_anchor = {"x": hull["x"], "y": y}
    right_anchor = {"x": hull["x"] + hull["width"], "y": y}
    ports: list[dict] = []
    if left:
        ports.append(
            _port(
                "p_left", "door", "left", left_anchor, SIDE_PORT_WIDTH,
                remove_ids=_structures_near(module, "left", left_anchor, 104),
            )
        )
    if right:
        ports.append(
            _port(
                "p_right", "door", "right", right_anchor, SIDE_PORT_WIDTH,
                remove_ids=_structures_near(module, "right", right_anchor, 104),
            )
        )
    if external_port:
        bottom = {"x": hull["x"] + hull["width"] / 2.0, "y": hull["y"] - hull["height"]}
        ports.append(
            _port(
                "p_external_dock", "hatch", "down", bottom, HATCH_WIDTH,
                external_dock_only=True,
            )
        )
    if keel_bottom:
        bottom = {"x": hull["x"] + hull["width"] / 2.0, "y": hull["y"] - hull["height"]}
        ports.append(
            _port(
                "p_keel_bottom", "hatch", "down", bottom, HATCH_WIDTH,
                remove_ids=_structures_near(module, "down", bottom, 64),
            )
        )
    return ports


def _keel_top_port(module: dict) -> dict:
    hull = _hull_rect(module)
    top = {"x": hull["x"] + hull["width"] / 2.0, "y": hull["y"]}
    return _port(
        "p_top", "hatch", "up", top, HATCH_WIDTH,
        remove_ids=_structures_near(module, "up", top, 64),
    )


def _extract_official_turret_group(
    root, engine_module: dict, source_hull_id: str = "27"
) -> tuple[list[dict], list[dict], str]:
    """Extract the real official coilgun + linked loader + powered capacitor.

    The source relationship is read from Remora.sub:
      coilgun.linked -> loader
      coilgun.ConnectionPanel.power_in -> Wire -> supercapacitor.power_out

    Positions are translated as one rigid group so every official relative
    offset between coilgun, loader, capacitor and the power cable is preserved.
    """
    import xml.etree.ElementTree as ET

    source_items = {item.get("ID"): item for item in root.findall("Item")}
    hull = next(h for h in root.findall("Hull") if h.get("ID") == source_hull_id)

    def rect_of(element) -> dict[str, int]:
        values = [int(float(v)) for v in (element.get("rect") or "0,0,0,0").split(",")]
        return {"x": values[0], "y": values[1], "width": values[2], "height": values[3]}

    coilgun = next(
        item for item in root.findall("Item")
        if item.get("identifier") == "coilgun"
    )
    coilgun_id = coilgun.get("ID")
    loader_id = coilgun.get("linked")
    if not loader_id or loader_id not in source_items:
        raise RuntimeError("official coilgun has no linked loader")

    # Find the wire rooted at coilgun.power_in and its other endpoint.
    power_wire_id = None
    coil_panel = coilgun.find("ConnectionPanel")
    if coil_panel is not None:
        for connection in coil_panel:
            if connection.tag == "input" and connection.get("name") == "power_in":
                links = connection.findall("link")
                if links:
                    power_wire_id = links[0].get("w")
    if not power_wire_id:
        raise RuntimeError("official coilgun power_in has no wire")

    endpoints: list[tuple[str, ET.Element]] = []
    for item in root.findall("Item"):
        panel = item.find("ConnectionPanel")
        if panel is None:
            continue
        for connection in panel:
            for link in connection.findall("link"):
                if link.get("w") == power_wire_id:
                    endpoints.append((item.get("ID"), connection))
    capacitor_id = next(
        item_id for item_id, _ in endpoints
        if source_items[item_id].get("identifier") == "supercapacitor"
    )
    if capacitor_id is None:
        raise RuntimeError("coilgun power wire has no supercapacitor endpoint")

    group_ids = [coilgun_id, loader_id, capacitor_id]
    source_rects = {item_id: rect_of(source_items[item_id]) for item_id in group_ids}
    hull_rect = rect_of(hull)
    generated_hull = _hull_rect(engine_module)
    target_x = generated_hull["x"] + (source_rects[coilgun_id]["x"] - hull_rect["x"])
    target_y = generated_hull["y"] + (source_rects[coilgun_id]["y"] - hull_rect["y"])
    dx = target_x - source_rects[coilgun_id]["x"]
    dy = target_y - source_rects[coilgun_id]["y"]

    group_items: list[dict] = []
    for item_id in group_ids:
        source = source_items[item_id]
        rect = source_rects[item_id]
        linked_to = []
        if source.get("linked") in group_ids:
            linked_to.append("i" + source.get("linked"))
        entry = {
            "id": "i" + item_id,
            "prefab": source.get("identifier"),
            "sourceRect": {
                "x": rect["x"] + dx,
                "y": rect["y"] + dy,
                "width": rect["width"],
                "height": rect["height"],
            },
            "position": {
                "x": rect["x"] + dx + rect["width"] / 2.0,
                "y": rect["y"] + dy - rect["height"] / 2.0,
            },
            "rotation": float(source.get("Rotation") or 0.0),
            "flippedX": False,
            "flippedY": False,
            "scale": float(source.get("Scale") or 1.0),
            "linkedTo": linked_to,
        }
        if source.get("identifier") == "coilgun":
            turret = source.find("Turret")
            if turret is not None:
                limits = [float(v) for v in (turret.get("RotationLimits") or "").split(",") if v]
                if len(limits) == 2:
                    entry["turretRotationLimits"] = limits
            entry["isTurret"] = True
        light = source.find("LightComponent")
        if light is not None:
            entry["componentProperties"] = {
                "LightComponent.IsOn": (light.get("IsOn") or "False").lower() == "true"
            }
        group_items.append(entry)

    wire_root = next(
        item for item in root.findall("Item")
        if item.get("ID") == power_wire_id and item.find("Wire") is not None
    )
    wire_element = wire_root.find("Wire")
    node_values = [float(v) for v in (wire_element.get("nodes") or "").split(";") if v]
    nodes = [
        {"x": node_values[i] + dx, "y": node_values[i + 1] + dy}
        for i in range(0, len(node_values) - 1, 2)
    ]
    wire_from = next(item_id for item_id, connection in endpoints
                     if connection.tag == "output")
    wire_to = next(item_id for item_id, connection in endpoints
                   if connection.tag == "input")
    group_wires = [
        {
            "id": "turret_official_power",
            "prefab": "wire",
            "from": {"itemId": "i" + wire_from, "connection": "power_out"},
            "to": {"itemId": "i" + wire_to, "connection": "power_in"},
            "nodes": nodes,
        }
    ]
    return group_items, group_wires, "i" + capacitor_id


def _compat(kind: str, side: str, width: int) -> list[str]:
    return [
        f"{kind}:{side}:{width}",
        f"{kind}:{width}",
        "passage:" + ("vertical" if side in ("left", "right") else "horizontal"),
    ]


def _catalog_entry(module: dict, role: str, notes: str) -> dict:
    ports = [
        {
            "id": port["id"],
            "kind": port["kind"],
            "side": port["normal"],
            "width": port["width"],
            "externalDockOnly": bool(port.get("externalDockOnly", False)),
            "tags": _compat(port["kind"], port["normal"], port["width"]),
        }
        for port in module.get("passagePorts", [])
    ]
    net_ports = [
        {
            "id": port["id"],
            "pinCount": len(port.get("pins", [])),
            "tags": sorted(
                {
                    f"net:{pin.get('connection')}"
                    for pin in port.get("pins", [])
                    if pin.get("connection")
                }
            ),
        }
        for port in module.get("netPorts", [])
    ]
    return {
        "id": module["moduleId"],
        "name": module.get("name", module["moduleId"]),
        "roles": [role],
        "hullStyle": module.get("hullStyle"),
        "placementZone": module.get("placementZone"),
        "source": module.get("metadata", {}).get("sourceSubmarine"),
        "size": module["bounds"],
        "hullCount": len(module.get("hulls", [])),
        "portCount": len(ports),
        "ports": ports,
        "netPortCount": len(net_ports),
        "netPorts": net_ports,
        "summary": notes,
    }


CATALOG_TAGS = {
    "barsuk_reactor": ["reactor", "power", "electrical"],
    "barsuk_gunnery": ["weapon", "turret", "loader", "periscope"],
    "barsuk_command": ["command", "bridge", "navigation"],
    "barsuk_ballast": ["ballast", "pump", "logic"],
    "barsuk_stern_cap": ["stern", "armor", "end-cap"],
    "dugong_airlock": ["airlock", "divingsuit", "docking"],
    "dugong_medbay": ["medical", "medbay"],
    "dugong_engine": ["engine", "propulsion", "stern"],
    "dugong_bow_cap": ["bow", "armor", "ballast-space"],
    "remora_production": ["production", "fabricator", "deconstructor", "medical"],
    "remora_stern_cap": ["stern", "armor", "end-cap", "propulsion-cap"],
    "remora_engine": ["engine", "propulsion", "stern"],
    "remora_reactor": ["reactor", "power", "midship"],
    "remora_gunnery": ["weapon", "loader", "periscope"],
    "remora_turret": ["weapon", "turret", "coilgun"],
    "remora_command": ["command", "navigation"],
    "remora_airlock": ["airlock", "external-dock"],
    "remora_keel": ["keel", "ballast", "pump-space"],
    "remora_bow_cap": ["bow", "armor", "end-cap", "sonar-space"],
    "remora_medbay": ["medical", "medbay"],
}


EXISTING_META = {
    "barsuk_reactor": ("reactor", "barsuk", "midship", "Official Barsuk reactor/power room"),
    "barsuk_gunnery": ("weapon", "barsuk", "midship", "Official Barsuk gunnery room"),
    "barsuk_command": ("command", "barsuk", "midship", "Official Barsuk command room"),
    "barsuk_ballast": ("ballast", "barsuk", "keel", "Official Barsuk ballast room"),
    "barsuk_stern_cap": ("stern", "barsuk", "stern", "Official Barsuk stowage stern cap"),
    "dugong_airlock": ("airlock", "dugong", "midship", "Official Dugong airlock"),
    "dugong_medbay": ("production_medical", "dugong", "midship", "Official Dugong medbay"),
    "dugong_engine": ("engine", "dugong", "stern", "Official Dugong engine room"),
    "dugong_bow_cap": ("bow", "dugong", "bow", "Official Dugong ballast bow cap"),
}


def main() -> int:
    MODULES.mkdir(parents=True, exist_ok=True)
    modules: dict[str, dict] = {}
    roles: dict[str, str] = {}
    notes: dict[str, str] = {}

    # Keep the validated Barsuk/Dugong modules as alternative catalog entries.
    for module_id, (role, style, zone, note) in EXISTING_META.items():
        path = MODULES / f"{module_id}.json"
        if not path.is_file():
            raise SystemExit(f"missing module {path}; run tools/build_phase4_modules.py first")
        module = json.loads(path.read_text(encoding="utf-8"))
        module["hullStyle"] = style
        module["placementZone"] = zone
        module["metadata"] = dict(module.get("metadata") or {})
        module["metadata"].update({"hullStyle": style, "placementZone": zone, "assemblyRole": role})
        module.setdefault("passagePorts", [])
        for port in module["passagePorts"]:
            port.setdefault("externalDockOnly", False)
        modules[module_id] = module
        roles[module_id] = role
        notes[module_id] = note

    # mark the existing Dugong airlock's top hatch as an external dock
    dugong_airlock = modules["dugong_airlock"]
    for port in dugong_airlock.get("passagePorts", []):
        if port["id"] == "p_airlock_top":
            port["externalDockOnly"] = True

    # A single complete Remora set supplies all P0 functional rooms.
    remora_specs = [
        ("remora_stern_cap", ["924"], "stern", "stern", "stern", "Remora stern propulsion cap"),
        ("remora_engine", ["27"], "engine", "stern", "engine", "Remora engine/reactor room"),
        ("remora_reactor", ["21"], "reactor", "midship", "electrical", "Remora electrical/power room"),
        ("remora_gunnery", ["23"], "weapon", "midship", "weapon", "Remora gunnery compartment"),
        ("remora_command", ["126"], "command", "midship", "command", "Remora command room"),
        ("remora_airlock", ["832"], "airlock", "midship", "airlock", "Remora airlock"),
        ("remora_production", ["190"], "production_medical", "midship", "production", "Remora fabricator/deconstructor production room"),
        ("remora_bow_cap", ["938"], "bow", "bow", "bow", "Remora armored bow cap"),
        ("remora_keel", ["881"], "ballast_keel", "keel", "keel", "Remora keel ballast tank"),
        ("remora_medbay", ["29"], "medical", "midship", "medical", "Remora medbay"),
    ]
    for module_id, hulls, role, zone, _kind, name in remora_specs:
        modules[module_id] = _module(
            Remora, hulls, module_id,
            hull_style="remora", placement_zone=zone, role=role, name=name,
        )
        roles[module_id] = role
        notes[module_id] = name

    # Remora set synthetic boundary ports.
    modules["remora_stern_cap"]["passagePorts"] = _side_ports(
        modules["remora_stern_cap"], left=False
    )
    modules["remora_engine"]["passagePorts"] = _side_ports(modules["remora_engine"])
    modules["remora_reactor"]["passagePorts"] = _side_ports(modules["remora_reactor"])
    modules["remora_gunnery"]["passagePorts"] = _side_ports(
        modules["remora_gunnery"], keel_bottom=True
    )
    modules["remora_command"]["passagePorts"] = _side_ports(modules["remora_command"])
    modules["remora_airlock"]["passagePorts"] = _side_ports(
        modules["remora_airlock"], external_port=True
    )
    modules["remora_production"]["passagePorts"] = _side_ports(modules["remora_production"])
    modules["remora_bow_cap"]["passagePorts"] = _side_ports(
        modules["remora_bow_cap"], right=False
    )
    modules["remora_keel"]["passagePorts"] = [_keel_top_port(modules["remora_keel"])]
    modules["remora_medbay"]["passagePorts"] = _side_ports(modules["remora_medbay"])

    # Read the real turret system from official Remora.sub instead of writing
    # item IDs or a cross-module linkedTo by hand.
    engine = modules["remora_engine"]
    engine_hull = _hull_rect(engine)
    remora_root = load_sub_root(Remora)
    group_items, group_wires, capacitor_local_id = _extract_official_turret_group(
        remora_root, engine
    )
    group_ids = {item["id"] for item in group_items}
    engine["items"] = [item for item in engine["items"] if item["id"] not in group_ids]
    engine["items"].extend(group_items)
    engine["wires"].extend(group_wires)
    coilgun_local_id = next(item["id"] for item in group_items if item.get("isTurret"))
    coilgun_rect = next(item["sourceRect"] for item in group_items if item.get("isTurret"))
    coilgun_top = coilgun_rect["y"]

    # Capacitor power_in is the only grid feed; coilgun power_in is already
    # wired to that capacitor by the extracted official wire. Expose the
    # capacitor input as a net port so the plan connects it to the reactor-fed
    # electrical grid, not directly to a battery.
    capacitor_item = next(
        item for item in group_items if item["id"] == capacitor_local_id
    )
    engine.setdefault("netPorts", []).append(
        {
            "id": "net_turret_grid",
            "pins": [
                {
                    "itemId": capacitor_local_id,
                    "connection": "power_in",
                    "route": [capacitor_item["position"]],
                    "exit": capacitor_item["position"],
                    "sourceWireId": "support_turret_grid",
                }
            ],
        }
    )

    # Remove the four unused room items and their cables from gunnery:
    # i469/i364 now belong to the official turret group, while i390/i403 are
    # components of the separate doublecoilgun (ID 1202), not this coilgun.
    gunnery = modules["remora_gunnery"]
    unused_gunnery_ids = {"i469", "i364", "i403", "i390"}
    gunnery["items"] = [
        item for item in gunnery["items"] if item["id"] not in unused_gunnery_ids
    ]
    gunnery["wires"] = [
        wire for wire in gunnery.get("wires", [])
        if wire["from"]["itemId"] not in unused_gunnery_ids
        and wire["to"]["itemId"] not in unused_gunnery_ids
    ]
    for item in gunnery["items"]:
        if item.get("linkedTo"):
            item["linkedTo"] = [
                target for target in item["linkedTo"]
                if target not in unused_gunnery_ids
            ]
    for net_port in gunnery.get("netPorts", []):
        net_port["pins"] = [
            pin for pin in net_port.get("pins", [])
            if pin.get("itemId") not in unused_gunnery_ids
        ]

    # The remaining gunnery lights/relay now get a real grid feed through the
    # room's own relay i1359 instead of a deleted supercapacitor.
    relay_item = next(
        (item for item in gunnery["items"] if item["id"] == "i1359"), None
    )
    if relay_item is not None:
        for net_port in gunnery.get("netPorts", []):
            if net_port.get("id") == "net_cross_right":
                net_port["pins"].append(
                    {
                        "itemId": "i1359",
                        "connection": "power_in",
                        "route": [relay_item["position"]],
                        "exit": {
                            "x": relay_item["position"]["x"],
                            "y": relay_item["position"]["y"],
                        },
                        "sourceWireId": "support_power_gun_relay_grid",
                    }
                )
    mount_bottom = engine_hull["y"] + 32
    mount_height = coilgun_top - 128 - mount_bottom
    if mount_height > 0:
        engine["structures"].extend(
            [
                {
                    "id": "turret_mount_l",
                    "prefab": "ff_y_wall",
                    "rect": {
                        "x": coilgun_rect["x"],
                        "y": coilgun_top - 128,
                        "width": 32,
                        "height": mount_height,
                    },
                    "flippedX": False,
                    "flippedY": False,
                    "rotation": 0.0,
                    "scale": 0.5,
                },
                {
                    "id": "turret_mount_r",
                    "prefab": "ff_y_wall",
                    "rect": {
                        "x": coilgun_rect["x"] + 96,
                        "y": coilgun_top - 128,
                        "width": 32,
                        "height": mount_height,
                    },
                    "flippedX": False,
                    "flippedY": False,
                    "rotation": 0.0,
                    "scale": 0.5,
                },
            ]
        )

    # Room-local distribution for every catalog power_in/power sink that is not
    # already on an extracted wire. These are distribution links, not a manual
    # approval list: the validator enumerates all sinks from the item catalog.
    local_power_links = {
        "remora_gunnery": [
            ("support_power_gun_light_a", "i146", "power", "i1359", "power_in"),
            ("support_power_gun_light_b", "i36", "power", "i1359", "power_in"),
        ],
        "remora_command": [
            ("support_power_cmd_light", "i167", "power", "i227", "power_in"),
            ("support_power_cmd_monitor", "i228", "power_in", "i227", "power_in"),
        ],
        "remora_production": [
            ("support_power_prod_light", "i283", "power", "i100", "power_in"),
            ("support_power_prod_pump", "i335", "power_in", "i100", "power_in"),
        ],
        "remora_reactor": [
            ("support_power_reactor_light", "i343", "power", "i452", "power"),
        ],
    }
    for module_id, links in local_power_links.items():
        for wire_id, from_item, from_conn, to_item, to_conn in links:
            modules[module_id]["wires"].append(
                {
                    "id": wire_id,
                    "prefab": "wire",
                    "from": {"itemId": from_item, "connection": from_conn},
                    "to": {"itemId": to_item, "connection": to_conn},
                    "nodes": [],
                }
            )

    # Hull 924 contains a second, unpowered small engine 16 px from the main
    # engine. The structural stern cap must not duplicate the main propulsion.
    stern = modules["remora_stern_cap"]
    removed_engine_ids = {item["id"] for item in stern["items"] if item["prefab"] == "engine"}
    if removed_engine_ids:
        stern["items"] = [item for item in stern["items"] if item["id"] not in removed_engine_ids]
        stern["wires"] = [
            wire for wire in stern.get("wires", [])
            if wire["from"]["itemId"] not in removed_engine_ids
            and wire["to"]["itemId"] not in removed_engine_ids
        ]

    # Connect both batteries to the main charging bus and bridge the two engine
    # junction boxes so the reactor feed reaches all downstream modules.
    modules["remora_engine"]["wires"].extend(
        [
            {
                "id": "support_battery_charge_a",
                "prefab": "wire",
                "from": {"itemId": "i549", "connection": "power"},
                "to": {"itemId": "i1343", "connection": "power_in"},
                "nodes": [],
            },
            {
                "id": "support_battery_charge_b",
                "prefab": "wire",
                "from": {"itemId": "i549", "connection": "power"},
                "to": {"itemId": "i1344", "connection": "power_in"},
                "nodes": [],
            },
            {
                "id": "support_engine_bus",
                "prefab": "wire",
                "from": {"itemId": "i549", "connection": "power"},
                "to": {"itemId": "i525", "connection": "power_out"},
                "nodes": [],
            },
        ]
    )
    modules["remora_reactor"]["wires"].extend(
        [
        {
            "id": "support_reactor_bus_a",
            "prefab": "wire",
            "from": {"itemId": "i452", "connection": "power"},
            "to": {"itemId": "i505", "connection": "power"},
            "nodes": [],
        },
        {
            "id": "support_reactor_bus_b",
            "prefab": "wire",
            "from": {"itemId": "i505", "connection": "power"},
            "to": {"itemId": "i497", "connection": "power"},
            "nodes": [],
        },
        ]
    )

    for module_id, excluded_prefabs in EXCLUDED_LOOSE_ITEMS.items():
        module = modules[module_id]
        excluded_ids = {item["id"] for item in module.get("items", []) if item["prefab"] in excluded_prefabs}
        if not excluded_ids:
            continue
        module["items"] = [item for item in module["items"] if item["id"] not in excluded_ids]
        module["wires"] = [
            wire for wire in module.get("wires", [])
            if wire["from"]["itemId"] not in excluded_ids and wire["to"]["itemId"] not in excluded_ids
        ]
        for item in module["items"]:
            if item.get("linkedTo"):
                item["linkedTo"] = [target for target in item["linkedTo"] if target not in excluded_ids]
        module.setdefault("metadata", {})["excludedLooseItems"] = sorted(excluded_prefabs)

    modular_plan = {
        "schemaVersion": 1,
        "name": "Modular_Mk1",
        "allowMixedHullStyle": False,
        "modules": [
            {"instanceId": "stern", "module": "modules/remora_stern_cap.json", "origin": {"x": 0, "y": 0}},
            {"instanceId": "engine", "module": "modules/remora_engine.json"},
            {"instanceId": "reactor", "module": "modules/remora_reactor.json"},
            {"instanceId": "gunnery", "module": "modules/remora_gunnery.json", "mirrorX": True},
            {"instanceId": "command", "module": "modules/remora_command.json"},
            {"instanceId": "airlock", "module": "modules/remora_airlock.json"},
            {"instanceId": "production", "module": "modules/remora_production.json"},
            {"instanceId": "bow", "module": "modules/remora_bow_cap.json"},
            {"instanceId": "keel", "module": "modules/remora_keel.json"},
        ],
        "connections": [
            {"fromModule": "stern", "fromPort": "p_right", "toModule": "engine", "toPort": "p_left"},
            {"fromModule": "engine", "fromPort": "p_right", "toModule": "reactor", "toPort": "p_left"},
            {"fromModule": "reactor", "fromPort": "p_right", "toModule": "gunnery", "toPort": "p_right"},
            # The gunnery room is mirrored; its p_right is the left entry and
            # p_left is the right exit.
            {"fromModule": "gunnery", "fromPort": "p_left", "toModule": "command", "toPort": "p_left"},
            {"fromModule": "command", "fromPort": "p_right", "toModule": "airlock", "toPort": "p_left"},
            {"fromModule": "airlock", "fromPort": "p_right", "toModule": "production", "toPort": "p_left"},
            {"fromModule": "production", "fromPort": "p_right", "toModule": "bow", "toPort": "p_left"},
            {"fromModule": "gunnery", "fromPort": "p_keel_bottom", "toModule": "keel", "toPort": "p_top"},
        ],
        # Cross-module power and control links. The engine room contains the
        # official reactor and main junction boxes; each destination module
        # exposes a real power/control pin at its boundary.
        "netConnections": [
            {"fromModule": "engine", "fromPort": "net_cross_right", "fromPin": "i549",
             "fromConnection": "power", "toModule": "reactor", "toPort": "net_cross_left",
             "toPin": "i452", "toConnection": "power"},
            {"fromModule": "reactor", "fromPort": "net_cross_right", "fromPin": "i505",
             "fromConnection": "power", "toModule": "gunnery", "toPort": "net_cross_left",
             "toPin": "i1359", "toConnection": "power_in"},
            {"fromModule": "reactor", "fromPort": "net_cross_right", "fromPin": "i505",
             "fromConnection": "power", "toModule": "engine", "toPort": "net_turret_grid",
             "toPin": capacitor_local_id, "toConnection": "power_in"},
            {"fromModule": "reactor", "fromPort": "net_cross_right", "fromPin": "i497",
             "fromConnection": "power", "toModule": "command", "toPort": "net_cross_left",
             "toPin": "i227", "toConnection": "power_in"},
            {"fromModule": "reactor", "fromPort": "net_cross_right", "fromPin": "i497",
             "fromConnection": "power", "toModule": "keel", "toPort": "net_cross_up",
             "toPin": "i814", "toConnection": "power_in"},
            {"fromModule": "engine", "fromPort": "net_cross_right", "fromPin": "i525",
             "fromConnection": "power_out", "toModule": "production", "toPort": "net_cross_left",
             "toPin": "i100", "toConnection": "power_in"},
            {"fromModule": "engine", "fromPort": "net_cross_right", "fromPin": "i525",
             "fromConnection": "power_out", "toModule": "production", "toPort": "net_cross_left",
             "toPin": "i101", "toConnection": "power_in"},
            {"fromModule": "reactor", "fromPort": "net_cross_right", "fromPin": "i497",
             "fromConnection": "power", "toModule": "airlock", "toPort": "net_cross_right",
             "toPin": "i342", "toConnection": "power_in"},
        ],
    }
    (MODULES / "assembly_plan_modular_mk1.json").write_text(
        json.dumps(modular_plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    catalog_modules = []
    for module_id, role in roles.items():
        module = modules[module_id]
        module["name"] = module.get("name", module_id)
        module["moduleId"] = module_id
        module["metadata"] = dict(module.get("metadata") or {})
        module["metadata"].update(
            {
                "assemblyRole": role,
                "hullStyle": module.get("hullStyle"),
                "placementZone": module.get("placementZone"),
            }
        )
        write_module(module, MODULES / f"{module_id}.json")
        entry = _catalog_entry(module, role, notes[module_id])
        entry["tags"] = CATALOG_TAGS.get(module_id, [role])
        catalog_modules.append(entry)

    catalog = {
        "schemaVersion": 1,
        "phase": "5B-P0",
        "sources": ["Barsuk.sub", "Dugong.sub", "Remora.sub"],
        "coordinateContract": "docs/modular_assembly_contract.md",
        "assemblyPlanSchema": "schemas/assembly_plan.schema.json",
        "completeHullStyles": ["remora"],
        "modules": sorted(catalog_modules, key=lambda item: item["id"]),
        "offlinePreset": "modular_mk1",
        "presetPlan": "modules/assembly_plan_modular_mk1.json",
    }
    (MODULES / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    for entry in catalog["modules"]:
        print(
            f"{entry['id']}: role={entry['roles'][0]} style={entry['hullStyle']} "
            f"zone={entry['placementZone']} size={entry['size']['width']}x{entry['size']['height']} "
            f"ports={entry['portCount']} netPorts={entry['netPortCount']}"
        )
    print("wrote modules/catalog.json and modules/assembly_plan_modular_mk1.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
