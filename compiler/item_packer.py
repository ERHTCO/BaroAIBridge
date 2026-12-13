"""Three-track deterministic item packing for each hull.

Tracks:
  floor   - large equipment: reactor, engine, pump, supercapacitor, junctionbox
  wall    - wall-mounted devices: navterminal, periscope, oxygen generator
  ceiling - lamps

Door openings exclude +-64 px around the door centre and ladder/hatch shafts
exclude +-48 px around the ladder centre.  If equipment does not fit, the packer
reports the required minimum room width so the compiler can widen the room and
re-solve the whole layout before trying again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .blueprint_schema import SubBlueprint
from .hull_sealer import Exclusion
from .layout_solver import ROOM_MARGIN, Layout, RoomRect

TRACK_ORDER = {"floor": 0, "wall": 1, "ceiling": 2}
TRACK_NAMES = tuple(TRACK_ORDER)
ITEM_GAP = 8
SCAN_STEP = 8
# Ergonomics: floor machines stand directly on the hull floor; wall units are
# mounted at human chest height above the same floor. Ceiling lamps stay high.
WALL_CHEST_HEIGHT = 115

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
    "supercapacitor",
    "battery",
    "junctionbox",
}
WALL_PREFABS = {"medcabinet", "extinguisher", "relaycomponent"}
CEILING_PREFABS = {"lamp"}


class PackError(ValueError):
    """Raised when an item cannot be packed or a prefab is missing."""


@dataclass(frozen=True)
class DeviceSpec:
    id: str
    prefab: str
    room: str
    track: str
    linked_to: tuple[str, ...] = ()
    prefer_edge: str | None = None
    component_properties: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.track not in TRACK_ORDER:
            raise PackError(f"device {self.id!r}: unknown track {self.track!r}")
        if self.prefer_edge not in (None, "left", "right"):
            raise PackError(f"device {self.id!r}: unknown preferred edge {self.prefer_edge!r}")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "prefab": self.prefab,
            "room": self.room,
            "track": self.track,
            "linkedTo": list(self.linked_to),
            "preferEdge": self.prefer_edge,
            "componentProperties": dict(self.component_properties),
        }


@dataclass(frozen=True)
class Placement:
    id: str
    prefab: str
    room: str
    track: str
    x: float
    y: float
    width: int
    height: int
    linked_to: tuple[str, ...] = ()
    component_properties: dict = field(default_factory=dict)

    @property
    def left(self) -> float:
        return self.x - self.width / 2.0

    @property
    def right(self) -> float:
        return self.x + self.width / 2.0

    @property
    def bottom(self) -> float:
        return self.y - self.height / 2.0

    @property
    def top(self) -> float:
        return self.y + self.height / 2.0

    def to_payload(self) -> dict:
        payload = {"id": self.id, "prefab": self.prefab, "position": {"x": self.x, "y": self.y}}
        if self.linked_to:
            payload["linkedTo"] = list(self.linked_to)
        if self.component_properties:
            payload["componentProperties"] = dict(self.component_properties)
        return payload

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "prefab": self.prefab,
            "room": self.room,
            "track": self.track,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "linkedTo": list(self.linked_to),
            "componentProperties": dict(self.component_properties),
        }


@dataclass
class PackResult:
    placements: dict[str, Placement] = field(default_factory=dict)
    overflow: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.overflow

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "overflow": dict(self.overflow),
            "placements": [placement.to_dict() for placement in self.placements.values()],
        }


def item_size(catalog: dict, prefab: str) -> tuple[int, int]:
    record = catalog.get("items", {}).get(prefab)
    if record is None:
        raise PackError(f"prefab {prefab!r} not found in vanilla catalog")
    width = int(record.get("render_width") or 0)
    height = int(record.get("render_height") or 0)
    if width <= 0 or height <= 0:
        raise PackError(f"prefab {prefab!r} has invalid render size {width}x{height}")
    return width, height


def item_pins(catalog: dict, prefab: str) -> dict[str, dict]:
    record = catalog.get("items", {}).get(prefab)
    if record is None:
        raise PackError(f"prefab {prefab!r} not found in vanilla catalog")
    return {pin["name"]: pin for pin in record.get("connections", [])}


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], gap: float = 0.0) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return not (
        ax1 + gap <= bx0
        or bx1 + gap <= ax0
        or ay1 + gap <= by0
        or by1 + gap <= ay0
    )


def _track_center_y(room: RoomRect, track: str, height: int) -> float:
    inner_top = room.top - ROOM_MARGIN
    if track == "floor":
        return _floor_center_y(room, height)
    if track == "wall":
        # Wall-mounted devices (junction box, med cabinet, extinguisher, relay)
        # sit at human chest height measured from the same floor.
        return room.bottom + WALL_CHEST_HEIGHT
    return inner_top - height / 2.0


def _floor_center_y(room: RoomRect, height: int) -> float:
    """Return the centre Y that puts an item's bottom exactly on the deck."""
    return room.bottom + height / 2.0


