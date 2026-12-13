"""Extract official Barotrauma .sub files into module JSON.

Phase 4 module format is specified in docs/modular_assembly_contract.md and
schemas/module.schema.json.  The extractor deliberately works against the public
XML save format only: it never reaches into game assemblies.

Usage:
  python -m compiler.module_extractor --sub Barsuk.sub --output modules/barsuk_full.json
  python -m compiler.module_extractor --sub Barsuk.sub --hull-ids 33,35,36 --output modules/foo.json
  python -m compiler.module_extractor --sub Barsuk.sub --list-hulls
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable

from compiler.rect_geometry import rect_bounds

MODULE_SCHEMA_VERSION = 1


class ExtractError(ValueError):
    pass


# ---------------------------------------------------------------------------
# XML helpers
# ---------------------------------------------------------------------------

def load_sub_root(path: str | Path) -> ET.Element:
    path = Path(path)
    try:
        raw = gzip.open(path, "rb").read()
    except OSError as exc:
        raise ExtractError(f"cannot read gzip sub {path}: {exc}") from exc
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ExtractError(f"malformed sub XML {path}: {exc}") from exc


def _int_attr(element: ET.Element, name: str, default: int = 0) -> int:
    raw = element.get(name)
    try:
        return int(default if raw in (None, "") else raw)
    except ValueError:
        return default


def _float_attr(element: ET.Element, name: str, default: float = 0.0) -> float:
    raw = element.get(name)
    try:
        return float(default if raw in (None, "") else raw)
    except ValueError:
        return default


def _bool_attr(element: ET.Element, *names: str) -> bool:
    for name in names:
        raw = element.get(name)
        if raw is not None:
            return str(raw).strip().lower() in ("1", "true", "yes")
    return False


def _parse_rect(raw: str) -> dict[str, int]:
    parts = [int(float(part)) for part in str(raw).replace(" ", "").split(",")]
    if len(parts) != 4:
        raise ExtractError(f"invalid rect {raw!r}")
    return {"x": parts[0], "y": parts[1], "width": parts[2], "height": parts[3]}


def _rect_xml(element: ET.Element) -> dict[str, int]:
    return _parse_rect(element.get("rect") or "0,0,0,0")


def _point(x: float, y: float) -> dict[str, float]:
    return {"x": x, "y": y}


def _local_rect(rect: dict[str, int], origin: tuple[int, int]) -> dict[str, int]:
    return {
        "x": rect["x"] - origin[0],
        "y": rect["y"] - origin[1],
        "width": rect["width"],
        "height": rect["height"],
    }


def _local_point(x: float, y: float, origin: tuple[int, int]) -> dict[str, float]:
    return {"x": x - origin[0], "y": y - origin[1]}


def _item_center(rect: dict[str, int]) -> tuple[float, float]:
    return rect["x"] + rect["width"] / 2.0, rect["y"] - rect["height"] / 2.0


# ---------------------------------------------------------------------------
# Entity extraction
# ---------------------------------------------------------------------------

def _wire_nodes(item: ET.Element) -> list[dict[str, float]]:
    wire = item.find("Wire")
    if wire is None:
        return []
    raw = wire.get("nodes") or ""
    if not raw.strip():
        return []
    values: list[float] = []
    for token in re.split(r"[;,]", raw):
        token = token.strip()
        if token:
            try:
                values.append(float(token))
            except ValueError:
                raise ExtractError(f"invalid wire node token {token!r} on item {item.get('ID')}")
    if len(values) % 2:
        raise ExtractError(f"odd wire node count on item {item.get('ID')}")
    return [_point(values[i], values[i + 1]) for i in range(0, len(values), 2)]


def _component_properties(item: ET.Element) -> dict[str, object]:
    properties: dict[str, object] = {}
    light = item.find("LightComponent")
    if light is not None and light.get("IsOn") is not None:
        properties["LightComponent.IsOn"] = _bool_attr(light, "IsOn")
    relay = item.find("RelayComponent")
    if relay is not None and relay.get("IsOn") is not None:
        properties["RelayComponent.IsOn"] = _bool_attr(relay, "IsOn")
    memory = item.find("MemoryComponent")
    if memory is not None and memory.get("Value") is not None:
        properties["MemoryComponent.Value"] = memory.get("Value")
    return properties


def _extract_item(item: ET.Element, origin: tuple[int, int], local_id: str) -> dict:
    rect = _rect_xml(item)
    cx, cy = _item_center(rect)
    result = {
        "id": local_id,
        "prefab": item.get("identifier") or "",
        "sourceRect": _local_rect(rect, origin),
        "position": _local_point(cx, cy, origin),
        "rotation": _float_attr(item, "Rotation", 0.0),
        "flippedX": _bool_attr(item, "flippedx", "flippedX"),
        "flippedY": _bool_attr(item, "flippedy", "flippedY"),
        "scale": _float_attr(item, "Scale", _float_attr(item, "scale", 1.0)),
        "linkedTo": [],
        "componentProperties": _component_properties(item),
    }
    for key in item.attrib:
        if key.lower() == "linked" or re.fullmatch(r"linked\d+", key.lower()):
            raw = item.get(key) or ""
            result["linkedTo"].extend(part for part in re.split(r"[,; ]", raw) if part)
    if item.get("name"):
        result["sourceName"] = item.get("name")
    if item.get("identifier") == "ladder" and item.find("Ladder") is not None:
        result["isLadder"] = True
    if item.find("Turret") is not None:
        result["isTurret"] = True
        turret = item.find("Turret")
        if turret is not None:
            raw_limits = turret.get("RotationLimits")
            if raw_limits:
                try:
                    limits = [float(part) for part in raw_limits.replace(";", ",").split(",") if part.strip()]
                    if len(limits) == 2:
                        result["turretRotationLimits"] = limits
                except ValueError:
                    pass
    return result


def _extract_structure(structure: ET.Element, origin: tuple[int, int], local_id: str) -> dict:
    return {
        "id": local_id,
        "prefab": structure.get("identifier") or "",
        "rect": _local_rect(_rect_xml(structure), origin),
        "flippedX": _bool_attr(structure, "flippedx", "flippedX"),
        "flippedY": _bool_attr(structure, "flippedy", "flippedY"),
        "scale": _float_attr(structure, "Scale", _float_attr(structure, "scale", 1.0)),
        "body": _structure_has_body(structure),
    }


def _structure_has_body(structure: ET.Element) -> bool:
    """Return True unless the source structure explicitly has body=false."""
    raw = structure.get("body")
    if raw is None:
        return True
    return str(raw).strip().lower() not in ("0", "false", "no")


def _extract_gap(gap: ET.Element, origin: tuple[int, int], local_id: str) -> dict:
    return {
        "id": local_id,
        "rect": _local_rect(_rect_xml(gap), origin),
        "isHorizontal": _bool_attr(gap, "horizontal"),
    }


def _extract_hull(hull: ET.Element, origin: tuple[int, int], local_id: str) -> dict:
    return {
        "id": local_id,
        "rect": _local_rect(_rect_xml(hull), origin),
        "roomName": hull.get("RoomName") or "",
    }


def _build_wires(
    root: ET.Element,
    non_wire_items: Iterable[ET.Element],
    origin: tuple[int, int],
) -> list[dict]:
    """Reverse-index ConnectionPanel <link w=... i=...> entries into wires."""
    endpoints: dict[str, list[tuple[str, str]]] = {}
    for item in non_wire_items:
        panel = item.find("ConnectionPanel")
        if panel is None:
            continue
        owner = item.get("ID")
        for connection in panel:
            if connection.tag not in ("input", "output"):
                continue
            pin = connection.get("name") or ""
            for link in connection.findall("link"):
                wire_id = link.get("w")
                if not wire_id:
                    continue
                endpoints.setdefault(wire_id, []).append((owner or "", pin))

    wire_roots: dict[str, ET.Element] = {}
    for item in root.findall("Item"):
        if item.find("Wire") is not None:
            wire_roots[item.get("ID") or ""] = item

    wires: list[dict] = []
    for wire_id, wire_item in wire_roots.items():
        ends = endpoints.get(wire_id, [])
        if len(ends) < 2:
            # Dangling decorative wire in the source save; keep the information
            # available but do not invent a second endpoint.
            continue
        # A wire has exactly two component ends. If malformed source data has
        # duplicates, preserve the first two distinct owners/pins.
        unique: list[tuple[str, str]] = []
        for end in ends:
            if end not in unique:
                unique.append(end)
        if len(unique) < 2:
            continue
        from_end, to_end = unique[0], unique[1]
        nodes = _wire_nodes(wire_item)
        wires.append(
            {
                "id": "w" + wire_id,
                "prefab": wire_item.get("identifier") or "wire",
                "from": {"itemId": "i" + from_end[0], "connection": from_end[1]},
                "to": {"itemId": "i" + to_end[0], "connection": to_end[1]},
                "nodes": [_local_point(n["x"], n["y"], origin) for n in nodes],
            }
        )
    return wires


def _extract_waypoints(
    root: ET.Element,
    item_local_ids: dict[str, str],
    gap_to_door: dict[str, str],
    origin: tuple[int, int],
    bbox: tuple[float, float, float, float] | None = None,
) -> list[dict]:
    waypoints: list[dict] = []
    for wp in root.findall("WayPoint"):
        x, y = _float_attr(wp, "x", 0.0), _float_attr(wp, "y", 0.0)
        if bbox is not None:
            left, bottom, right, top = bbox
            if not (left <= x <= right and bottom <= y <= top):
                continue
        ladder_raw = wp.get("ladders") or ""
        ladder_ids = [part for part in re.split(r"[,; ]", ladder_raw) if part]
        ladder_source = ladder_ids[0] if ladder_ids else None
        gap_source = wp.get("gap")
        door_source = gap_to_door.get(gap_source or "")
        connections: list[str] = []
        for key, value in wp.attrib.items():
            if re.fullmatch(r"linkedto\d+", key.lower()) and value:
                target = "wp" + value
                if target not in connections:
                    connections.append(target)
        waypoints.append(
            {
                "id": "wp" + (wp.get("ID") or ""),
                "position": _local_point(x, y, origin),
                "spawnType": wp.get("spawn") or "Path",
                "ladderItemId": item_local_ids.get(ladder_source) if ladder_source else None,
                "doorId": door_source,
                "connections": connections,
            }
        )
    return waypoints


def _extract_cross_wire_net_ports(
    root: ET.Element,
    included_items: list[ET.Element],
    item_local_ids: dict[str, str],
    origin: tuple[int, int],
    hull_bbox: tuple[int, int, int, int],
) -> list[dict]:
    """Convert official wires that leave a hull slice into boundary netPorts.

    Each pin stores the local device pin and a direct route to the nearest
    module boundary exit. The counterpart module produces the matching
    boundary netPort during its own extraction; an AssemblyPlan can connect the
    two netPorts and the assembler merges them into a single Wire.
    """
    # Global source-item link index (all items, not just included ones).
    source_items = {item.get("ID"): item for item in root.findall("Item")}
    endpoints: dict[str, list[tuple[str, str]]] = {}
    for item in root.findall("Item"):
        panel = item.find("ConnectionPanel")
        if panel is None:
            continue
        owner = item.get("ID") or ""
        for connection in panel:
            if connection.tag not in ("input", "output"):
                continue
            pin = connection.get("name") or ""
            for link in connection.findall("link"):
                wire_id = link.get("w")
                if wire_id:
                    endpoints.setdefault(wire_id, []).append((owner, pin))
    wire_roots = {
        item.get("ID") or "": item
        for item in root.findall("Item")
        if item.find("Wire") is not None
    }
    groups: dict[str, dict] = {}
    left, bottom, right, top = hull_bbox
    for wire_id, wire_item in wire_roots.items():
        unique: list[tuple[str, str]] = []
        for endpoint in endpoints.get(wire_id, []):
            if endpoint not in unique:
                unique.append(endpoint)
        if len(unique) < 2:
            continue
        included_ends = [end for end in unique if end[0] in item_local_ids]
        outside_ends = [end for end in unique if end[0] not in item_local_ids]
        if not included_ends or not outside_ends:
            continue
        outside_item = source_items.get(outside_ends[0][0])
        if outside_item is None:
            continue
        outside_rect = _rect_xml(outside_item)
        outside_center = _item_center(outside_rect)
        for owner, pin in included_ends:
            local_item = source_items.get(owner)
            if local_item is None:
                continue
            local_rect = _rect_xml(local_item)
            local_center = _item_center(local_rect)
            local_x = local_center[0] - origin[0]
            local_y = local_center[1] - origin[1]
            dx = outside_center[0] - local_center[0]
            dy = outside_center[1] - local_center[1]
            if abs(dx) >= abs(dy):
                side = "right" if dx >= 0 else "left"
                exit_point = {
                    "x": float(right - origin[0]) if side == "right" else float(left - origin[0]),
                    "y": float(local_y),
                }
            else:
                side = "up" if dy >= 0 else "down"
                exit_point = {
                    "x": float(local_x),
                    "y": float(bottom - origin[1]) if side == "down" else float(top - origin[1]),
                }
            port_id = f"net_cross_{side}"
            group = groups.setdefault(
                port_id,
                {
                    "id": port_id,
                    "pins": [],
                    "sourceWires": [],
                },
            )
            group["pins"].append(
                {
                    "itemId": item_local_ids[owner],
                    "connection": pin,
                    "route": [{"x": float(local_x), "y": float(local_y)}],
                    "exit": exit_point,
                    "sourceWireId": "w" + wire_id,
                }
            )
            group["sourceWires"].append("w" + wire_id)
    return list(groups.values())


# ---------------------------------------------------------------------------
# Public extraction
# ---------------------------------------------------------------------------

def _included(element: ET.Element, bbox: tuple[float, float, float, float] | None) -> bool:
    if bbox is None:
        return True
    rect = _rect_xml(element)
    left, bottom, right, top = bbox
    el_left, el_bottom, el_right, el_top = rect_bounds(rect)
    return not (
        el_right < left
        or el_left > right
        or el_top < bottom
        or el_bottom > top
    )


def _center_in_box(element: ET.Element, bbox: tuple[float, float, float, float]) -> bool:
    rect = _rect_xml(element)
    cx = rect["x"] + rect["width"] / 2.0
    # Barotrauma editor/source save convention used throughout this project:
    # rect.y is the top edge and the centre is y - height/2.
    cy = rect["y"] - rect["height"] / 2.0
    left, bottom, right, top = bbox
    return left <= cx <= right and bottom <= cy <= top


def _item_center_in_box(element: ET.Element, bbox: tuple[float, float, float, float]) -> bool:
    # Item rect centres use the same Y convention as _item_center (rect.y is
    # the item origin and the centre is y - height/2), unlike Structure/Gap
    # rects. Keep this separate so turrets mounted at a Hull edge are kept.
    rect = _rect_xml(element)
    cx, cy = _item_center(rect)
    left, bottom, right, top = bbox
    return left <= cx <= right and bottom <= cy <= top


def extract_module(
    sub_path: str | Path,
    hull_ids: Iterable[str] | None = None,
    module_id: str | None = None,
    name: str | None = None,
) -> dict:
    """Extract a whole sub or a hull-set slice as a module.

    For a slice, the bbox is the union of selected hulls expanded by 64 px so
    boundary walls/doors are retained. Entities intersecting that bbox are kept.
    Ports are intentionally empty here; callers annotate official room modules
    with their passagePort/netPort metadata.
    """
    root = load_sub_root(sub_path)
    all_hulls = root.findall("Hull")
    if hull_ids:
        wanted = {str(x) for x in hull_ids}
        selected_hulls = [h for h in all_hulls if h.get("ID") in wanted]
        missing = wanted - {h.get("ID") for h in selected_hulls}
        if missing:
            raise ExtractError(f"missing hull IDs: {sorted(missing)}")
    else:
        selected_hulls = all_hulls
    if not selected_hulls:
        raise ExtractError("no hulls selected")

    hull_rects = [_rect_xml(h) for h in selected_hulls]
    h_left = min(r["x"] for r in hull_rects)
    h_right = max(r["x"] + r["width"] for r in hull_rects)
    h_min_y = min(r["y"] - r["height"] for r in hull_rects)
    h_max_y = max(r["y"] for r in hull_rects)

    slice_bbox = None
    structure_bbox = None
    room_bbox = (h_left, h_min_y, h_right, h_max_y)
    if hull_ids:
        slice_bbox = (h_left - 16, h_min_y - 16, h_right + 16, h_max_y + 16)
        # P0/P1 layering contract: room slices contain only functional interior
        # geometry. The outer hull skin is generated deterministically as
        # AI_BasicShell, so do not drag protruding exterior decoration into the
        # module slice.
        structure_bbox = (h_left - 16, h_min_y - 16, h_right + 16, h_max_y + 16)

    # For room slices, keep structures whose centre belongs to the room
    # boundary band. Long neighbour walls that merely cross the expanded bbox
    # would otherwise drag exterior geometry into the module.
    included_structures = [
        s for s in root.findall("Structure")
        if (structure_bbox is None or _center_in_box(s, structure_bbox))
        and (
            structure_bbox is None
            or _structure_has_body(s)
            or _center_in_box(s, room_bbox)
        )
    ]
    included_gaps = [g for g in root.findall("Gap") if _center_in_box(g, slice_bbox)]
    included_items = [
        i for i in root.findall("Item")
        if i.find("Wire") is None and _item_center_in_box(i, slice_bbox)
    ]
    included_hulls = selected_hulls

    # Bounds: outer-wall bbox. For a whole sub include every kept entity; for a
    # slice the expanded hull bbox is the module's outer boundary.
    if hull_ids:
        origin = (int(h_left - 16), int(h_min_y - 16))
        width = int(h_right - h_left + 32)
        height = int(h_max_y - h_min_y + 32)
    else:
        all_bounds = [
            rect_bounds(_rect_xml(e))
            for e in included_structures + included_gaps + included_items + included_hulls
        ]
        x0 = min((b[0] for b in all_bounds), default=0)
        y0 = min((b[1] for b in all_bounds), default=0)
        x1 = max((b[2] for b in all_bounds), default=1)
        y1 = max((b[3] for b in all_bounds), default=1)
        origin = (int(x0), int(y0))
        width = int(x1 - x0)
        height = int(y1 - y0)

    # Local ID maps: every source entity gets one stable local ID.
    item_local_ids: dict[str, str] = {}
    for item in included_items:
        source_id = item.get("ID") or ""
        item_local_ids[source_id] = "i" + source_id
    gap_local_ids: dict[str, str] = {}
    for gap in included_gaps:
        source_id = gap.get("ID") or ""
        gap_local_ids[source_id] = "g" + source_id

    # linked path: source item/gap -> local ID
    linked_targets: dict[str, str] = {**item_local_ids, **gap_local_ids}
    items: list[dict] = []
    gap_to_door: dict[str, str] = {}
    for item in included_items:
        local = _extract_item(item, origin, item_local_ids[item.get("ID") or ""])
        for linked_source in local["linkedTo"]:
            target = linked_targets.get(linked_source)
            if target:
                local.setdefault("resolvedLinkedTo", []).append(target)
        local["linkedTo"] = local.pop("resolvedLinkedTo", [])
        if item.get("identifier") not in ("door", "doorwbuttons", "windoweddoor", "windoweddoorwbuttons", "hatch", "hatchwbuttons", "dockinghatch"):
            # Only door/hatch items participate in gap->door waypoint lookup.
            pass
        for key, value in item.attrib.items():
            if key.lower() == "linked" or re.fullmatch(r"linked\d+", key.lower()):
                for gap_source in re.split(r"[,; ]", value):
                    gap_local = gap_local_ids.get(gap_source)
                    if gap_local:
                        gap_to_door[gap_source] = item_local_ids.get(item.get("ID") or "", "")
        items.append(local)

    structures = [
        _extract_structure(s, origin, "s" + (s.get("ID") or ""))
        for s in included_structures
    ]
    gaps = [_extract_gap(g, origin, gap_local_ids[g.get("ID") or ""]) for g in included_gaps]
    hulls = [
        _extract_hull(h, origin, "h" + (h.get("ID") or ""))
        for h in included_hulls
    ]
    wires = _build_wires(root, included_items, origin)

    # Filter wires whose endpoints are outside this slice.
    kept_item_ids = set(item_local_ids.values())
    wires = [w for w in wires if w["from"]["itemId"] in kept_item_ids and w["to"]["itemId"] in kept_item_ids]

    # Official saves also contain physical wire Items with no two-ended links
    # (loose/spare wires). They are not rebuildable through the `wires` command
    # without inventing endpoints, so preserve them as ordinary items instead.
    used_wire_source_ids = {wire["id"][1:] for wire in wires}
    wire_roots = {
        item.get("ID") or "": item
        for item in root.findall("Item")
        if item.find("Wire") is not None
    }
    for source_id, wire_item in wire_roots.items():
        if source_id in used_wire_source_ids:
            continue
        if not _included(wire_item, slice_bbox):
            continue
        local_id = "i" + source_id
        if local_id in item_local_ids:
            continue
        local = _extract_item(wire_item, origin, local_id)
        local["linkedTo"] = []
        local["isWire"] = True
        item_local_ids[source_id] = local_id
        items.append(local)

    bbox_for_waypoints = None
    if hull_ids:
        # Waypoints are gameplay entities and must be inside the functional
        # room, not in the shell/door expansion band.
        bbox_for_waypoints = room_bbox
    waypoints = _extract_waypoints(root, item_local_ids, gap_to_door, origin, bbox_for_waypoints)
    auto_net_ports = []
    if hull_ids:
        auto_net_ports = _extract_cross_wire_net_ports(
            root,
            included_items,
            item_local_ids,
            origin,
            (int(h_left), int(h_min_y), int(h_right), int(h_max_y)),
        )

    module_id = module_id or Path(sub_path).stem.lower()
    return {
        "schemaVersion": MODULE_SCHEMA_VERSION,
        "moduleId": module_id,
        "name": name or Path(sub_path).stem,
        "source": {
            "submarineFile": Path(sub_path).name,
            "hullIds": [h.get("ID") for h in included_hulls],
        },
        "bounds": {"x": 0, "y": height, "width": width, "height": height},
        "sourceOrigin": {"x": origin[0], "y": origin[1]},
        "hulls": hulls,
        "structures": structures,
        "gaps": gaps,
        "items": items,
        "wires": wires,
        "waypoints": waypoints,
        "passagePorts": [],
        "netPorts": auto_net_ports,
    }


def extract_whole_sub(sub_path: str | Path, module_id: str | None = None) -> dict:
    return extract_module(sub_path, hull_ids=None, module_id=module_id, name=None)


# ---------------------------------------------------------------------------
# Payload compilation for roundtrip testing
# ---------------------------------------------------------------------------

def remap_module_payload(module: dict, instance_id: str = "rt", origin: dict | None = None) -> dict:
    """Compile a module into an editor.build_batch payload.

    This is the single-module case of module_assembler's ID remapping. It is
    used by the Phase 4 whole-submarine roundtrip test.
    """
    ox = int((origin or {}).get("x", 0))
    oy = int((origin or {}).get("y", 0))

    def gid(local: str) -> str:
        return f"{instance_id}__{local}"

    def point(p: dict) -> dict:
        return {"x": p["x"] + ox, "y": p["y"] + oy}

    def rect(r: dict) -> dict:
        return {"x": r["x"] + ox, "y": r["y"] + oy, "width": r["width"], "height": r["height"]}

    payload: dict = {
        "hulls": [],
        "structures": [],
        "gaps": [],
        "items": [],
        "wires": [],
        "waypoints": [],
    }
    for hull in module.get("hulls", []):
        payload["hulls"].append({
            "id": gid(hull["id"]),
            "rect": rect(hull["rect"]),
            "roomName": hull.get("roomName", ""),
            "layer": "AI_Core",
        })
    for structure in module.get("structures", []):
        payload["structures"].append(
            {
                "id": gid(structure["id"]),
                "prefab": structure["prefab"],
                "rect": rect(structure["rect"]),
                "flippedX": structure.get("flippedX", False),
                "flippedY": structure.get("flippedY", False),
                "scale": structure.get("scale", 1.0),
                "layer": "AI_Core",
            }
        )
    for gap in module.get("gaps", []):
        payload["gaps"].append(
            {
                "id": gid(gap["id"]),
                "rect": rect(gap["rect"]),
                "isHorizontal": gap["isHorizontal"],
                "layer": "AI_Core",
            }
        )
    for item in module.get("items", []):
        entry = {
            "id": gid(item["id"]),
            "prefab": item["prefab"],
            "position": point(item["position"]),
            "rect": rect(item["sourceRect"]),
            "rotation": item.get("rotation"),
            "flippedX": item.get("flippedX", False),
            "flippedY": item.get("flippedY", False),
            "scale": item.get("scale", 1.0),
            "layer": "AI_Core",
        }
        linked = [gid(target) for target in item.get("linkedTo", [])]
        if linked:
            entry["linkedTo"] = linked
        props = item.get("componentProperties") or {}
        if props:
            entry["componentProperties"] = props
        if item.get("turretRotationLimits"):
            entry["turretRotationLimits"] = item["turretRotationLimits"]
        payload["items"].append(entry)
    for wire in module.get("wires", []):
        payload["wires"].append(
            {
                "id": gid(wire["id"]),
                "prefab": wire.get("prefab") or "wire",
                "from": {"itemId": gid(wire["from"]["itemId"]), "connectionName": wire["from"]["connection"]},
                "to": {"itemId": gid(wire["to"]["itemId"]), "connectionName": wire["to"]["connection"]},
                "nodes": [point(n) for n in wire.get("nodes", [])],
                "layer": "AI_Core",
            }
        )
    for wp in module.get("waypoints", []):
        entry = {
            "id": gid(wp["id"]),
            "position": point(wp["position"]),
            "spawnType": wp.get("spawnType", "Path"),
            "connections": [[gid(a), gid(b)] for a, b in _dedupe_connections(module, wp)],
            "layer": "AI_Core",
        }
        if wp.get("ladderItemId"):
            entry["ladderItemId"] = gid(wp["ladderItemId"])
        if wp.get("doorId"):
            entry["doorId"] = gid(wp["doorId"])
        payload["waypoints"].append(entry)
    return payload


def _dedupe_connections(module: dict, wp: dict) -> list[tuple[str, str]]:
    # module.connections are not materialized on each waypoint; rebuild from all
    # waypoints so both endpoints only emit one pair.
    pairs: list[tuple[str, str]] = []
    for other in module.get("waypoints", []):
        if wp["id"] in other.get("connections", []):
            a, b = wp["id"], other["id"]
            if a > b:
                a, b = b, a
            if (a, b) not in pairs:
                pairs.append((a, b))
    return pairs


def write_module(module: dict, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(module, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="Extract Barotrauma .sub into Phase 4 module JSON")
    parser.add_argument("--sub", required=True)
    parser.add_argument("--output")
    parser.add_argument("--hull-ids", help="comma separated Hull ID set")
    parser.add_argument("--module-id")
    parser.add_argument("--name")
    parser.add_argument("--list-hulls", action="store_true")
    args = parser.parse_args()

    if args.list_hulls:
        root = load_sub_root(args.sub)
        for hull in root.findall("Hull"):
            rect = _rect_xml(hull)
            print(
                hull.get("ID"),
                rect["x"], rect["y"], rect["width"], rect["height"],
                hull.get("RoomName") or "",
            )
        return 0

    hull_ids = [part.strip() for part in args.hull_ids.split(",") if part.strip()] if args.hull_ids else None
    module = extract_module(args.sub, hull_ids=hull_ids, module_id=args.module_id, name=args.name)
    if args.output:
        write_module(module, args.output)
        print(
            f"wrote {args.output}: hulls={len(module['hulls'])} structures={len(module['structures'])} "
            f"items={len(module['items'])} gaps={len(module['gaps'])} wires={len(module['wires'])} "
            f"waypoints={len(module['waypoints'])} bounds={module['bounds']}"
        )
    else:
        print(json.dumps(module, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
