"""Deterministic Phase 4 module assembler.

Implements the contract in docs/modular_assembly_contract.md:

* instance ID remapping `{instanceId}__{localId}` before reference rewriting
* passagePort placement `originB = originA + anchorA - anchorB`
* from-side keeps shared wall/door/Gap; to-side removes its duplicates
* unconnected passage ports execute whenSealed
* netPort routes merge into one Wire:
  A.route + [A.exit] + via + [B.exit] + reverse(B.route)
* pin maxwires validation against compiler/vanilla_catalog.json
"""

from __future__ import annotations

import copy
import json
from collections import deque
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from compiler.rect_geometry import rect_bounds, rect_center

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "compiler" / "vanilla_catalog.json"
AI_CORE_LAYER = "AI_Core"
AI_SHELL_LAYER = "AI_BasicShell"
SHELL_THICKNESS = 32


class AssemblyError(ValueError):
    pass


@dataclass
class AssemblyReport:
    ok: bool = False
    origins: dict[str, dict[str, float]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    removedIds: list[str] = field(default_factory=list)
    sealedPorts: list[str] = field(default_factory=list)
    netWires: int = 0
    droppedWires: list[str] = field(default_factory=list)
    droppedWaypointLinks: int = 0
    hullOverlaps: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    geometryValidation: dict = field(default_factory=dict)
    autoShellStructures: int = 0
    autoShellOpenings: list[dict] = field(default_factory=list)
    equipmentOpenings: list[str] = field(default_factory=list)
    doorGapValidation: dict = field(default_factory=dict)
    hullContainment: dict = field(default_factory=dict)
    powerValidation: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "origins": self.origins,
            "counts": self.counts,
            "removedIds": self.removedIds,
            "sealedPorts": self.sealedPorts,
            "netWires": self.netWires,
            "droppedWires": self.droppedWires,
            "droppedWaypointLinks": self.droppedWaypointLinks,
            "hullOverlaps": self.hullOverlaps,
            "warnings": self.warnings,
            "geometryValidation": self.geometryValidation,
            "autoShellStructures": self.autoShellStructures,
            "autoShellOpenings": self.autoShellOpenings,
            "equipmentOpenings": self.equipmentOpenings,
            "doorGapValidation": self.doorGapValidation,
            "hullContainment": self.hullContainment,
            "powerValidation": self.powerValidation,
        }


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _module_path(root: Path, module_ref: str) -> Path:
    path = root / module_ref
    if not path.exists():
        path = ROOT / module_ref
    if not path.exists():
        path = ROOT / "modules" / (module_ref if module_ref.endswith(".json") else module_ref + ".json")
    if not path.exists():
        raise AssemblyError(f"module not found: {module_ref}")
    return path


def _translate_rect(rect: dict, origin: dict) -> dict:
    return {
        "x": rect["x"] + origin["x"],
        "y": rect["y"] + origin["y"],
        "width": rect["width"],
        "height": rect["height"],
    }


def _translate_point(point: dict, origin: dict) -> dict:
    return {"x": point["x"] + origin["x"], "y": point["y"] + origin["y"]}


def _rect_intersects(first: dict, second: dict) -> bool:
    a_left, a_bottom, a_right, a_top = rect_bounds(first)
    b_left, b_bottom, b_right, b_top = rect_bounds(second)
    return not (
        a_right <= b_left
        or b_right <= a_left
        or a_top <= b_bottom
        or b_top <= a_bottom
    )


def _wrap_degrees(value: float) -> float:
    wrapped = (float(value) + 180.0) % 360.0 - 180.0
    return 180.0 if wrapped == -180.0 else wrapped


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted((min(a, b), max(a, b)) for a, b in intervals)
    merged = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1] + 1e-6:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _subtract_interval(
    intervals: list[tuple[float, float]],
    cut_start: float,
    cut_end: float,
) -> list[tuple[float, float]]:
    result: list[tuple[float, float]] = []
    for start, end in intervals:
        if cut_end <= start + 1e-6 or cut_start >= end - 1e-6:
            result.append((start, end))
            continue
        if cut_start > start + 1e-6:
            result.append((start, cut_start))
        if cut_end < end - 1e-6:
            result.append((cut_end, end))
    return result


