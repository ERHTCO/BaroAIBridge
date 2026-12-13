"""Copy/decompress an editor autosave and verify it against the compiled payload."""

from __future__ import annotations

import gzip
import json
import os
import statistics
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_GAME_DIR = r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma"


def game_dir() -> Path:
    return Path(os.environ.get("BARO_GAME_DIR", DEFAULT_GAME_DIR))


def autosave_directory() -> Path:
    return game_dir() / "Submarines" / ".AutoSaves"


def list_autosaves() -> list[Path]:
    directory = autosave_directory()
    if not directory.is_dir():
        return []
    return sorted(directory.glob("AutoSave_*.sub"), key=lambda path: path.stat().st_mtime)


def latest_autosave() -> Path | None:
    saves = list_autosaves()
    return saves[-1] if saves else None


def wait_for_new_autosave(previous: Path | None, timeout: float = 360.0, poll_interval: float = 5.0) -> Path | None:
    previous_name = previous.name if previous else None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = latest_autosave()
        if current is not None and current.name != previous_name:
            return current
        time.sleep(poll_interval)
    return None


def read_sub_xml(path: Path) -> str:
    with gzip.open(path, "rb") as handle:
        return handle.read().decode("utf-8")


def _ints(value: str | None) -> tuple[int, ...]:
    if not value:
        return ()
    return tuple(int(float(part)) for part in value.split(","))


def _saved_rect(elem: ET.Element) -> tuple[int, int, int, int]:
    rect = _ints(elem.get("rect"))
    return (rect[0], rect[1], rect[2], rect[3])


def _payload_counts(payload: dict) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in payload.get("items", []):
        identifier = item["prefab"]
        counts[identifier] = counts.get(identifier, 0) + 1
    return counts


def _saved_items_by_identifier(xml: ET.Element) -> dict[str, list[ET.Element]]:
    grouped: dict[str, list[ET.Element]] = {}
    for item in xml.findall("Item"):
        grouped.setdefault(item.get("identifier"), []).append(item)
    return grouped


