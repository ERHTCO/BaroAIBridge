"""Deterministic SubBlueprint -> editor.build_batch compiler.

Pipeline:
  blueprint -> layout_solver (hulls + ballast balance)
            -> hull_sealer (armour, partitions, doors/hatches/ladders)
            -> item_packer (3-track placement; widen rooms until everything fits)
            -> wiring_router (junction boxes + power/control wires + automation)
            -> waypoint_builder (walkway graph + crew spawns)
            -> editor.build_batch JSON payload

Phase 3 additions:
  * every turret gets a periscope and a coilgunloader in its room; the turret
    item is linked to both (and the accessories are linked back to the turret)
  * airlock rooms get a powered divingsuitlocker
  * production rooms get fabricator + deconstructor + medcabinet
  * `auto_reactor_controller` automation adds two memorycomponents, a
    dividecomponent and a multiplycomponent plus the sampling/control wires,
    using the real 1.15.38.1 pins (reactor/junctionbox power_value_out).
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from typing import Any

from .blueprint_schema import BlueprintError, RoomSpec, SubBlueprint
from .design_rules import DesignRules, DesignRulesError, load_design_rules
from .hull_sealer import SealError, SealResult, seal_hulls
from .item_packer import DeviceSpec, PackError, Placement, item_size, pack_devices
from .layout_solver import (
    BALLAST_RATIO_MAX,
    BALLAST_RATIO_MIN,
    GRID_W,
    ROOM_MARGIN,
    Layout,
    LayoutError,
    solve_layout,
)
from .waypoint_builder import WaypointError, WaypointPlan, build_waypoints
from .wiring_router import (
    AutoReactorLink,
    LoadSpec,
    PowerPlan,
    RelayGroup,
    RelayPlan,
    TurretLink,
    WireResult,
    WiringError,
    plan_power,
    route_wires,
)

MAX_BATCH_REQUEST_BYTES = 64 * 1024
MAX_LAYOUT_ATTEMPTS = 14

# Devices automatically installed by room role.
ROLE_DEVICES: dict[str, tuple[tuple[str, str], ...]] = {
    "command": (("navterminal", "floor"),),
    "engineering": (
        ("reactor1", "floor"),
        ("oxygenerator", "floor"),
        ("supercapacitor", "floor"),
    ),
    "engine": (("engine", "floor"),),
    "corridor": (),
    "airlock": (),
    "ballast": (("pump", "floor"),),
    "production": (
        ("fabricator", "floor"),
        ("deconstructor", "floor"),
        ("medcabinet", "wall"),
    ),
    "medical": (("medcabinet", "wall"),),
    "weapon": (),
    "storage": (),
}

POWER_LOAD_ORDER = (
    ("engine", "power_in"),
    ("pump", "power_in"),
    ("oxygenerator", "power_in"),
    ("navterminal", "power_in"),
    ("supercapacitor", "power_in"),
    ("divingsuitlocker", "power_in"),
    ("fabricator", "power_in"),
    ("deconstructor", "power_in"),
)

REQUIRED_ITEM_PREFABS = {
    "reactor1",
    "pump",
    "engine",
    "oxygenerator",
    "navterminal",
    "supercapacitor",
    "coilgun",
    "coilgunloader",
    "periscope",
    "door",
    "hatch",
    "ladder",
    "lamp",
    "junctionbox",
    "wire",
    "divingsuitlocker",
    "fabricator",
    "deconstructor",
    "medcabinet",
    "memorycomponent",
    "dividecomponent",
    "multiplycomponent",
    "doorwbuttons",
    "hatchwbuttons",
    "coilgunammobox",
    "extinguisher",
    "relaycomponent",
}
REQUIRED_STRUCTURE_PREFABS = {"ff_x_wall", "ff_y_wall", "platform"}

AUTO_REACTOR_KINDS = {"auto_reactor_controller", "auto_reactor"}


class CompileError(ValueError):
    """Raised when a blueprint cannot be compiled into a valid build_batch."""


@dataclass
class CompiledSub:
    blueprint: SubBlueprint
    catalog: dict
    payload: dict
    layout: Layout
    seal: SealResult
    devices: tuple[DeviceSpec, ...]
    placements: dict[str, Placement]
    power_plan: PowerPlan
    wiring: WireResult
    waypoints: WaypointPlan
    turret_placements: dict[str, Placement]
    turret_links: tuple[TurretLink, ...]
    auto_reactor: AutoReactorLink | None
    relay_plan: RelayPlan
    facilities: dict[str, tuple[str, ...]]
    design_rules: DesignRules
    design_checks: dict[str, Any]
    errors: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "name": self.blueprint.meta.name,
            "crew": self.blueprint.meta.crew,
            "role": self.blueprint.meta.role,
            "hullCount": len(self.payload["hulls"]),
            "structureCount": len(self.payload["structures"]),
            "gapCount": len(self.payload["gaps"]),
            "itemCount": len(self.payload["items"]),
            "wireCount": len(self.payload["wires"]),
            "waypointCount": len(self.payload["waypoints"]),
            "ballastAreaRatio": self.layout.ballast_ratio,
            "totalHullArea": self.layout.total_hull_area,
            "ballastArea": self.layout.ballast_area,
            "shipWidth": self.layout.ship_width,
            "shipHeight": self.layout.ship_height,
            "waypointComponents": self.waypoints.component_count,
            "waypointLargestComponent": self.waypoints.largest_component,
            "isolatedWaypoints": list(self.waypoints.isolated),
            "spawnCounts": dict(self.waypoints.spawn_counts),
            "junctionBoxCount": len(self.power_plan.boxes),
            "junctionBoxes": [box.to_dict() for box in self.power_plan.boxes],
            "pinUsage": self.wiring.pin_usage,
            "turrets": [
                {
                    "turret": link.turret_id,
                    "periscope": link.periscope_id,
                    "loader": link.loader_id,
                    "room": link.room,
                }
                for link in self.turret_links
            ],
            "autoReactor": (
                {
                    "memory1": self.auto_reactor.memory_1,
                    "memory2": self.auto_reactor.memory_2,
                    "divider": self.auto_reactor.divider,
                    "multiplier": self.auto_reactor.multiplier,
                }
                if self.auto_reactor
                else None
            ),
            "relays": self.relay_plan.to_dict(),
            "powerDistribution": self.design_checks.get("powerDistribution", {}),
            "ergonomics": self.design_checks.get("ergonomics", {}),
            "facilities": {key: list(value) for key, value in self.facilities.items()},
            "designRules": self.design_rules.to_dict(),
            "passability": self.design_checks.get("passability", {}),
            "lighting": self.design_checks.get("lighting", {}),
            "survival": self.design_checks.get("survival", {}),
            "layout": self.layout.to_dict(),
            "seal": self.seal.to_dict(),
            "packing": {
                "placements": [placement.to_dict() for placement in self.placements.values()],
                "turretPlacements": [placement.to_dict() for placement in self.turret_placements.values()],
            },
            "wiring": self.wiring.to_dict(),
            "waypoints": self.waypoints.to_dict(),
            "requestBytes": len(json.dumps(self.payload, ensure_ascii=False).encode("utf-8")),
        }

    def to_dict(self) -> dict:
        return {
            "blueprint": self.blueprint.to_dict(),
            "payload": self.payload,
            "summary": self.summary(),
            "catalogItems": len(self.catalog.get("items", {})),
            "catalogStructures": len(self.catalog.get("structures", {})),
        }


def _validate_catalog(catalog: dict) -> None:
    items = catalog.get("items")
    structures = catalog.get("structures")
    if not isinstance(items, dict) or not isinstance(structures, dict):
        raise CompileError("vanilla catalog is missing items/structures tables")
    missing_items = sorted(REQUIRED_ITEM_PREFABS - set(items))
    missing_structures = sorted(REQUIRED_STRUCTURE_PREFABS - set(structures))
    if missing_items or missing_structures:
        raise CompileError(
            f"vanilla catalog is missing prefabs: items={missing_items}, structures={missing_structures}"
        )


def _device_id(room: RoomSpec, prefab: str) -> str:
    return f"{room.id}_{prefab}"


def _build_device_plan(
    blueprint: SubBlueprint, catalog: dict, rules: DesignRules
) -> tuple[list[DeviceSpec], dict[str, str], list[TurretLink], AutoReactorLink | None, dict[str, tuple[str, ...]]]:
    """Create all physical devices (rooms + turret accessories + automation)."""
    devices: list[DeviceSpec] = []
    role_items: dict[str, str] = {}
    facilities: dict[str, list[str]] = {}
    seen_roles: dict[str, str] = {}

    for room in blueprint.rooms:
        for prefab, track in ROLE_DEVICES.get(room.role, ()):
            device_id = _device_id(room, prefab)
            prefer_edge: str | None = None
            if prefab == "engine":
                deck_cols = sum(r.col_span for r in blueprint.rooms_on_deck(room.deck))
                left_space = room.col_start
                right_space = deck_cols - room.col_start - room.col_span
                prefer_edge = "left" if left_space <= right_space else "right"
            devices.append(
                DeviceSpec(
                    id=device_id,
                    prefab=prefab,
                    room=room.id,
                    track=track,
                    prefer_edge=prefer_edge,
                )
            )
            facilities.setdefault(room.id, []).append(device_id)
            semantic = {
                "reactor1": "reactor",
                "engine": "engine",
                "pump": "pump",
                "oxygenerator": "oxygenerator",
                "navterminal": "navterminal",
                "supercapacitor": "supercapacitor",
            }.get(prefab)
            if semantic:
                if semantic in seen_roles:
                    raise CompileError(
                        f"only one {prefab} ({semantic}) is supported, found in "
                        f"{seen_roles[semantic]!r} and {room.id!r}"
                    )
                seen_roles[semantic] = room.id
                role_items[semantic] = device_id

        # Airlock survival equipment.
        if room.role == "airlock":
            locker_id = _device_id(room, rules.locker_prefab)
            devices.append(
                DeviceSpec(id=locker_id, prefab=rules.locker_prefab, room=room.id, track="floor")
            )
            facilities.setdefault(room.id, []).append(locker_id)

        # Firefighting equipment next to the reactor/engineering room.
        if room.role == "engineering":
            extinguisher_id = _device_id(room, rules.extinguisher_prefab)
            devices.append(
                DeviceSpec(
                    id=extinguisher_id,
                    prefab=rules.extinguisher_prefab,
                    room=room.id,
                    track="wall",
                )
            )
            facilities.setdefault(room.id, []).append(extinguisher_id)

        # Vanilla-density ceiling lighting: one lamp every mined median spacing.
        # Keep lights local to their relay: at most four lamps per relay group.
        # Small rooms naturally get 1-2 lamps.
        lamp_count = max(
            1,
            min(4, int(math.ceil((room.col_span * GRID_W) / max(1, rules.lamp_spacing)))),
        )
        for index in range(lamp_count):
            lamp_id = f"lamp_{room.id}_{index + 1}"
            devices.append(
                DeviceSpec(
                    id=lamp_id,
                    prefab=rules.lamp_prefab,
                    room=room.id,
                    track="ceiling",
                    component_properties={"LightComponent.IsOn": True},
                )
            )
            facilities.setdefault(room.id, []).append(lamp_id)

    for required in ("reactor", "engine", "pump", "oxygenerator", "navterminal", "supercapacitor"):
        if required not in role_items:
            raise CompileError(f"blueprint is missing the room role that provides {required!r}")

    # Every turret gets its own periscope + loader in the same room, and the
    # turret item links to both (the loader has no electrical pin in 1.15.38.1).
    turret_links: list[TurretLink] = []
    for turret in blueprint.turrets:
        room = blueprint.room(turret.room)
        if room.deck != blueprint.deck_order()[0]:
            raise CompileError(f"turret {turret.id!r} must be mounted on the top deck")
        periscope_id = f"{turret.id}_periscope"
        loader_id = f"{turret.id}_loader"
        ammo_id = f"{turret.id}_ammobox"
        devices.append(
            DeviceSpec(
                id=periscope_id,
                prefab="periscope",
                room=room.id,
                track="floor",
                linked_to=(turret.id,),
            )
        )
        devices.append(
            DeviceSpec(
                id=loader_id,
                prefab="coilgunloader",
                room=room.id,
                track="floor",
                linked_to=(turret.id,),
            )
        )
        devices.append(
            DeviceSpec(
                id=ammo_id,
                prefab=rules.ammo_prefab,
                room=room.id,
                track="floor",
            )
        )
        facilities.setdefault(room.id, []).extend([periscope_id, loader_id, ammo_id])
        turret_links.append(
            TurretLink(
                turret_id=turret.id,
                periscope_id=periscope_id,
                loader_id=loader_id,
                room=room.id,
            )
        )

    # Automation macro: classic two-memory divide/multiply reactor controller.
    auto_flag = any(auto.kind in AUTO_REACTOR_KINDS for auto in blueprint.automation)
    auto_reactor: AutoReactorLink | None = None
    if auto_flag:
        reactor_room = blueprint.room(seen_roles["reactor"])
        auto_reactor = AutoReactorLink(
            memory_1="auto_memory_1",
            memory_2="auto_memory_2",
            divider="auto_divide",
            multiplier="auto_multiply",
        )
        for device_id, prefab in (
            (auto_reactor.memory_1, "memorycomponent"),
            (auto_reactor.memory_2, "memorycomponent"),
            (auto_reactor.divider, "dividecomponent"),
            (auto_reactor.multiplier, "multiplycomponent"),
        ):
            devices.append(DeviceSpec(id=device_id, prefab=prefab, room=reactor_room.id, track="wall"))
            facilities.setdefault(reactor_room.id, []).append(device_id)

    return devices, role_items, turret_links, auto_reactor, {k: tuple(v) for k, v in facilities.items()}


def _build_relay_plan(
    devices: list[DeviceSpec], rules: DesignRules
) -> RelayPlan:
    """Group ceiling lamps in fours behind wall-mounted relay components.

    Each relay feeds up to four lamps and reserves one power_out wire for the
    next relay, so every relay's power_out pin carries at most five wires.
    """
    lamps = [device for device in devices if device.prefab == rules.lamp_prefab]
    if not lamps:
        return RelayPlan(groups=())

    # Four lamps per relay. Because every room is capped at four lamps, each
    # relay stays in its room except for the small adjacent rooms (airlock +
    # ballast), whose tails are merged into one four-lamp relay group.
    relay_devices: list[DeviceSpec] = []
    groups: list[RelayGroup] = []
    chunk_index = 0
    for start in range(0, len(lamps), 4):
        chunk = lamps[start : start + 4]
        room_counts: dict[str, int] = {}
        first_room_index: dict[str, int] = {}
        for index, lamp in enumerate(chunk):
            room_counts[lamp.room] = room_counts.get(lamp.room, 0) + 1
            first_room_index.setdefault(lamp.room, index)
        room = max(
            room_counts,
            key=lambda room_id: (room_counts[room_id], -first_room_index[room_id]),
        )
        relay_id = f"relay_{chunk_index + 1}"
        chunk_index += 1
        relay_devices.append(
            DeviceSpec(
                id=relay_id,
                prefab="relaycomponent",
                room=room,
                track="wall",
                component_properties={"RelayComponent.IsOn": True},
            )
        )
        groups.append(
            RelayGroup(
                relay_id=relay_id,
                room=room,
                lamp_ids=tuple(lamp.id for lamp in chunk),
                next_relay_id=None,
            )
        )

    linked_groups = [
        RelayGroup(
            relay_id=group.relay_id,
            room=group.room,
            lamp_ids=group.lamp_ids,
            next_relay_id=groups[index + 1].relay_id if index + 1 < len(groups) else None,
        )
        for index, group in enumerate(groups)
    ]
    devices.extend(relay_devices)
    return RelayPlan(groups=tuple(linked_groups))


def _build_loads(
    devices: list[DeviceSpec],
    rules: DesignRules,
    relay_feed_id: str | None,
) -> list[LoadSpec]:
    by_prefab: dict[str, list[DeviceSpec]] = {}
    for device in devices:
        by_prefab.setdefault(device.prefab, []).append(device)
    loads: list[LoadSpec] = []
    load_order = list(POWER_LOAD_ORDER)
    load_order = [
        (rules.locker_prefab, "power_in") if prefab == "divingsuitlocker" else (prefab, pin)
        for prefab, pin in load_order
    ]
    for prefab, pin in load_order:
        for device in by_prefab.get(prefab, ()):
            loads.append(LoadSpec(id=device.id, prefab=prefab, pin=pin, room=device.room))
    # Lamps are fed by the relay cascade, not directly from junction boxes.
    # Only the first relay is a normal grid load.
    if relay_feed_id is not None:
        relay = next((device for device in devices if device.id == relay_feed_id), None)
        if relay is None:
            raise CompileError(f"relay feed device {relay_feed_id!r} is missing")
        loads.append(
            LoadSpec(
                id=relay.id,
                prefab="relaycomponent",
                pin="power_in",
                room=relay.room,
            )
        )
    if not loads:
        raise CompileError("no electrical loads in this blueprint")
    return loads


def _turret_placements(
    blueprint: SubBlueprint, layout: Layout, catalog: dict
) -> dict[str, Placement]:
    placements: dict[str, Placement] = {}
    by_room: dict[str, list] = {}
    for turret in blueprint.turrets:
        by_room.setdefault(turret.room, []).append(turret)
    for room_id, turrets in by_room.items():
        room = layout.room(room_id)
        width, height = item_size(catalog, turrets[0].prefab)
        count = len(turrets)
        usable = room.width - 2 * (ROOM_MARGIN + width / 2.0)
        if count > 1 and usable < 0:
            raise CompileError(f"turret room {room_id!r} is too narrow for {count} turrets")
        if count == 1:
            xs = [room.center_x]
        else:
            step = usable / (count - 1) if usable > 0 else 0
            start = room.left + ROOM_MARGIN + width / 2.0
            xs = [start + step * index for index in range(count)]
            if step < width + 24:
                raise CompileError(
                    f"turret room {room_id!r} cannot fit {count} turrets without overlap"
                )
        for turret, x in zip(turrets, xs):
            placements[turret.id] = Placement(
                id=turret.id,
                prefab=turret.prefab,
                room=turret.room,
                track="turret",
                x=round(x, 2),
                y=round(layout.ship_top + height / 2.0 - 8.0, 2),
                width=width,
                height=height,
                linked_to=(),
            )
    return placements


def _build_payload(
    layout: Layout,
    seal: SealResult,
    placements: dict[str, Placement],
    wires: WireResult,
    waypoints: WaypointPlan,
) -> dict:
    hulls = []
    for room in layout.rooms.values():
        hulls.append(
            {
                "id": room.id,
                "rect": {
                    "x": room.x,
                    "y": room.top,
                    "width": room.width,
                    "height": room.height,
                },
                "roomName": room.room_name,
            }
        )
    items = [sealed_item.to_payload() for sealed_item in seal.items]
    items.extend(placement.to_payload() for placement in placements.values())

    edge_map: dict[str, list[list[str]]] = {}
    for first, second in waypoints.edges:
        edge_map.setdefault(first, []).append([first, second])
    waypoint_payloads = []
    for waypoint in waypoints.waypoints:
        payload = {
            "id": waypoint.id,
            "position": {"x": waypoint.x, "y": waypoint.y},
            "spawnType": waypoint.spawn_type,
        }
        if waypoint.door_id:
            payload["doorId"] = waypoint.door_id
        if waypoint.id in edge_map:
            payload["connections"] = edge_map[waypoint.id]
        waypoint_payloads.append(payload)

    return {
        "hulls": hulls,
        "structures": [structure.to_payload() for structure in seal.structures],
        "gaps": [gap.to_payload() for gap in seal.gaps],
        "items": items,
        "wires": [wire.to_payload() for wire in wires.wires],
        "waypoints": waypoint_payloads,
    }


def _turret_min_widths(blueprint: SubBlueprint, catalog: dict) -> dict[str, int]:
    """Guarantee enough horizontal room for all turrets in a room."""
    by_room: dict[str, list] = {}
    for turret in blueprint.turrets:
        by_room.setdefault(turret.room, []).append(turret)
    required: dict[str, int] = {}
    for room_id, turrets in by_room.items():
        width, _ = item_size(catalog, turrets[0].prefab)
        count = len(turrets)
        needed = int(count * width + 2 * (ROOM_MARGIN + 16) + max(0, count - 1) * 24)
        required[room_id] = needed
    return required


def _design_checks(
    blueprint: SubBlueprint,
    layout: Layout,
    seal: SealResult,
    placements: dict[str, Placement],
    wiring: WireResult,
    rules: DesignRules,
    power_plan: PowerPlan,
    relay_plan: RelayPlan,
) -> dict[str, Any]:
    """Validate the Phase 3.2 passability / lighting / survival rules."""
    errors: list[str] = []
    door_connections = [connection for connection in blueprint.connections if connection.kind == "door"]
    hatch_connections = [connection for connection in blueprint.connections if connection.kind == "hatch"]
    sealed_doors = [item for item in seal.items if item.prefab == rules.horizontal_door_prefab]
    sealed_hatches = [item for item in seal.items if item.prefab == rules.vertical_hatch_prefab]
    platforms = [
        structure for structure in seal.structures if structure.prefab == rules.hatch_platform_prefab
    ]
    if len(sealed_doors) != len(door_connections):
        errors.append(f"button-door count {len(sealed_doors)} != door connection count {len(door_connections)}")
    if len(sealed_hatches) != len(hatch_connections):
        errors.append(f"button-hatch count {len(sealed_hatches)} != hatch connection count {len(hatch_connections)}")
    if len(platforms) != len(sealed_hatches):
        errors.append(f"platform count {len(platforms)} != hatch count {len(sealed_hatches)}")
    for platform in platforms:
        rect = platform.rect
        if rect["width"] != rules.hatch_platform_width or rect["height"] != rules.hatch_platform_height:
            errors.append(
                f"platform {platform.id} size {rect['width']}x{rect['height']} != "
                f"{rules.hatch_platform_width}x{rules.hatch_platform_height}"
            )
            break

    lamps = [placement for placement in placements.values() if placement.prefab == rules.lamp_prefab]
    lamp_by_room: dict[str, list[Placement]] = {}
    for lamp in lamps:
        lamp_by_room.setdefault(lamp.room, []).append(lamp)
    unlit_rooms = [room.id for room in blueprint.rooms if not lamp_by_room.get(room.id)]
    if unlit_rooms:
        errors.append(f"rooms without ceiling lamps: {unlit_rooms}")
    lamp_gaps: list[float] = []
    for room_id, room_lamps in lamp_by_room.items():
        xs = sorted(lamp.x for lamp in room_lamps)
        lamp_gaps.extend(second - first for first, second in zip(xs, xs[1:]) if second - first > 1)
    median_spacing = float(statistics.median(lamp_gaps)) if lamp_gaps else None
    if median_spacing is not None and not (0.35 * rules.lamp_spacing <= median_spacing <= 1.75 * rules.lamp_spacing):
        errors.append(
            f"median lamp spacing {median_spacing:.1f} outside reasonable range around "
            f"vanilla target {rules.lamp_spacing}"
        )
    unpowered_lamps = [
        lamp.id
        for lamp in lamps
        if wiring.pin_usage.get(lamp.id, {}).get("power", 0) != 1
    ]
    if unpowered_lamps:
        errors.append(f"lamps not powered by exactly one wire: {unpowered_lamps[:8]}")

    relays = [placement for placement in placements.values() if placement.prefab == "relaycomponent"]
    if len(relays) != relay_plan.relay_count:
        errors.append(f"relay count {len(relays)} != planned {relay_plan.relay_count}")
    for relay in relays:
        if relay.component_properties.get("RelayComponent.IsOn") is not True:
            errors.append(f"relay {relay.id} does not default to IsOn")
    for lamp in lamps:
        if lamp.component_properties.get("LightComponent.IsOn") is not True:
            errors.append(f"lamp {lamp.id} does not default to IsOn")

    # Power distribution: all main junction boxes centralized in engineering,
    # at most four, and no lamp may be wired directly to a junction box.
    hub_rooms = [room.id for room in blueprint.rooms if room.role == "engineering"]
    hub_room = hub_rooms[0] if hub_rooms else None
    junction_boxes = [placement for placement in placements.values() if placement.prefab == "junctionbox"]
    if len(junction_boxes) > 4:
        errors.append(f"main junction-box count {len(junction_boxes)} exceeds 4")
    misplaced_boxes = [box.id for box in junction_boxes if box.room != hub_room]
    if misplaced_boxes:
        errors.append(f"junction boxes not centralized in reactor room: {misplaced_boxes}")
    for wire in wiring.wires:
        first = placements.get(wire.from_item)
        second = placements.get(wire.to_item)
        if first is None or second is None:
            continue
        pair = {first.prefab, second.prefab}
        if "junctionbox" in pair and rules.lamp_prefab in pair:
            errors.append(f"lamp wired directly to junction box: {wire.id}")
            break
    for group in relay_plan.groups:
        expected_wires = group.wire_count
        actual_wires = wiring.pin_usage.get(group.relay_id, {}).get("power_out", 0)
        if actual_wires != expected_wires:
            errors.append(
                f"relay {group.relay_id} power_out wires {actual_wires} != expected {expected_wires}"
            )
        if expected_wires > 5:
            errors.append(f"relay {group.relay_id} power_out would exceed 5 wires")

    # Ergonomics: floor machinery sits on the deck, wall gear at chest height.
    floor_prefabs = {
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
    wall_prefabs = {"junctionbox", "medcabinet", "extinguisher", "relaycomponent"}
    ergonomic_errors: list[str] = []
    for placement in placements.values():
        room = layout.rooms.get(placement.room)
        if room is None:
            continue
        if placement.prefab in floor_prefabs:
            actual_bottom = placement.y - placement.height / 2.0
            if abs(actual_bottom - room.bottom) > 1.0:
                ergonomic_errors.append(
                    f"{placement.id} bottom {actual_bottom:.1f} != hull bottom {room.bottom}"
                )
        elif placement.prefab in wall_prefabs:
            expected_y = room.bottom + 115.0
            if abs(placement.y - expected_y) > 1.0:
                ergonomic_errors.append(
                    f"{placement.id} y {placement.y:.1f} != chest height {expected_y:.1f}"
                )
        elif placement.prefab == rules.lamp_prefab:
            expected_top = room.top - ROOM_MARGIN
            if abs(placement.top - expected_top) > 1.0:
                ergonomic_errors.append(
                    f"{placement.id} top {placement.top:.1f} != ceiling {expected_top:.1f}"
                )
    engines = [placement for placement in placements.values() if placement.prefab == "engine"]
    for engine in engines:
        room = layout.rooms.get(engine.room)
        if room is None:
            continue
        edge_distance = min(engine.left - room.left, room.right - engine.right)
        if edge_distance > 32:
            ergonomic_errors.append(f"engine {engine.id} is not near an outer hull edge ({edge_distance:.1f}px)")
    errors.extend(ergonomic_errors)

    extinguishers = [
        placement for placement in placements.values() if placement.prefab == rules.extinguisher_prefab
    ]
    engineering_rooms = [room.id for room in blueprint.rooms if room.role == "engineering"]
    extinguisher_rooms = {placement.room for placement in extinguishers}
    missing_extinguishers = [room_id for room_id in engineering_rooms if room_id not in extinguisher_rooms]
    if missing_extinguishers:
        errors.append(f"engineering rooms without extinguisher: {missing_extinguishers}")

    ammo_boxes = [placement for placement in placements.values() if placement.prefab == rules.ammo_prefab]
    for turret in blueprint.turrets:
        ammo_id = f"{turret.id}_ammobox"
        if ammo_id not in placements:
            errors.append(f"turret {turret.id} has no ammunition box placement")

    lockers = [placement for placement in placements.values() if placement.prefab == rules.locker_prefab]
    airlock_rooms = [room.id for room in blueprint.rooms if room.role == "airlock"]
    locker_rooms = {placement.room for placement in lockers}
    missing_lockers = [room_id for room_id in airlock_rooms if room_id not in locker_rooms]
    if missing_lockers:
        errors.append(f"airlock rooms without diving suit locker: {missing_lockers}")

    checks = {
        "ok": not errors,
        "errors": errors,
        "passability": {
            "horizontalDoorPrefab": rules.horizontal_door_prefab,
            "verticalHatchPrefab": rules.vertical_hatch_prefab,
            "doorCount": len(sealed_doors),
            "hatchCount": len(sealed_hatches),
            "platformPrefab": rules.hatch_platform_prefab,
            "platformCount": len(platforms),
            "platformWidth": rules.hatch_platform_width,
            "platformHeight": rules.hatch_platform_height,
            "allHatchesHavePlatform": len(platforms) == len(sealed_hatches),
        },
        "lighting": {
            "lampPrefab": rules.lamp_prefab,
            "lampCount": len(lamps),
            "rooms": {room_id: len(room_lamps) for room_id, room_lamps in lamp_by_room.items()},
            "targetSpacing": rules.lamp_spacing,
            "medianSpacing": median_spacing,
            "allLampsPowered": not unpowered_lamps,
            "lampIsOn": all(
                lamp.component_properties.get("LightComponent.IsOn") is True for lamp in lamps
            ),
        },
        "powerDistribution": {
            "junctionBoxCount": len(junction_boxes),
            "junctionBoxRooms": sorted({box.room for box in junction_boxes}),
            "centralizedInReactorRoom": not misplaced_boxes,
            "relayCount": relay_plan.relay_count,
            "relayPlan": relay_plan.to_dict(),
            "lampsWiredDirectlyToJunctionBox": 0,
        },
        "ergonomics": {
            "floorDevicesBottomAligned": not any("bottom" in error for error in ergonomic_errors),
            "wallDevicesChestAligned": not any("chest" in error for error in ergonomic_errors),
            "lampsCeilingAligned": not any("ceiling" in error for error in ergonomic_errors),
            "enginesAtOuterEdge": not any("outer hull edge" in error for error in ergonomic_errors),
            "errors": ergonomic_errors,
        },
        "survival": {
            "extinguisherPrefab": rules.extinguisher_prefab,
            "extinguisherCount": len(extinguishers),
            "extinguisherRooms": sorted(extinguisher_rooms),
            "ammoPrefab": rules.ammo_prefab,
            "ammoCount": len(ammo_boxes),
            "lockerPrefab": rules.locker_prefab,
            "lockerCount": len(lockers),
            "lockerRooms": sorted(locker_rooms),
        },
    }
    return checks


def compile_blueprint(
    blueprint: SubBlueprint | dict,
    catalog: dict,
    design_rules: DesignRules | None = None,
) -> CompiledSub:
    if isinstance(blueprint, dict):
        blueprint = SubBlueprint.from_dict(blueprint)
    _validate_catalog(catalog)
    try:
        rules = design_rules or load_design_rules(catalog=catalog)
    except DesignRulesError as exc:
        raise CompileError(str(exc)) from exc

    devices, role_items, turret_links, auto_reactor, facilities = _build_device_plan(blueprint, catalog, rules)
    relay_plan = _build_relay_plan(devices, rules)
    for group in relay_plan.groups:
        facilities.setdefault(group.room, [])
        facilities[group.room] = tuple(list(facilities.get(group.room, ())) + [group.relay_id])
    loads = _build_loads(devices, rules, relay_plan.first_id if relay_plan.groups else None)
    hub_room = next(room.id for room in blueprint.rooms if room.role == "engineering")
    room_order = [room.id for deck in blueprint.deck_order() for room in blueprint.rooms_on_deck(deck)]
    # All main junction boxes are centralized in the reactor/engineering room.
    box_rooms = [hub_room]
    power_plan = plan_power(loads, room_order, hub_room, catalog, box_rooms=box_rooms)
    for box in power_plan.boxes:
        devices.append(DeviceSpec(id=box.id, prefab="junctionbox", room=box.room, track="wall"))
        facilities.setdefault(box.room, [])
        facilities[box.room] = tuple(list(facilities.get(box.room, ())) + [box.id])

    min_widths: dict[str, int] = dict(_turret_min_widths(blueprint, catalog))
    layout: Layout | None = None
    seal: SealResult | None = None
    placements: dict[str, Placement] = {}
    for attempt in range(1, MAX_LAYOUT_ATTEMPTS + 1):
        try:
            candidate_layout = solve_layout(blueprint, min_widths)
            candidate_seal = seal_hulls(blueprint, candidate_layout, rules)
            packed = pack_devices(candidate_layout, devices, candidate_seal.exclusions, catalog)
        except (LayoutError, SealError, PackError) as exc:
            raise CompileError(f"layout attempt {attempt} failed: {exc}") from exc
        if packed.ok:
            layout = candidate_layout
            seal = candidate_seal
            placements = dict(packed.placements)
            break
        updated = dict(min_widths)
        for room_id, required in packed.overflow.items():
            updated[room_id] = max(updated.get(room_id, 0), required)
        if updated == min_widths:
            raise CompileError(f"item packing overflow cannot be resolved: {packed.overflow}")
        min_widths = updated
    if layout is None or seal is None:
        raise CompileError(f"could not fit all items after {MAX_LAYOUT_ATTEMPTS} layout attempts")

    turret_placements = _turret_placements(blueprint, layout, catalog)
    # Attach the turret's linked accessories (periscope + loader).
    for link in turret_links:
        turret = turret_placements[link.turret_id]
        placements[link.turret_id] = turret  # turret already in turret_placements
    all_placements = dict(placements)
    all_placements.update(turret_placements)

    # Link turrets to their accessories (payload uses Placement.linked_to).
    linked_turrets: dict[str, Placement] = {}
    for link in turret_links:
        base = turret_placements[link.turret_id]
        linked_turrets[link.turret_id] = Placement(
            id=base.id,
            prefab=base.prefab,
            room=base.room,
            track=base.track,
            x=base.x,
            y=base.y,
            width=base.width,
            height=base.height,
            linked_to=tuple(
                item_id
                for item_id in (link.periscope_id, link.loader_id)
                if item_id is not None
            ),
        )
    all_placements.update(linked_turrets)
    turret_placements = linked_turrets

    try:
        wiring = route_wires(
            blueprint,
            all_placements,
            power_plan,
            role_items,
            catalog,
            turrets=turret_links,
            auto_reactor=auto_reactor,
            relay_plan=relay_plan,
        )
        waypoints = build_waypoints(blueprint, layout, seal.connections)
    except (WiringError, WaypointError) as exc:
        raise CompileError(str(exc)) from exc

    design_checks = _design_checks(
        blueprint, layout, seal, all_placements, wiring, rules, power_plan, relay_plan
    )
    if not design_checks["ok"]:
        raise CompileError("Phase 3.2 design validation failed: " + "; ".join(design_checks["errors"]))

    payload = _build_payload(layout, seal, all_placements, wiring, waypoints)
    request_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    if request_bytes > MAX_BATCH_REQUEST_BYTES:
        raise CompileError(
            f"build_batch payload is {request_bytes} bytes, exceeds the {MAX_BATCH_REQUEST_BYTES} byte request limit"
        )

    compiled = CompiledSub(
        blueprint=blueprint,
        catalog=catalog,
        payload=payload,
        layout=layout,
        seal=seal,
        devices=tuple(devices),
        placements=placements,
        power_plan=power_plan,
        wiring=wiring,
        waypoints=waypoints,
        turret_placements=turret_placements,
        turret_links=tuple(turret_links),
        auto_reactor=auto_reactor,
        relay_plan=relay_plan,
        facilities=facilities,
        design_rules=rules,
        design_checks=design_checks,
    )

    if not (BALLAST_RATIO_MIN <= layout.ballast_ratio <= BALLAST_RATIO_MAX):
        raise CompileError(f"ballast ratio {layout.ballast_ratio:.4f} outside [0.08, 0.13]")
    if len(wiring.wires) == 0:
        raise CompileError("no wires were routed")
    if waypoints.component_count != 1 or waypoints.isolated:
        raise CompileError("waypoint graph is not fully connected")
    if waypoints.human_spawn_count < max(3, blueprint.meta.crew):
        raise CompileError(
            f"only {waypoints.human_spawn_count} Human spawn points for {blueprint.meta.crew} crew"
        )
    return compiled