def _build_basic_shell(
    hulls: list[dict],
    openings: list[dict],
    start_index: int = 1,
) -> tuple[list[dict], list[dict]]:
    """Create a deterministic thick wall around the outer hull envelope.

    Each hull edge is exposed unless another hull shares the same edge with
    overlapping span. External dock openings are subtracted from the boundary.
    The generated strips form the AI_BasicShell layer; all entity coordinates
    remain in the same AssemblyPlan coordinate space.
    """
    rects = [hull["rect"] for hull in hulls]
    bounds = [rect_bounds(rect) for rect in rects]

    def overlap(a0: float, a1: float, b0: float, b1: float) -> bool:
        return min(a1, b1) - max(a0, b0) > 1e-6

    segments: dict[tuple[str, str, float], list[tuple[float, float]]] = {}
    for index, rect in enumerate(rects):
        rect_left, rect_bottom, rect_right, rect_top = bounds[index]
        for side in ("left", "right", "top", "bottom"):
            if side in ("left", "right"):
                start = rect_bottom
                end = rect_top
                position = rect_left if side == "left" else rect_right
                orientation = "v"
            else:
                start = rect_left
                end = rect_right
                position = rect_top if side == "top" else rect_bottom
                orientation = "h"

            covered: list[tuple[float, float]] = []
            for other_index, other in enumerate(rects):
                if other_index == index:
                    continue
                # Keel/ballast is an intentional lower appendage; do not let
                # its shared edge remove the main hull's continuous top/bottom
                # shell. The keel still receives its own outer strips and step
                # walls through the normal edge pass.
                if "keel" in str(hulls[index].get("id", "")).lower() or "keel" in str(hulls[other_index].get("id", "")).lower():
                    continue
                other_left, other_bottom, other_right, other_top = bounds[other_index]
                if side == "left" and abs(other_right - rect_left) <= 1e-6:
                    if overlap(start, end, other_bottom, other_top):
                        covered.append((max(start, other_bottom), min(end, other_top)))
                elif side == "right" and abs(other_left - rect_right) <= 1e-6:
                    if overlap(start, end, other_bottom, other_top):
                        covered.append((max(start, other_bottom), min(end, other_top)))
                elif side == "top" and abs(other_bottom - rect_top) <= 1e-6:
                    if overlap(start, end, other_left, other_right):
                        covered.append((max(start, other_left), min(end, other_right)))
                elif side == "bottom" and abs(other_top - rect_bottom) <= 1e-6:
                    if overlap(start, end, other_left, other_right):
                        covered.append((max(start, other_left), min(end, other_right)))

            exposed = [(start, end)]
            for cut_start, cut_end in _merge_intervals(covered):
                exposed = _subtract_interval(exposed, cut_start, cut_end)
            key = (orientation, side, position)
            segments.setdefault(key, []).extend(exposed)

    for opening in openings:
        orientation = opening["orientation"]
        position = float(opening["position"])
        cut_start = float(opening["start"])
        cut_end = float(opening["end"])
        for key in list(segments):
            seg_orientation, _side, seg_position = key
            if seg_orientation != orientation or abs(seg_position - position) > 1e-3:
                continue
            segments[key] = _subtract_interval(segments[key], cut_start, cut_end)

    walls: list[dict] = []
    wall_index = start_index
    for (orientation, side, position), intervals in sorted(segments.items()):
        for start, end in _merge_intervals(intervals):
            length = end - start
            if length <= 1e-6:
                continue
            # Extend strips slightly so orthogonal corner walls overlap without
            # covering a nearby external-dock opening.
            ext_start = start - SHELL_THICKNESS / 2.0
            ext_end = end + SHELL_THICKNESS / 2.0
            if orientation == "h":
                rect = {
                    "x": ext_start,
                    "y": position + SHELL_THICKNESS if side == "top" else position,
                    "width": ext_end - ext_start,
                    "height": SHELL_THICKNESS,
                }
                prefab = "ff_x_wall"
            else:
                rect = {
                    "x": position - SHELL_THICKNESS if side == "left" else position,
                    "y": ext_end,
                    "width": SHELL_THICKNESS,
                    "height": ext_end - ext_start,
                }
                prefab = "ff_y_wall"
            walls.append(
                {
                    "id": f"auto_shell_{wall_index:04d}",
                    "prefab": prefab,
                    "rect": rect,
                    "flippedX": False,
                    "flippedY": False,
                    "scale": 0.5,
                    "layer": AI_SHELL_LAYER,
                }
            )
            wall_index += 1
    return walls, openings


def _center_of(rect: dict) -> tuple[float, float]:
    return rect["x"] + rect["width"] / 2.0, rect["y"] - rect["height"] / 2.0


def _validate_doors_and_containment(payload: dict):
    """Return door/gap alignment and hull containment diagnostics."""
    door_prefabs = {
        "door", "doorwbuttons", "windoweddoor", "windoweddoorwbuttons",
        "hatch", "hatchwbuttons",
    }
    doors = [item for item in payload["items"] if item.get("prefab") in door_prefabs]
    gaps = payload["gaps"]
    door_checks = []
    for door in doors:
        dcx, dcy = _center_of(door["rect"])
        best = None
        for gap in gaps:
            gcx, gcy = _center_of(gap["rect"])
            distance = abs(gcx - dcx) + abs(gcy - dcy)
            if best is None or distance < best[0]:
                best = (distance, gap, gcx, gcy)
        aligned = bool(best and abs(best[2] - dcx) <= 24 and abs(best[3] - dcy) <= 12)
        door_checks.append(
            {
                "door": door["id"],
                "doorCenter": [dcx, dcy],
                "gap": best[1]["id"] if best else None,
                "gapCenter": [best[2], best[3]] if best else None,
                "aligned": aligned,
            }
        )

    hulls = payload["hulls"]
    whitelist = {
        "engine", "largeengine", "coilgun", "fabricator", "deconstructor",
        "door", "doorwbuttons", "windoweddoor", "windoweddoorwbuttons",
        "hatch", "hatchwbuttons", "dockinghatch",
        # Small control/logic widgets are mounted on room boundaries.
        "delaycomponent", "addercomponent", "dividecomponent",
        "memorycomponent", "greatercomponent", "waterdetector", "ductblock",
        "relaycomponent", "signalcheckcomponent",
    }

    def hull_containing(cx: float, cy: float, pad: float = 0.0) -> str | None:
        for hull in hulls:
            rect = hull["rect"]
            left, bottom, right, top = rect_bounds(rect)
            if left - pad <= cx <= right + pad and bottom - pad <= cy <= top + pad:
                return hull["id"]
        return None

    outside_items = []
    for item in payload["items"]:
        if item.get("prefab") in whitelist:
            continue
        cx, cy = _center_of(item["rect"])
        if hull_containing(cx, cy) is None:
            outside_items.append(item["id"])

    outside_waypoints = []
    near_boundary_waypoints = []
    for waypoint in payload["waypoints"]:
        pos = waypoint["position"]
        if hull_containing(pos["x"], pos["y"]) is not None:
            continue
        if hull_containing(pos["x"], pos["y"], pad=16) is not None:
            near_boundary_waypoints.append(waypoint["id"])
        else:
            outside_waypoints.append(waypoint["id"])

    return (
        {
            "doors": len(door_checks),
            "aligned": sum(1 for check in door_checks if check["aligned"]),
            "mismatches": [check for check in door_checks if not check["aligned"]],
            "checks": door_checks,
        },
        {
            "items": len(payload["items"]),
            "outsideItems": outside_items,
            "outsideWaypoints": outside_waypoints,
            "nearBoundaryWaypoints": near_boundary_waypoints,
            "whitelist": sorted(whitelist),
        },
    )