def _pack_room(
    room: RoomRect,
    devices: list[DeviceSpec],
    exclusions: tuple[Exclusion, ...],
    catalog: dict,
) -> list[Placement] | None:
    inner_left = room.left + ROOM_MARGIN
    inner_right = room.right - ROOM_MARGIN
    inner_bottom = room.bottom + ROOM_MARGIN
    inner_top = room.top - ROOM_MARGIN
    if inner_right <= inner_left or inner_top <= inner_bottom:
        return None

    placed: list[Placement] = []
    placed_rects: list[tuple[float, float, float, float]] = []

    sized: list[tuple[DeviceSpec, int, int]] = []
    for device in devices:
        width, height = item_size(catalog, device.prefab)
        sized.append((device, width, height))

    def free_at(x: float, width: int, bottom: float, top: float) -> bool:
        left = x - width / 2.0
        right = x + width / 2.0
        if left < inner_left - 1e-6 or right > inner_right + 1e-6:
            return False
        if bottom < inner_bottom - 1e-6 or top > inner_top + 1e-6:
            return False
        if any(
            not (right <= exclusion.center_x - exclusion.radius or left >= exclusion.center_x + exclusion.radius)
            for exclusion in exclusions
        ):
            return False
        rect = (left, bottom, right, top)
        return not any(_rects_overlap(rect, other, ITEM_GAP) for other in placed_rects)

    others = [entry for entry in sized if entry[0].track != "ceiling"]
    others.sort(key=lambda entry: (TRACK_ORDER[entry[0].track], -entry[1], entry[0].id))

    for device, width, height in others:
        center_y = _track_center_y(room, device.track, height)
        top = center_y + height / 2.0
        bottom = center_y - height / 2.0
        if top > inner_top + 1e-6:
            return None
        if device.track != "floor" and bottom < inner_bottom - 1e-6:
            return None
        left_bound = inner_left + width / 2.0
        right_bound = inner_right - width / 2.0
        if right_bound < left_bound - 1e-6:
            return None
        x = right_bound if device.prefer_edge == "right" else left_bound
        step = -SCAN_STEP if device.prefer_edge == "right" else SCAN_STEP
        found = False
        while (x >= left_bound - 1e-6) if device.prefer_edge == "right" else (x <= right_bound + 1e-6):
            left = x - width / 2.0
            right = x + width / 2.0
            blocked = any(
                not (right <= exclusion.center_x - exclusion.radius or left >= exclusion.center_x + exclusion.radius)
                for exclusion in exclusions
            )
            if blocked:
                x += step
                continue
            rect = (left, bottom, right, top)
            if any(_rects_overlap(rect, other, ITEM_GAP) for other in placed_rects):
                x += step
                continue
            placement = Placement(
                id=device.id,
                prefab=device.prefab,
                room=room.id,
                track=device.track,
                x=round(x, 2),
                y=round(center_y, 2),
                width=width,
                height=height,
                linked_to=device.linked_to,
                component_properties=dict(device.component_properties),
            )
            placed.append(placement)
            placed_rects.append(rect)
            found = True
            break
        if not found:
            return None

    # Ceiling lamps are placed last so they can use the remaining ceiling gaps
    # left by wall equipment, then distributed as evenly as the room allows.
    ceiling = sorted(
        (entry for entry in sized if entry[0].track == "ceiling"),
        key=lambda entry: entry[0].id,
    )
    if ceiling:
        n = len(ceiling)
        if n == 1:
            target_xs = [(inner_left + inner_right) / 2.0]
        else:
            margin = ceiling[0][1] / 2.0
            first = inner_left + margin
            last = inner_right - margin
            step = (last - first) / (n - 1)
            target_xs = [first + step * index for index in range(n)]
        for (device, width, height), target_x in zip(ceiling, target_xs):
            center_y = _track_center_y(room, "ceiling", height)
            bottom = center_y - height / 2.0
            top = center_y + height / 2.0
            max_offset = max(abs(inner_right - target_x), abs(target_x - inner_left))
            candidates = [0.0]
            offset = SCAN_STEP
            while offset <= max_offset:
                candidates.extend([offset, -offset])
                offset += SCAN_STEP
            found = None
            for candidate_offset in candidates:
                x = target_x + candidate_offset
                if free_at(x, width, bottom, top):
                    found = x
                    break
            if found is None:
                return None
            placement = Placement(
                id=device.id,
                prefab=device.prefab,
                room=room.id,
                track=device.track,
                x=round(found, 2),
                y=round(center_y, 2),
                width=width,
                height=height,
                linked_to=device.linked_to,
                component_properties=dict(device.component_properties),
            )
            placed.append(placement)
            placed_rects.append((found - width / 2.0, bottom, found + width / 2.0, top))
    return placed


def pack_devices(
    layout: Layout,
    devices: Iterable[DeviceSpec],
    exclusions: dict[str, tuple[Exclusion, ...]],
    catalog: dict,
) -> PackResult:
    by_room: dict[str, list[DeviceSpec]] = {}
    for device in devices:
        if device.room not in layout.rooms:
            raise PackError(f"device {device.id!r} references unknown room {device.room!r}")
        by_room.setdefault(device.room, []).append(device)

    result = PackResult()
    for room_id, room_devices in by_room.items():
        room = layout.rooms[room_id]
        packed = _pack_room(room, room_devices, exclusions.get(room_id, ()), catalog)
        if packed is None:
            widest = max(item_size(catalog, device.prefab)[0] for device in room_devices)
            # Grow incrementally: a huge jump here makes the iterative layout
            # solver pad the other deck and balloon the whole ship.
            required = int(room.width + max(64, widest // 2))
            result.overflow[room_id] = required
            continue
        for placement in packed:
            if placement.id in result.placements:
                raise PackError(f"duplicate placement id: {placement.id!r}")
            result.placements[placement.id] = placement
    return result