def verify_autosave(path: Path, payload: dict, compiled_summary: dict | None = None) -> dict:
    raw = read_sub_xml(path)
    xml = ET.fromstring(raw)
    crew = int((compiled_summary or {}).get("crew", 3))
    design_rules = ((compiled_summary or {}).get("designRules") or {})
    door_prefab = str(design_rules.get("horizontalDoorPrefab") or "doorwbuttons")
    hatch_prefab = str(design_rules.get("verticalHatchPrefab") or "hatchwbuttons")
    platform_prefab = str((design_rules.get("hatchPlatform") or {}).get("prefab") or "platform")
    platform_width = int((design_rules.get("hatchPlatform") or {}).get("width") or 128)
    platform_height = int((design_rules.get("hatchPlatform") or {}).get("height") or 27)
    expected_counts = _payload_counts(payload)
    expected_wires = len(payload.get("wires", []))
    saved_items = _saved_items_by_identifier(xml)
    saved_wires = saved_items.get("wire", [])
    checks: list[dict] = []
    details: dict[str, Any] = {}

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    # Hulls / gaps / structures / waypoints counts.
    hulls = xml.findall("Hull")
    structures = xml.findall("Structure")
    gaps = xml.findall("Gap")
    waypoints = xml.findall("WayPoint")
    check("hullCount", len(hulls) == len(payload["hulls"]), len(hulls))
    check("structureCount", len(structures) == len(payload["structures"]), len(structures))
    check("gapCount", len(gaps) == len(payload["gaps"]), len(gaps))
    check("itemCount", len(xml.findall("Item")) == sum(expected_counts.values()) + expected_wires,
          len(xml.findall("Item")))
    check("wireItemCount", len(saved_wires) == expected_wires, len(saved_wires))
    check("waypointCount", len(waypoints) == len(payload["waypoints"]), len(waypoints))

    # Hull rects (saved .sub coordinates are the same layout coordinates).
    saved_hulls = sorted(
        (_saved_rect(hull), hull.get("RoomName") or "") for hull in hulls
    )
    expected_hulls = sorted(
        (
            (hull["rect"]["x"], hull["rect"]["y"], hull["rect"]["width"], hull["rect"]["height"]),
            hull.get("roomName") or "",
        )
        for hull in payload["hulls"]
    )
    check("hullRectsMatchPayload", saved_hulls == expected_hulls)
    details["savedHulls"] = [
        {"rect": list(rect), "roomName": name} for rect, name in saved_hulls
    ]

    # Ballast ratio from saved hull rectangles.
    total_area = sum(rect[2] * rect[3] for rect, _ in saved_hulls)
    ballast_area = sum(rect[2] * rect[3] for rect, name in saved_hulls if "ballast" in name.lower())
    ratio = ballast_area / total_area if total_area else 0.0
    details["ballastAreaRatio"] = ratio
    check("ballastAreaRatioInRange", 0.08 <= ratio <= 0.13, ratio)

    # Gap orientation.
    saved_gap_horizontal = sorted(gap.get("horizontal") for gap in gaps)
    expected_gap_horizontal = sorted("true" if gap["isHorizontal"] else "false" for gap in payload["gaps"])
    check("gapOrientationsMatchPayload", saved_gap_horizontal == expected_gap_horizontal, saved_gap_horizontal)

    # Prefab counts (excluding wires).
    saved_non_wire_counts: dict[str, int] = {}
    for identifier, elements in saved_items.items():
        if identifier == "wire":
            continue
        saved_non_wire_counts[identifier] = len(elements)
    check("itemPrefabCountsMatchPayload", saved_non_wire_counts == expected_counts,
          {"saved": saved_non_wire_counts, "expected": expected_counts})
    details["itemCounts"] = saved_non_wire_counts

    # Wire double-ended check from saved <link w="..."> entries.
    link_counts: dict[str, list[str]] = {}
    for item in xml.findall("Item"):
        for link in item.iter("link"):
            wire_id = link.get("w")
            if wire_id:
                link_counts.setdefault(wire_id, []).append(item.get("ID"))
    dual_ended = 0
    for wire in saved_wires:
        links = link_counts.get(wire.get("ID"), [])
        unique_ends = {end for end in links}
        if len(links) == 2 and len(unique_ends) == 2:
            dual_ended += 1
    check("wiresDualEnded", dual_ended == expected_wires and expected_wires > 0,
          {"dualEnded": dual_ended, "expected": expected_wires})
    details["wireDualEnded"] = dual_ended

    # Door / hatch links to gaps.
    gaps_by_id = {gap.get("ID"): gap for gap in gaps}
    door_items = saved_items.get(door_prefab, [])
    hatch_items = saved_items.get(hatch_prefab, [])
    door_linked = all(item.get("linked") in gaps_by_id for item in door_items)
    hatch_linked = all(item.get("linked") in gaps_by_id for item in hatch_items)
    check("buttonDoorsPresent", bool(door_items), door_prefab)
    check("buttonHatchesPresent", bool(hatch_items), hatch_prefab)
    check("plainDoorsAbsent", not saved_items.get("door"), len(saved_items.get("door", [])))
    check("doorsLinkedToGaps", bool(door_items) and door_linked, len(door_items))
    check("hatchesLinkedToGaps", bool(hatch_items) and hatch_linked, len(hatch_items))

    # Horizontal hatch -> Platform support geometry from vanilla rules.
    platforms = [structure for structure in structures if structure.get("identifier") == platform_prefab]
    check("platformCountMatchesHatches", len(platforms) == len(hatch_items), len(platforms))
    platform_aligned = 0
    hatch_rects = [_saved_rect(item) for item in hatch_items]
    for platform in platforms:
        px, py, pw, ph = _saved_rect(platform)
        if pw == platform_width and ph == platform_height:
            for hx, hy, hw, hh in hatch_rects:
                if px == hx and abs(py - (hy - 1)) <= 2:
                    platform_aligned += 1
                    break
    check(
        "platformsAlignedUnderHatches",
        len(platforms) == len(hatch_items) and platform_aligned == len(platforms),
        {"aligned": platform_aligned, "platforms": len(platforms)},
    )

    # Vanilla-density ceiling lighting and survival equipment.
    lamps = saved_items.get("lamp", [])
    expected_lamp_count = expected_counts.get("lamp", 0)
    check("lampCountMatchesPayload", len(lamps) == expected_lamp_count, len(lamps))
    powered_lamps = 0
    for lamp in lamps:
        if any(True for _ in lamp.iter("link")):
            powered_lamps += 1
    check("allLampsWired", bool(lamps) and powered_lamps == len(lamps), powered_lamps)

    # Phase 3.3: lights and relays must be saved with their default-on state.
    lamps_on = 0
    for lamp in lamps:
        light_component = lamp.find("LightComponent")
        if light_component is not None and str(light_component.get("IsOn", "")).lower() == "true":
            lamps_on += 1
    check("allLampsLightComponentIsOn", bool(lamps) and lamps_on == len(lamps), lamps_on)
    relays = saved_items.get("relaycomponent", [])
    relays_on = 0
    for relay in relays:
        relay_component = relay.find("RelayComponent")
        if relay_component is not None and str(relay_component.get("IsOn", "")).lower() == "true":
            relays_on += 1
    check("allRelaysRelayComponentIsOn", bool(relays) and relays_on == len(relays), relays_on)
    expected_relay_count = int(((compiled_summary or {}).get("relays") or {}).get("relayCount") or 0)
    check("relayCountMatchesPlan", len(relays) == expected_relay_count,
          {"saved": len(relays), "expected": expected_relay_count})

    # Lamp spacing per hull, compared with the mined target from the compiler.
    hull_rects = [(_saved_rect(hull), hull.get("RoomName") or "") for hull in hulls]
    lamp_x_by_hull: dict[int, list[float]] = {}
    for lamp in lamps:
        lx, ly, lw, lh = _saved_rect(lamp)
        center = (lx + lw / 2.0, ly - lh / 2.0)
        for index, (hull_rect, _name) in enumerate(hull_rects):
            hx, hy, hw, hh = hull_rect
            if hx <= center[0] <= hx + hw and hy - hh <= center[1] <= hy:
                lamp_x_by_hull.setdefault(index, []).append(center[0])
                break
    lamp_gaps: list[float] = []
    for xs in lamp_x_by_hull.values():
        xs = sorted(xs)
        lamp_gaps.extend(second - first for first, second in zip(xs, xs[1:]) if second - first > 1)
    saved_lamp_spacing = float(statistics.median(lamp_gaps)) if lamp_gaps else None
    expected_spacing = float(((compiled_summary or {}).get("lighting") or {}).get("targetSpacing") or 240)
    check(
        "lampSpacingNearVanillaRule",
        saved_lamp_spacing is not None and 0.35 * expected_spacing <= saved_lamp_spacing <= 1.75 * expected_spacing,
        {"median": saved_lamp_spacing, "target": expected_spacing},
    )
    details["lampSpacingMedian"] = saved_lamp_spacing

    # Phase 3.3 ergonomics: floor machines sit on the hull floor; wall units sit
    # at human chest height above that floor.
    floor_prefabs = {
        "engine", "reactor1", "oxygenerator", "navterminal", "periscope",
        "fabricator", "deconstructor", "coilgunloader", "divingsuitlocker", "pump",
    }
    wall_prefabs = {"junctionbox", "medcabinet", "extinguisher", "relaycomponent"}
    floor_bad: list[str] = []
    wall_bad: list[str] = []
    junctions = saved_items.get("junctionbox", [])
    junction_rooms: list[str] = []
    for identifier, item_list in saved_items.items():
        for item in item_list:
            ix, iy, iw, ih = _saved_rect(item)
            center = (ix + iw / 2.0, iy - ih / 2.0)
            matching_hull = None
            for hull_rect, room_name in hull_rects:
                hx, hy, hw, hh = hull_rect
                if hx <= center[0] <= hx + hw and hy - hh <= center[1] <= hy:
                    matching_hull = (hull_rect, room_name)
                    break
            if matching_hull is None:
                continue
            (hx, hy, hw, hh), room_name = matching_hull
            hull_bottom = hy - hh
            if identifier in floor_prefabs:
                if abs((iy - ih) - hull_bottom) > 1:
                    floor_bad.append(f"{item.get('ID')}:{identifier} bottom={iy - ih} hull={hull_bottom}")
            elif identifier in wall_prefabs:
                if abs((iy - ih / 2.0) - (hull_bottom + 115)) > 1:
                    wall_bad.append(f"{item.get('ID')}:{identifier} y={iy - ih / 2.0}")
            if identifier == "junctionbox":
                junction_rooms.append(room_name)
    check("floorDevicesGroundedInSave", not floor_bad, floor_bad[:8])
    check("wallDevicesChestAlignedInSave", not wall_bad, wall_bad[:8])
    check("junctionBoxCountAtMost4", len(junctions) <= 4, len(junctions))
    check(
        "junctionBoxesInReactorRoom",
        all(("reactor" in room.lower() or "engineer" in room.lower() or "electrical" in room.lower())
            for room in junction_rooms),
        junction_rooms,
    )

    for identifier in (
        design_rules.get("extinguisherPrefab") or "extinguisher",
        design_rules.get("ammoPrefab") or "coilgunammobox",
        design_rules.get("lockerPrefab") or "divingsuitlocker",
    ):
        expected = expected_counts.get(identifier, 0)
        if expected:
            check(f"saved_{identifier}_count", len(saved_items.get(identifier, [])) == expected,
                  len(saved_items.get(identifier, [])))

    # Turret <-> periscope/loader links.
    coilguns = saved_items.get("coilgun", [])
    loaders = saved_items.get("coilgunloader", [])
    periscopes = saved_items.get("periscope", [])
    turret_links_ok = all(len((item.get("linked") or "").split(",")) >= 2 for item in coilguns) if coilguns else False
    loader_links_ok = all(bool(item.get("linked")) for item in loaders) if loaders else False
    periscope_links_ok = all(bool(item.get("linked")) for item in periscopes) if periscopes else False
    check("turretLinkedToAccessories", bool(coilguns) and turret_links_ok, [item.get("linked") for item in coilguns])
    check("loadersLinkedBackToTurret", bool(loaders) and loader_links_ok, [item.get("linked") for item in loaders])
    check("periscopesLinkedToTurret", bool(periscopes) and periscope_links_ok, [item.get("linked") for item in periscopes])

    # Waypoint graph and spawn types.
    spawn_counts: dict[str, int] = {}
    waypoint_ids = {wp.get("ID") for wp in waypoints}
    adjacency: dict[str, set[str]] = {wp.get("ID"): set() for wp in waypoints}
    for wp in waypoints:
        spawn = wp.get("spawn", "Path")
        spawn_counts[spawn] = spawn_counts.get(spawn, 0) + 1
        for key, value in wp.attrib.items():
            if not key.startswith("linkedto"):
                continue
            try:
                other = str(int(value))
            except ValueError:
                continue
            if other in waypoint_ids and other != wp.get("ID"):
                adjacency[wp.get("ID")].add(other)
                adjacency[other].add(wp.get("ID"))
    spawned_human = spawn_counts.get("Human", 0)
    check("humanSpawnPoints", spawned_human >= max(3, crew), spawned_human)
    details["spawnCounts"] = spawn_counts
    isolated = [node for node, neighbours in adjacency.items() if not neighbours]
    visited: set[str] = set()
    components = 0
    for node in adjacency:
        if node in visited:
            continue
        components += 1
        stack = [node]
        visited.add(node)
        while stack:
            current = stack.pop()
            for neighbour in adjacency[current]:
                if neighbour not in visited:
                    visited.add(neighbour)
                    stack.append(neighbour)
    check("waypointGraphConnected", components == 1 and not isolated,
          {"components": components, "isolated": isolated})
    details["waypointComponents"] = components

    # Door waypoints carry the door gap.
    door_waypoint_gaps = sum(1 for wp in waypoints if wp.get("gap"))
    check("doorWaypointsHaveGap", door_waypoint_gaps >= len(door_items), door_waypoint_gaps)

    # Phase 3 feature presence in the saved sub.
    if compiled_summary:
        expected_auto = compiled_summary.get("autoReactor")
        if expected_auto:
            for component in ("memorycomponent", "dividecomponent", "multiplycomponent"):
                check(f"saved_{component}_present", len(saved_items.get(component, [])) >= 1,
                      len(saved_items.get(component, [])))
        facilities = compiled_summary.get("facilities") or {}
        facility_ids = {item_id for ids in facilities.values() for item_id in ids}
        for identifier in ("coilgunloader", "divingsuitlocker", "fabricator", "deconstructor", "medcabinet"):
            expected = expected_counts.get(identifier, 0)
            if expected:
                check(f"saved_{identifier}_present", len(saved_items.get(identifier, [])) == expected,
                      len(saved_items.get(identifier, [])))

    report = {
        "ok": all(entry["ok"] for entry in checks),
        "autosave": str(path),
        "checks": checks,
        "details": details,
    }
    return report


def save_evidence(path: Path, output_dir: Path, stem: str = "scout") -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_copy = output_dir / f"autosave_{stem}.sub"
    text = read_sub_xml(path)
    raw_copy.write_bytes(path.read_bytes())
    xml_copy = output_dir / f"autosave_{stem}_extracted.xml"
    xml_copy.write_text(text, encoding="utf-8")
    return raw_copy, xml_copy