def _validate_power(payload: dict, catalog: dict) -> dict:
    """Approximate the in-game power bus at connection-point level."""
    item_prefab = {item["id"]: item.get("prefab", "") for item in payload["items"]}
    catalog_items = catalog.get("items", {})
    adjacency: dict[tuple[str, str], set[tuple[str, str]]] = {}

    def add_node(node: tuple[str, str]) -> None:
        adjacency.setdefault(node, set())

    def connect(a: tuple[str, str], b: tuple[str, str]) -> None:
        add_node(a)
        add_node(b)
        if a != b:
            adjacency[a].add(b)
            adjacency[b].add(a)

    for wire in payload["wires"]:
        connect(
            (wire["from"]["itemId"], wire["from"]["connectionName"]),
            (wire["to"]["itemId"], wire["to"]["connectionName"]),
        )

    # Enumerate sinks from the real item catalog, not a hand-picked list. Every
    # device with a power input is a sink even if no wire was built for it.
    power_sinks: set[tuple[str, str]] = set()
    for item in payload["items"]:
        definition = catalog_items.get(item.get("prefab", ""))
        if not definition:
            continue
        for connection in definition.get("connections", []):
            name = connection.get("name")
            kind = connection.get("kind")
            if name == "power_in" or (name == "power" and kind == "input"):
                node = (item["id"], name)
                add_node(node)
                power_sinks.add(node)

    # Treat all power-related pins on one device as an internal bus. This is a
    # conservative topology check, not a simulation of voltage/current.
    by_item: dict[str, list[tuple[str, str]]] = {}
    for node in adjacency:
        item_id, connection = node
        if "power" in connection.lower():
            by_item.setdefault(item_id, []).append(node)
    for nodes in by_item.values():
        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                connect(nodes[i], nodes[j])

    power_sources = {
        node for node in adjacency
        if node[1] == "power_out" and item_prefab.get(node[0]) == "reactor1"
    }
    power_sinks.update(node for node in adjacency if node[1] == "power_in")

    reachable: set[tuple[str, str]] = set()
    queue = deque(sorted(power_sources))
    reachable.update(queue)
    while queue:
        node = queue.popleft()
        for other in adjacency.get(node, ()):
            if other not in reachable:
                reachable.add(other)
                queue.append(other)

    unreachable = sorted(f"{item}.{connection}" for item, connection in power_sinks - reachable)
    return {
        "sources": sorted(f"{item}.{connection}" for item, connection in power_sources),
        "sinks": len(power_sinks),
        "reachableSinks": len(power_sinks & reachable),
        "unreachable": unreachable,
        "netWireCount": sum(1 for wire in payload["wires"] if wire["id"].startswith("netwire")),
    }


def _subtract_rect_from_wall(wall: dict, cut: dict) -> list[dict]:
    """Split one axis-aligned shell wall around an equipment overlap."""
    wall_rect = wall["rect"]
    if not _rect_intersects(wall_rect, cut):
        return [wall]
    wall_left, wall_bottom, wall_right, wall_top = rect_bounds(wall_rect)
    cut_left, cut_bottom, cut_right, cut_top = rect_bounds(cut)
    if wall_rect["width"] >= wall_rect["height"]:
        cut_start = max(wall_left, cut_left)
        cut_end = min(wall_right, cut_right)
        pieces: list[dict] = []
        if cut_start > wall_left:
            left = copy.deepcopy(wall)
            left["id"] = wall["id"] + "_a"
            left["rect"]["width"] = cut_start - wall_left
            pieces.append(left)
        if cut_end < wall_right:
            right = copy.deepcopy(wall)
            right["id"] = wall["id"] + "_b"
            right["rect"]["x"] = cut_end
            right["rect"]["width"] = wall_right - cut_end
            pieces.append(right)
        return pieces
    cut_start = max(wall_bottom, cut_bottom)
    cut_end = min(wall_top, cut_top)
    pieces = []
    if cut_start > wall_bottom:
        lower = copy.deepcopy(wall)
        lower["id"] = wall["id"] + "_a"
        lower["rect"]["y"] = cut_start
        lower["rect"]["height"] = cut_start - wall_bottom
        pieces.append(lower)
    if cut_end < wall_top:
        upper = copy.deepcopy(wall)
        upper["id"] = wall["id"] + "_b"
        upper["rect"]["y"] = wall_top
        upper["rect"]["height"] = wall_top - cut_end
        pieces.append(upper)
    return pieces


def _mirror_module_x(module: dict) -> dict:
    """Return a horizontally mirrored deep copy of a module.

    Module local X spans [0, bounds.width]. Rectangles, points, port anchors,
    normals, wire nodes and entity flip flags are transformed; IDs/references
    are unchanged.
    """
    mirrored = copy.deepcopy(module)
    width = float(module["bounds"]["width"])

    def point(value: dict) -> dict:
        return {"x": width - value["x"], "y": value["y"]}

    def rect(value: dict) -> dict:
        return {
            "x": width - value["x"] - value["width"],
            "y": value["y"],
            "width": value["width"],
            "height": value["height"],
        }

    for hull in mirrored.get("hulls", []):
        hull["rect"] = rect(hull["rect"])
    for structure in mirrored.get("structures", []):
        structure["rect"] = rect(structure["rect"])
        structure["flippedX"] = not bool(structure.get("flippedX", False))
    for gap in mirrored.get("gaps", []):
        gap["rect"] = rect(gap["rect"])
    for item in mirrored.get("items", []):
        item["position"] = point(item["position"])
        if "sourceRect" in item:
            item["sourceRect"] = rect(item["sourceRect"])
        item["flippedX"] = not bool(item.get("flippedX", False))
        # Vertical-axis reflection negates the authored item/turret angle.
        # (The source Remora coilgun is -21.10008 deg, so the mirrored value is
        # +21.10008 deg.) C# reapplies the final rotation after Item.FlipX so the
        # Turret component and the item agree.
        rotation = item.get("rotation")
        if rotation is not None and (item.get("isTurret") or abs(float(rotation)) > 1e-8):
            item["rotation"] = _wrap_degrees(0.0 - float(rotation))
        if item.get("isTurret") and item.get("turretRotationLimits"):
            a, b = (float(item["turretRotationLimits"][0]), float(item["turretRotationLimits"][1]))
            item["turretRotationLimits"] = [540.0 - b, 540.0 - a]
    for wire in mirrored.get("wires", []):
        wire["nodes"] = [point(node) for node in wire.get("nodes", [])]
    for waypoint in mirrored.get("waypoints", []):
        waypoint["position"] = point(waypoint["position"])
    for port in mirrored.get("passagePorts", []):
        port["anchor"] = point(port["anchor"])
        normal = port.get("normal")
        if normal == "left":
            port["normal"] = "right"
        elif normal == "right":
            port["normal"] = "left"
        for wall in port.get("whenSealed", {}).get("addWalls", []):
            wall["rect"] = rect(wall["rect"])
    for net_port in mirrored.get("netPorts", []):
        for pin in net_port.get("pins", []):
            pin["route"] = [point(node) for node in pin.get("route", [])]
            pin["exit"] = point(pin["exit"])
    mirrored["metadata"] = dict(mirrored.get("metadata") or {})
    mirrored["metadata"]["mirrorX"] = True
    return mirrored


def _find_port(module: dict, port_id: str) -> dict:
    for port in module.get("passagePorts", []):
        if port["id"] == port_id:
            return port
    raise AssemblyError(f"unknown passagePort {port_id!r} in module {module.get('moduleId')}")


def _find_net_port(module: dict, port_id: str) -> dict:
    for port in module.get("netPorts", []):
        if port["id"] == port_id:
            return port
    raise AssemblyError(f"unknown netPort {port_id!r} in module {module.get('moduleId')}")


def _find_net_pin(net_port: dict, item_id: str, connection_name: str | None = None) -> dict:
    by_connection: dict[tuple[str, str], dict] = {}
    for pin in net_port.get("pins", []):
        if pin.get("itemId") == item_id:
            if connection_name is not None and pin.get("connection") != connection_name:
                continue
            by_connection[(str(pin.get("itemId")), str(pin.get("connection")))] = pin
    matches = list(by_connection.values())
    if len(matches) != 1:
        raise AssemblyError(
            f"netPort {net_port.get('id')} has {len(matches)} pins for item {item_id}; expected exactly 1"
        )
    return matches[0]


def _closest_waypoint(module: dict, origin: dict, anchor: dict) -> dict | None:
    best = None
    best_distance = float("inf")
    for wp in module.get("waypoints", []):
        wx = wp["position"]["x"] + origin["x"]
        wy = wp["position"]["y"] + origin["y"]
        distance = (wx - anchor["x"]) ** 2 + (wy - anchor["y"]) ** 2
        if distance < best_distance:
            best_distance = distance
            best = wp
    return best


def _maxwires(catalog: dict, prefab: str, connection: str) -> int:
    record = catalog.get("items", {}).get(prefab)
    if record is None:
        raise AssemblyError(f"prefab {prefab!r} not in vanilla catalog")
    for pin in record.get("connections", []):
        if pin.get("name") == connection:
            return int(pin.get("maxwires", 5))
    raise AssemblyError(f"prefab {prefab!r} has no connection {connection!r} in catalog")


def assemble(plan_path: str | Path, root: str | Path | None = None) -> tuple[dict, AssemblyReport]:
    root = Path(root) if root is not None else ROOT
    plan = _load_json(Path(plan_path))
    catalog = _load_json(CATALOG_PATH)
    report = AssemblyReport()

    module_defs: dict[str, dict] = {}
    instance_to_def: dict[str, dict] = {}
    origins: dict[str, dict] = {}
    for entry in plan.get("modules", []):
        instance_id = entry["instanceId"]
        if instance_id in instance_to_def:
            raise AssemblyError(f"duplicate instanceId {instance_id!r}")
        module = _load_json(_module_path(root, entry["module"]))
        if entry.get("mirrorX"):
            module = _mirror_module_x(module)
        module_defs[instance_id] = module
        instance_to_def[instance_id] = module
        if "origin" in entry:
            origins[instance_id] = {"x": float(entry["origin"]["x"]), "y": float(entry["origin"]["y"])}
    if not origins:
        raise AssemblyError("assembly plan needs a first module with an explicit origin")

    allow_mixed_hull_style = bool(plan.get("allowMixedHullStyle", False))
    styles: dict[str, str] = {}
    zones: dict[str, str] = {}
    for instance_id, module in instance_to_def.items():
        style = module.get("hullStyle")
        zone = module.get("placementZone")
        if not style:
            raise AssemblyError(f"module {instance_id} is missing hullStyle metadata")
        if zone not in ("bow", "stern", "keel", "midship"):
            raise AssemblyError(
                f"module {instance_id} has invalid/missing placementZone {zone!r}"
            )
        styles[instance_id] = style
        zones[instance_id] = zone
    distinct_styles = sorted(set(styles.values()))
    if not allow_mixed_hull_style and len(distinct_styles) > 1:
        detail = ", ".join(f"{instance}:{style}" for instance, style in sorted(styles.items()))
        raise AssemblyError(
            f"hullStyle mismatch (allowMixedHullStyle=false): {detail}"
        )

    connections = plan.get("connections", [])
    used_ports: set[str] = set()

    # Solve origins deterministically from the seeded/first module and the
    # `originB = originA + anchorA - anchorB` contract.
    pending = list(connections)
    while pending:
        progressed = False
        for connection in list(pending):
            from_id = connection["fromModule"]
            to_id = connection["toModule"]
            from_module = instance_to_def[from_id]
            to_module = instance_to_def[to_id]
            from_port = _find_port(from_module, connection["fromPort"])
            to_port = _find_port(to_module, connection["toPort"])
            if from_port.get("externalDockOnly", False) or to_port.get("externalDockOnly", False):
                raise AssemblyError(
                    "externalDockOnly port cannot be connected: "
                    f"{from_id}:{from_port['id']} <-> {to_id}:{to_port['id']}"
                )
            if from_port.get("kind") != to_port.get("kind"):
                raise AssemblyError(
                    f"port type mismatch: {from_id}:{from_port['id']} is {from_port.get('kind')} but "
                    f"{to_id}:{to_port['id']} is {to_port.get('kind')}"
                )
            if abs(float(from_port.get("width", 0)) - float(to_port.get("width", 0))) > 1e-6:
                raise AssemblyError(
                    f"port size mismatch: {from_id}:{from_port['id']} width {from_port.get('width')} != "
                    f"{to_id}:{to_port['id']} width {to_port.get('width')}"
                )
            if from_id in origins and to_id not in origins:
                origins[to_id] = {
                    "x": origins[from_id]["x"] + from_port["anchor"]["x"] - to_port["anchor"]["x"],
                    "y": origins[from_id]["y"] + from_port["anchor"]["y"] - to_port["anchor"]["y"],
                }
            elif to_id in origins and from_id not in origins:
                origins[from_id] = {
                    "x": origins[to_id]["x"] + to_port["anchor"]["x"] - from_port["anchor"]["x"],
                    "y": origins[to_id]["y"] + to_port["anchor"]["y"] - from_port["anchor"]["y"],
                }
            elif from_id in origins and to_id in origins:
                expected = {
                    "x": origins[from_id]["x"] + from_port["anchor"]["x"] - to_port["anchor"]["x"],
                    "y": origins[from_id]["y"] + from_port["anchor"]["y"] - to_port["anchor"]["y"],
                }
                if abs(expected["x"] - origins[to_id]["x"]) > 1e-6 or abs(expected["y"] - origins[to_id]["y"]) > 1e-6:
                    raise AssemblyError(
                        f"inconsistent port origins for {from_id}:{connection['fromPort']} -> "
                        f"{to_id}:{connection['toPort']}"
                    )
            else:
                continue
            if abs(from_port["anchor"]["x"] + origins[from_id]["x"] -
                   (to_port["anchor"]["x"] + origins[to_id]["x"])) > 1e-6 or \
               abs(from_port["anchor"]["y"] + origins[from_id]["y"] -
                   (to_port["anchor"]["y"] + origins[to_id]["y"])) > 1e-6:
                raise AssemblyError(f"port anchors do not align for {from_id}:{connection['fromPort']}")
            pending.remove(connection)
            progressed = True
        if not progressed:
            raise AssemblyError(
                "assembly plan has disconnected/unplaced modules: "
                + ", ".join(sorted(set(instance_to_def) - set(origins)))
            )
    report.origins = origins

    # ----- Phase 5B-P0 geometry / topology hard checks ---------------------
    placed_bounds: dict[str, dict] = {}
    for instance_id, module in instance_to_def.items():
        bounds = module.get("bounds") or {}
        if not all(key in bounds for key in ("x", "y", "width", "height")):
            raise AssemblyError(f"module {instance_id} has invalid bounds metadata")
        origin = origins[instance_id]
        local_left, local_bottom, local_right, local_top = rect_bounds(bounds)
        placed_bounds[instance_id] = {
            "min_x": float(local_left + origin["x"]),
            "max_x": float(local_right + origin["x"]),
            "min_y": float(local_bottom + origin["y"]),
            "max_y": float(local_top + origin["y"]),
        }
    global_min_x = min(bounds["min_x"] for bounds in placed_bounds.values())
    global_max_x = max(bounds["max_x"] for bounds in placed_bounds.values())
    global_min_y = min(bounds["min_y"] for bounds in placed_bounds.values())
    total_width = max(global_max_x - global_min_x, 1e-6)

    bow_ids = [instance for instance, zone in zones.items() if zone == "bow"]
    stern_ids = [instance for instance, zone in zones.items() if zone == "stern"]
    keel_ids = [instance for instance, zone in zones.items() if zone == "keel"]
    midship_ids = [instance for instance, zone in zones.items() if zone == "midship"]

    connected_ports: set[tuple[str, str]] = set()
    for connection in connections:
        connected_ports.add((connection["fromModule"], connection["fromPort"]))
        connected_ports.add((connection["toModule"], connection["toPort"]))

    for instance_id in bow_ids:
        bounds = placed_bounds[instance_id]
        if abs(bounds["max_x"] - global_max_x) > 1e-6:
            raise AssemblyError(
                f"bow placement failed: {instance_id} max_x={bounds['max_x']} "
                f"is not ship max_x={global_max_x}"
            )
        module = instance_to_def[instance_id]
        for port in module.get("passagePorts", []):
            if port.get("normal") == "right" and (instance_id, port["id"]) in connected_ports:
                raise AssemblyError(
                    f"bow closure failed: {instance_id}:{port['id']} right-side port is connected"
                )

    stern_limit = global_min_x + total_width * 0.4
    for instance_id in stern_ids:
        bounds = placed_bounds[instance_id]
        if bounds["min_x"] > stern_limit + 1e-6:
            raise AssemblyError(
                f"stern placement failed: {instance_id} min_x={bounds['min_x']} "
                f"is not in the stern region (limit {stern_limit})"
            )

    if keel_ids:
        baseline = min(placed_bounds[instance_id]["min_y"] for instance_id in keel_ids)
        non_keel_min_y = min(
            placed_bounds[instance_id]["min_y"]
            for instance_id in placed_bounds
            if instance_id not in keel_ids
        )
        if any(
            placed_bounds[instance_id]["min_y"] >= non_keel_min_y - 1e-6
            for instance_id in keel_ids
        ):
            raise AssemblyError("keel placement failed: keel module is not below the main hull")
    else:
        baseline = global_min_y
    for instance_id in midship_ids:
        bounds = placed_bounds[instance_id]
        if bounds["min_y"] < baseline - 1e-6:
            raise AssemblyError(
                f"keel baseline violated: midship module {instance_id} min_y={bounds['min_y']} "
                f"is below keel baseline {baseline}"
            )

    if not bow_ids:
        raise AssemblyError("bow closure failed: assembly has no placementZone='bow' module")
    if not stern_ids:
        raise AssemblyError("stern closure failed: assembly has no placementZone='stern' module")

    leftmost = [
        instance_id for instance_id, bounds in placed_bounds.items()
        if abs(bounds["min_x"] - global_min_x) <= 1e-6
    ]
    rightmost = [
        instance_id for instance_id, bounds in placed_bounds.items()
        if abs(bounds["max_x"] - global_max_x) <= 1e-6
    ]
    bad_left = [instance_id for instance_id in leftmost if zones[instance_id] != "stern"]
    if bad_left:
        raise AssemblyError(
            "stern closure failed: leftmost module(s) are not stern: " + ", ".join(bad_left)
        )
    bad_right = [instance_id for instance_id in rightmost if zones[instance_id] != "bow"]
    if bad_right:
        raise AssemblyError(
            "bow closure failed: rightmost module(s) are not bow: " + ", ".join(bad_right)
        )

    report.geometryValidation = {
        "hullStyle": distinct_styles,
        "allowMixedHullStyle": allow_mixed_hull_style,
        "placementZones": zones,
        "bowModules": bow_ids,
        "sternModules": stern_ids,
        "keelModules": keel_ids,
        "midshipModules": midship_ids,
        "keelBaseline": baseline,
        "globalMinX": global_min_x,
        "globalMaxX": global_max_x,
    }

    # Collect removals from connected to-side ports and sealed ports.
    removed: set[str] = set()
    port_pairs: list[tuple[str, dict, str, dict, dict]] = []
    for connection in connections:
        from_id, to_id = connection["fromModule"], connection["toModule"]
        from_port = _find_port(instance_to_def[from_id], connection["fromPort"])
        to_port = _find_port(instance_to_def[to_id], connection["toPort"])
        pair_key = f"{from_id}:{from_port['id']}<->{to_id}:{to_port['id']}"
        used_ports.add(pair_key)
        port_pairs.append((from_id, from_port, to_id, to_port, connection))
        for local_id in to_port.get("whenConnected", {}).get("removeIds", []):
            removed.add(f"{to_id}__{local_id}")
        # A to-side duplicate door/Gap is always the to-side port's own entity.
        for key in ("doorId", "gapId"):
            target = to_port.get(key)
            if target:
                removed.add(f"{to_id}__{target}")
    for local_id in removed:
        report.removedIds.append(local_id)

    sealed_walls: list[dict] = []
    used_port_pair_ids = {
        (connection["fromModule"], connection["fromPort"]) for connection in connections
    } | {(connection["toModule"], connection["toPort"]) for connection in connections}
    for instance_id, module in instance_to_def.items():
        for port in module.get("passagePorts", []):
            if (instance_id, port["id"]) in used_port_pair_ids:
                continue
            report.sealedPorts.append(f"{instance_id}:{port['id']}")
            sealed = port.get("whenSealed") or {}
            for local_id in sealed.get("removeIds", []):
                removed.add(f"{instance_id}__{local_id}")
            for index, wall in enumerate(sealed.get("addWalls", [])):
                rect = _translate_rect(wall["rect"], origins[instance_id])
                sealed_walls.append(
                    {
                        "id": f"seal_{instance_id}_{port['id']}_{index}",
                        "prefab": wall["prefab"],
                        "rect": rect,
                        "flippedX": False,
                        "flippedY": False,
                        "scale": wall.get("scale", 1.0),
                        "layer": AI_CORE_LAYER,
                    }
                )

    def gid(instance_id: str, local_id: str) -> str:
        return f"{instance_id}__{local_id}"

    payload: dict[str, list] = {
        "hulls": [],
        "structures": [],
        "gaps": [],
        "items": [],
        "wires": [],
        "waypoints": [],
    }
    item_prefab: dict[str, str] = {}
    structure_seen: set[tuple] = set()
    gap_seen: set[tuple] = set()
    waypoint_included: set[str] = set()

    for instance_id in [entry["instanceId"] for entry in plan["modules"]]:
        module = instance_to_def[instance_id]
        origin = origins[instance_id]
        for hull in module.get("hulls", []):
            payload["hulls"].append(
                {
                    "id": gid(instance_id, hull["id"]),
                    "rect": _translate_rect(hull["rect"], origin),
                    "roomName": hull.get("roomName", ""),
                    "layer": AI_CORE_LAYER,
                }
            )
        for structure in module.get("structures", []):
            global_id = gid(instance_id, structure["id"])
            if global_id in removed:
                continue
            rect = _translate_rect(structure["rect"], origin)
            key = (
                structure["prefab"], rect["x"], rect["y"], rect["width"], rect["height"],
                bool(structure.get("flippedX", False)), bool(structure.get("flippedY", False)),
                round(float(structure.get("scale", 1.0)), 5),
            )
            if key in structure_seen:
                continue
            structure_seen.add(key)
            payload["structures"].append(
                {
                    "id": global_id,
                    "prefab": structure["prefab"],
                    "rect": rect,
                    "flippedX": bool(structure.get("flippedX", False)),
                    "flippedY": bool(structure.get("flippedY", False)),
                    "scale": structure.get("scale", 1.0),
                    "layer": AI_CORE_LAYER,
                }
            )
        for gap in module.get("gaps", []):
            global_id = gid(instance_id, gap["id"])
            if global_id in removed:
                continue
            rect = _translate_rect(gap["rect"], origin)
            key = (rect["x"], rect["y"], rect["width"], rect["height"], bool(gap["isHorizontal"]))
            if key in gap_seen:
                continue
            gap_seen.add(key)
            payload["gaps"].append(
                {
                    "id": global_id,
                    "rect": rect,
                    "isHorizontal": bool(gap["isHorizontal"]),
                    "layer": AI_CORE_LAYER,
                }
            )
        for item in module.get("items", []):
            if item.get("isWire"):
                # Loose/decorative official wire Items are preserved by the
                # whole-sub roundtrip extractor, but modular assembly uses the
                # explicit wire/netPort model instead. They are not part of the
                # assembled functional equipment set.
                continue
            global_id = gid(instance_id, item["id"])
            if global_id in removed:
                continue
            entry = {
                "id": global_id,
                "prefab": item["prefab"],
                "position": _translate_point(item["position"], origin),
                "rect": _translate_rect(item["sourceRect"], origin),
                "rotation": item.get("rotation", 0.0),
                "flippedX": bool(item.get("flippedX", False)),
                "flippedY": bool(item.get("flippedY", False)),
                "scale": item.get("scale", 1.0),
                "layer": AI_CORE_LAYER,
            }
            linked = [
                gid(instance_id, local_id)
                for local_id in item.get("linkedTo", [])
                if gid(instance_id, local_id) not in removed
            ]
            if linked:
                entry["linkedTo"] = linked
            if item.get("componentProperties"):
                entry["componentProperties"] = item["componentProperties"]
            if item.get("turretRotationLimits"):
                entry["turretRotationLimits"] = item["turretRotationLimits"]
            payload["items"].append(entry)
            item_prefab[global_id] = item["prefab"]
        for wire in module.get("wires", []):
            from_id = gid(instance_id, wire["from"]["itemId"])
            to_id = gid(instance_id, wire["to"]["itemId"])
            if from_id in removed or to_id in removed:
                report.droppedWires.append(gid(instance_id, wire["id"]))
                continue
            payload["wires"].append(
                {
                    "id": gid(instance_id, wire["id"]),
                    "prefab": wire.get("prefab") or "wire",
                    "from": {"itemId": from_id, "connectionName": wire["from"]["connection"]},
                    "to": {"itemId": to_id, "connectionName": wire["to"]["connection"]},
                    "nodes": [_translate_point(n, origin) for n in wire.get("nodes", [])],
                    "layer": AI_CORE_LAYER,
                }
            )
        for wp in module.get("waypoints", []):
            global_id = gid(instance_id, wp["id"])
            if global_id in removed:
                continue
            ladder = wp.get("ladderItemId")
            ladder_global = gid(instance_id, ladder) if ladder else None
            entry = {
                "id": global_id,
                "position": _translate_point(wp["position"], origin),
                "spawnType": wp.get("spawnType", "Path"),
                "connections": [],
                "layer": AI_CORE_LAYER,
            }
            if ladder_global and ladder_global not in removed and ladder_global in item_prefab:
                entry["ladderItemId"] = ladder_global
            door = wp.get("doorId")
            door_global = gid(instance_id, door) if door else None
            if door_global and door_global not in removed and door_global in item_prefab:
                entry["doorId"] = door_global
            payload["waypoints"].append(entry)
            waypoint_included.add(global_id)

    payload["structures"].extend(sealed_walls)

    # Rewrite waypoint connections after all instances are known; drop links to
    # included-module waypoints that were removed.
    for instance_id in [entry["instanceId"] for entry in plan["modules"]]:
        module = instance_to_def[instance_id]
        for wp in module.get("waypoints", []):
            source_id = gid(instance_id, wp["id"])
            if source_id not in waypoint_included:
                continue
            target_entry = next(entry for entry in payload["waypoints"] if entry["id"] == source_id)
            for target_local in wp.get("connections", []):
                target_id = gid(instance_id, target_local)
                if target_id == source_id:
                    continue
                if target_id in waypoint_included:
                    target_entry["connections"].append(target_id)
                else:
                    report.droppedWaypointLinks += 1

    # Synthetic passage links: connect the closest path waypoint on each side of
    # every connected passage so the assembled waypoint graph stays navigable.
    for from_id, from_port, to_id, to_port, connection in port_pairs:
        from_anchor = {
            "x": origins[from_id]["x"] + from_port["anchor"]["x"],
            "y": origins[from_id]["y"] + from_port["anchor"]["y"],
        }
        to_anchor = {
            "x": origins[to_id]["x"] + to_port["anchor"]["x"],
            "y": origins[to_id]["y"] + to_port["anchor"]["y"],
        }
        from_wp = _closest_waypoint(instance_to_def[from_id], origins[from_id], from_anchor)
        to_wp = _closest_waypoint(instance_to_def[to_id], origins[to_id], to_anchor)
        if from_wp is None or to_wp is None:
            continue
        from_global = gid(from_id, from_wp["id"])
        to_global = gid(to_id, to_wp["id"])
        if from_global not in waypoint_included or to_global not in waypoint_included:
            continue
        from_entry = next(entry for entry in payload["waypoints"] if entry["id"] == from_global)
        to_entry = next(entry for entry in payload["waypoints"] if entry["id"] == to_global)
        if to_global not in from_entry["connections"]:
            from_entry["connections"].append(to_global)
        if from_global not in to_entry["connections"]:
            to_entry["connections"].append(from_global)

    # NetPort connections: single merged wire per connection.
    for net_index, connection in enumerate(plan.get("netConnections", [])):
        from_id = connection["fromModule"]
        to_id = connection["toModule"]
        from_net = _find_net_port(instance_to_def[from_id], connection["fromPort"])
        to_net = _find_net_port(instance_to_def[to_id], connection["toPort"])
        from_pin = _find_net_pin(from_net, connection["fromPin"], connection.get("fromConnection"))
        to_pin = _find_net_pin(to_net, connection["toPin"], connection.get("toConnection"))
        from_item = gid(from_id, connection["fromPin"])
        to_item = gid(to_id, connection["toPin"])
        if from_item not in item_prefab or to_item not in item_prefab:
            raise AssemblyError(f"net connection {net_index} endpoint item is missing after merging")
        from_origin = origins[from_id]
        to_origin = origins[to_id]
        nodes: list[dict] = []
        for point in from_pin.get("route", []):
            nodes.append(_translate_point(point, from_origin))
        nodes.append(_translate_point(from_pin["exit"], from_origin))
        for point in connection.get("via", []):
            nodes.append({"x": point["x"], "y": point["y"]})
        nodes.append(_translate_point(to_pin["exit"], to_origin))
        for point in reversed(to_pin.get("route", [])):
            nodes.append(_translate_point(point, to_origin))
        payload["wires"].append(
            {
                "id": f"netwire_{net_index + 1}",
                "prefab": "wire",
                "from": {"itemId": from_item, "connectionName": from_pin["connection"]},
                "to": {"itemId": to_item, "connectionName": to_pin["connection"]},
                "nodes": nodes,
            }
        )
        report.netWires += 1

    # Apply plan-declared cross-module linkedTo relationships (e.g. an external
    # turret linked to a loader that remains in another interior module).
    items_by_id = {item["id"]: item for item in payload["items"]}
    for link in plan.get("linkedItems", []):
        from_global = gid(link["fromModule"], link["fromItem"])
        to_global = gid(link["toModule"], link["toItem"])
        if from_global not in items_by_id or to_global not in items_by_id:
            raise AssemblyError(
                f"linkedItems references missing item pair: {from_global} <-> {to_global}"
            )
        for source_id, target_id in ((from_global, to_global), (to_global, from_global)):
            linked = set(items_by_id[source_id].get("linkedTo", []))
            linked.add(target_id)
            items_by_id[source_id]["linkedTo"] = sorted(linked)

    # The editor wire protocol requires at least two routing nodes. Support
    # wires extracted without explicit node metadata get a deterministic route
    # between their two item centres.
    item_centres: dict[str, dict] = {}
    for item in payload["items"]:
        rect = item["rect"]
        item_centres[item["id"]] = {
            "x": rect["x"] + rect["width"] / 2.0,
            "y": rect["y"] - rect["height"] / 2.0,
        }
    for wire in payload["wires"]:
        if len(wire.get("nodes", [])) >= 2:
            continue
        start = item_centres.get(wire["from"]["itemId"])
        end = item_centres.get(wire["to"]["itemId"])
        if start is not None and end is not None:
            wire["nodes"] = [start, end]

    # Deterministic outer watertight skin around every exposed Hull edge. The
    # generated walls are thick body-enabled structure prefabs on AI_BasicShell;
    # external dock openings are subtracted so they remain open.
    openings: list[dict] = []
    for instance_id, module in instance_to_def.items():
        origin = origins[instance_id]
        for port in module.get("passagePorts", []):
            if not port.get("externalDockOnly", False):
                continue
            anchor = port["anchor"]
            position = float(origin["y"] + anchor["y"])
            width = float(port.get("width", 128))
            normal = port.get("normal")
            if normal in ("up", "down"):
                openings.append(
                    {
                        "orientation": "h",
                        "position": position,
                        "start": origin["x"] + anchor["x"] - width / 2.0,
                        "end": origin["x"] + anchor["x"] + width / 2.0,
                        "instance": instance_id,
                        "port": port["id"],
                    }
                )
            else:
                openings.append(
                    {
                        "orientation": "v",
                        "position": float(origin["x"] + anchor["x"]),
                        "start": origin["y"] + anchor["y"] - width / 2.0,
                        "end": origin["y"] + anchor["y"] + width / 2.0,
                        "instance": instance_id,
                        "port": port["id"],
                    }
                )
    shell_walls, report.autoShellOpenings = _build_basic_shell(
        payload["hulls"], openings, start_index=1
    )
    # External functional equipment (engines/turret barrels) may protrude
    # through the hull envelope. Never put a basic-shell wall through one:
    # leave a deterministic opening where an actual rectangle overlap exists.
    # In the corrected Y convention the functional engine/turret items sit
    # inside the hull envelope. Do not punch shell holes for them: a hole here
    # is an open sea connection and floods the adjacent rooms in Test Mode.
    external_equipment = [
        item for item in payload["items"]
        if item.get("prefab") == "coilgun"
    ]
    kept_shell_walls: list[dict] = []
    for wall in shell_walls:
        pieces = [wall]
        for item in external_equipment:
            next_pieces: list[dict] = []
            for piece in pieces:
                split = _subtract_rect_from_wall(piece, item["rect"])
                if len(split) != 1 or split[0].get("id") != piece.get("id"):
                    report.equipmentOpenings.append(f"{piece['id']} <- {item['id']}")
                next_pieces.extend(split)
            pieces = next_pieces
        kept_shell_walls.extend(pieces)
    shell_walls = kept_shell_walls
    payload["structures"].extend(shell_walls)
    report.autoShellStructures = len(shell_walls)
    report.doorGapValidation, report.hullContainment = _validate_doors_and_containment(payload)
    report.powerValidation = _validate_power(payload, catalog)
    if report.hullContainment["outsideWaypoints"]:
        raise AssemblyError(
            "waypoints outside Hull bounds: "
            + ", ".join(report.hullContainment["outsideWaypoints"])
        )
    if report.hullContainment["nearBoundaryWaypoints"]:
        raise AssemblyError(
            "waypoints are not strictly inside Hull bounds: "
            + ", ".join(report.hullContainment["nearBoundaryWaypoints"])
        )
    if report.hullContainment["outsideItems"]:
        raise AssemblyError(
            "non-whitelisted items outside Hull bounds: "
            + ", ".join(report.hullContainment["outsideItems"])
        )

    # Cross-check every wire endpoint pin against the real catalog maxwires.
    pin_usage: dict[tuple[str, str], int] = {}
    for wire in payload["wires"]:
        for endpoint in (wire["from"], wire["to"]):
            key = (endpoint["itemId"], endpoint["connectionName"])
            pin_usage[key] = pin_usage.get(key, 0) + 1
    for (item_id, connection), count in pin_usage.items():
        if item_id not in item_prefab:
            raise AssemblyError(f"wire endpoint references missing item {item_id}")
        maxwires = _maxwires(catalog, item_prefab[item_id], connection)
        if count > maxwires:
            raise AssemblyError(
                f"pin {item_id}.{connection} has {count} wires, catalog maxwires={maxwires}"
            )

    # Validate no overlapping hulls (edges may touch).
    for i, first in enumerate(payload["hulls"]):
        for second in payload["hulls"][i + 1:]:
            if _rect_intersects(first["rect"], second["rect"]):
                report.hullOverlaps.append(f"{first['id']} <-> {second['id']}")
    if report.hullOverlaps:
        raise AssemblyError("overlapping hulls: " + ", ".join(report.hullOverlaps))

    # Validate all waypoint references are included, then convert the internal
    # undirected edge set into the protocol's `[[fromId, toId], ...]` pairs.
    included_waypoints = {wp["id"] for wp in payload["waypoints"]}
    edge_set: set[tuple[str, str]] = set()
    for wp in payload["waypoints"]:
        for target in wp["connections"]:
            if target not in included_waypoints or target == wp["id"]:
                report.droppedWaypointLinks += 1
                continue
            edge_set.add(tuple(sorted((wp["id"], target))))
    for wp in payload["waypoints"]:
        wp["connections"] = []
    by_id = {wp["id"]: wp for wp in payload["waypoints"]}
    for first, second in sorted(edge_set):
        by_id[first]["connections"].append([first, second])

    # Validate all IDs are unique.
    seen: set[str] = set()
    for kind in ("hulls", "structures", "gaps", "items", "wires", "waypoints"):
        for entity in payload[kind]:
            entity_id = entity["id"]
            if entity_id in seen:
                raise AssemblyError(f"duplicate assembled entity id {entity_id}")
            seen.add(entity_id)

    report.counts = {kind: len(value) for kind, value in payload.items()}
    report.ok = True
    return payload, report


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Compile a Phase 4 module AssemblyPlan")
    parser.add_argument("--plan", default=str(ROOT / "modules" / "assembly_plan.json"))
    parser.add_argument("--output", default=str(ROOT / "logs" / "phase4" / "module_assembly_payload.json"))
    args = parser.parse_args()
    payload, report = assemble(args.plan)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
