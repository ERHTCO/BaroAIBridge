"""Automatic hull sealing: outer armour, partitions/decks, doors/hatches/ladders.

The sealer works purely from the solved room rectangles and the logical
connections of the blueprint:

  * outer shell -> ff_x_wall / ff_y_wall armour around the whole ship
  * deck floor -> wall between the two decks, with an opening per hatch
  * room partitions -> wall segments, with an opening per door
  * door connection  -> `door` item + vertical Gap (isHorizontal=True)
  * hatch connection -> `hatch` item + horizontal Gap (isHorizontal=False)
                        + a stack of `ladder` items through both decks

It also returns the exclusion x-intervals (door +-64 px, ladder +-48 px) that
item_packer uses to keep equipment away from openings.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .blueprint_schema import BlueprintError, ConnectionSpec, SubBlueprint
from .design_rules import DesignRules, load_design_rules
from .layout_solver import (
    GRID_H,
    ROOM_MARGIN,
    WALL_HALF,
    WALL_THICKNESS,
    Layout,
    RoomRect,
)

DOOR_HEIGHT = 208
DOOR_WIDTH = 24
DOOR_FLOOR_OFFSET = WALL_HALF + DOOR_HEIGHT // 2  # 120 px above deck bottom
DOOR_EXCLUSION_RADIUS = 64
LADDER_EXCLUSION_RADIUS = 48
HATCH_WIDTH = 128
HATCH_HEIGHT = 49

REQUIRED_STRUCTURE_PREFABS = ("ff_x_wall", "ff_y_wall")


class SealError(ValueError):
    """Raised when the hull shell cannot be generated."""


@dataclass(frozen=True)
class StructureSpec:
    id: str
    prefab: str
    rect: dict

    def to_payload(self) -> dict:
        return {"id": self.id, "prefab": self.prefab, "rect": dict(self.rect)}


@dataclass(frozen=True)
class GapSpec:
    id: str
    rect: dict
    is_horizontal: bool

    def to_payload(self) -> dict:
        return {"id": self.id, "rect": dict(self.rect), "isHorizontal": self.is_horizontal}


@dataclass(frozen=True)
class SealedItem:
    id: str
    prefab: str
    position: dict
    linked_to: tuple[str, ...] = ()

    def to_payload(self) -> dict:
        payload = {"id": self.id, "prefab": self.prefab, "position": dict(self.position)}
        if self.linked_to:
            payload["linkedTo"] = list(self.linked_to)
        return payload


@dataclass(frozen=True)
class Exclusion:
    center_x: float
    radius: float
    kind: str
    connection_id: str


@dataclass(frozen=True)
class SealedConnection:
    id: str
    kind: str
    a: str
    b: str
    deck: str
    upper_room: str | None
    lower_room: str | None
    x: float
    y: float
    door_id: str | None = None
    hatch_id: str | None = None
    gap_id: str = ""
    ladder_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "a": self.a,
            "b": self.b,
            "deck": self.deck,
            "upperRoom": self.upper_room,
            "lowerRoom": self.lower_room,
            "x": self.x,
            "y": self.y,
            "doorId": self.door_id,
            "hatchId": self.hatch_id,
            "gapId": self.gap_id,
            "ladderIds": list(self.ladder_ids),
        }


@dataclass(frozen=True)
class SealResult:
    structures: tuple[StructureSpec, ...]
    gaps: tuple[GapSpec, ...]
    items: tuple[SealedItem, ...]
    connections: dict[str, SealedConnection]
    exclusions: dict[str, tuple[Exclusion, ...]]
    outer_wall_count: int
    partition_count: int
    floor_count: int
    platform_count: int

    def to_dict(self) -> dict:
        return {
            "structures": [s.to_payload() for s in self.structures],
            "gaps": [g.to_payload() for g in self.gaps],
            "items": [i.to_payload() for i in self.items],
            "connections": {k: v.to_dict() for k, v in self.connections.items()},
            "exclusions": {
                k: [{"centerX": e.center_x, "radius": e.radius, "kind": e.kind, "connectionId": e.connection_id} for e in v]
                for k, v in self.exclusions.items()
            },
            "outerWallCount": self.outer_wall_count,
            "partitionCount": self.partition_count,
            "floorCount": self.floor_count,
            "platformCount": self.platform_count,
        }


def _int_rect(x: float, y: float, width: float, height: float) -> dict:
    return {"x": int(round(x)), "y": int(round(y)), "width": int(round(width)), "height": int(round(height))}


def _door_geometry(center_x: float, center_y: float) -> tuple[dict, dict]:
    # Matches Item(ItemPrefab, Vector2) for the 24x208 px door: int truncation.
    rect_x = int(center_x - 12.25)
    rect_y = int(center_y + 104.0)
    gap_rect = _int_rect(rect_x, rect_y, DOOR_WIDTH, DOOR_HEIGHT)
    item_pos = {"x": center_x, "y": center_y}
    return item_pos, gap_rect


def _hatch_geometry(center_x: float, center_y: float) -> tuple[dict, dict]:
    rect_x = int(center_x - HATCH_WIDTH / 2.0)
    rect_y = int(center_y + HATCH_HEIGHT / 2.0)
    gap_rect = _int_rect(rect_x, rect_y, HATCH_WIDTH, HATCH_HEIGHT)
    item_pos = {"x": center_x, "y": center_y}
    return item_pos, gap_rect


def _ladder_span(span: float, ladder_height: int) -> list[float]:
    """Return deterministic ladder centre y positions covering a vertical span."""
    step = max(32, ladder_height - 16)
    start = -span / 2.0 + ladder_height / 2.0
    centres: list[float] = []
    y = start
    while y <= span / 2.0 - ladder_height / 2.0 + 1e-6:
        centres.append(round(y))
        y += step
    if not centres:
        centres.append(0.0)
    return centres


def _largest_free_segment(room, exclusions: list[tuple[float, float]]) -> float:
    """Largest contiguous x interval inside a room after full-height [start, end] exclusions."""
    left = room.left + ROOM_MARGIN
    right = room.right - ROOM_MARGIN
    intervals = [(max(left, start), min(right, end)) for start, end in exclusions]
    intervals = [(a, b) for a, b in intervals if b > a]
    intervals.sort()
    cursor = left
    largest = 0.0
    for a, b in intervals:
        if a > cursor:
            largest = max(largest, a - cursor)
        cursor = max(cursor, b)
    largest = max(largest, right - cursor)
    return largest


def _choose_hatch_x(blueprint: SubBlueprint, layout: Layout, conn: ConnectionSpec) -> float:
    """Choose a hatch x that does not split the lower room into unusable pieces.

    Centering the hatch in the overlap can place the ladder exclusion in the
    middle of a room and make a large device (e.g. the 659 px engine) unfittable.
    We instead evaluate the two overlap-edge candidates and pick the one that
    leaves the largest contiguous floor segment in the lower room.
    """
    room_a = layout.room(conn.a)
    room_b = layout.room(conn.b)
    upper_room = room_a if room_a.deck_index < room_b.deck_index else room_b
    lower_room = room_b if upper_room is room_a else room_a
    overlap_left = max(room_a.left, room_b.left)
    overlap_right = min(room_a.right, room_b.right)
    overlap_width = overlap_right - overlap_left
    if overlap_width < HATCH_WIDTH + WALL_THICKNESS:
        raise SealError(
            f"hatch {conn.id!r}: rooms only overlap by {overlap_width}px, need at least "
            f"{HATCH_WIDTH + WALL_THICKNESS}px for a hatch opening"
        )
    edge_inset = HATCH_WIDTH + WALL_HALF
    if overlap_width < edge_inset * 2:
        candidates = [round((overlap_left + overlap_right) / 2.0)]
    else:
        candidates = [round(overlap_left + edge_inset), round(overlap_right - edge_inset)]

    # Door exclusions already present in the lower room.
    lower_deck = layout.deck(lower_room.deck)
    door_exclusions: list[tuple[float, float]] = []
    for other in blueprint.connections:
        if other.kind != "door" or lower_room.id not in (other.a, other.b):
            continue
        other_a = layout.room(other.a)
        other_b = layout.room(other.b)
        left_room = other_a if other_a.left <= other_b.left else other_b
        boundary = left_room.right
        door_exclusions.append((boundary - DOOR_EXCLUSION_RADIUS, boundary + DOOR_EXCLUSION_RADIUS))

    def score(x: float) -> tuple[float, float]:
        exclusions = list(door_exclusions)
        exclusions.append((x - LADDER_EXCLUSION_RADIUS, x + LADDER_EXCLUSION_RADIUS))
        return (_largest_free_segment(lower_room, exclusions), -abs(x - lower_room.center_x))

    return max(candidates, key=score)


def seal_hulls(
    blueprint: SubBlueprint,
    layout: Layout,
    design_rules: DesignRules | None = None,
) -> SealResult:
    rules = design_rules or load_design_rules()
    # ---- outer shell -------------------------------------------------
    structures: list[StructureSpec] = []
    gaps: list[GapSpec] = []
    items: list[SealedItem] = []
    connections: dict[str, SealedConnection] = {}
    exclusions: dict[str, list[Exclusion]] = {room.id: [] for room in blueprint.rooms}
    platform_count = 0

    left, right = layout.ship_left, layout.ship_right
    top, bottom = layout.ship_top, layout.ship_bottom
    width = layout.ship_width
    height = layout.ship_height
    th = WALL_THICKNESS

    structures.extend(
        [
            StructureSpec("wall_outer_top", "ff_x_wall", _int_rect(left - th, top + th, width + 2 * th, th)),
            StructureSpec("wall_outer_bottom", "ff_x_wall", _int_rect(left - th, bottom, width + 2 * th, th)),
            StructureSpec("wall_outer_left", "ff_y_wall", _int_rect(left - th, top + th, th, height + 2 * th)),
            StructureSpec("wall_outer_right", "ff_y_wall", _int_rect(right, top + th, th, height + 2 * th)),
        ]
    )
    outer_wall_count = 4

    # ---- deck floors with hatch openings ------------------------------
    hatch_connections: list[ConnectionSpec] = []
    door_connections: list[ConnectionSpec] = []
    for conn in blueprint.connections:
        if conn.kind == "door":
            door_connections.append(conn)
        else:
            hatch_connections.append(conn)

    floor_count = 0
    for deck_index in range(len(layout.decks) - 1):
        upper_deck = layout.decks[deck_index]
        lower_deck = layout.decks[deck_index + 1]
        boundary_y = upper_deck.bottom
        openings: list[tuple[float, float]] = []
        for conn in hatch_connections:
            room_a = layout.room(conn.a)
            room_b = layout.room(conn.b)
            upper_room = room_a if room_a.deck_index < room_b.deck_index else room_b
            lower_room = room_b if upper_room is room_a else room_a
            if upper_room.deck_index != deck_index or lower_room.deck_index != deck_index + 1:
                continue
            hatch_x = _choose_hatch_x(blueprint, layout, conn)
            overlap_left = hatch_x - HATCH_WIDTH / 2.0
            overlap_right = hatch_x + HATCH_WIDTH / 2.0
            openings.append((overlap_left, overlap_right))
        openings.sort()

        cursor = float(lower_deck.left)
        segment_index = 0
        for open_left, open_right in openings:
            if open_left > cursor:
                segment_width = open_left - cursor
                structures.append(
                    StructureSpec(
                        f"wall_floor_{deck_index}_{segment_index}",
                        "ff_x_wall",
                        _int_rect(cursor, boundary_y + WALL_HALF, segment_width, th),
                    )
                )
                segment_index += 1
                floor_count += 1
            cursor = max(cursor, open_right)
        if cursor < lower_deck.right:
            segment_width = lower_deck.right - cursor
            structures.append(
                StructureSpec(
                    f"wall_floor_{deck_index}_{segment_index}",
                    "ff_x_wall",
                    _int_rect(cursor, boundary_y + WALL_HALF, segment_width, th),
                )
            )
            segment_index += 1
            floor_count += 1

    # ---- internal partitions (with door openings) --------------------
    partition_count = 0
    for deck in layout.decks:
        ordered = [layout.rooms[room_id] for room_id in deck.room_ids]
        for room_left, room_right in zip(ordered, ordered[1:]):
            boundary_x = room_left.right
            conn = None
            for candidate in door_connections:
                if {candidate.a, candidate.b} == {room_left.id, room_right.id}:
                    conn = candidate
                    break
            wall_x = boundary_x - WALL_HALF
            wall_id_base = f"wall_{deck.name}_{room_left.id}_{room_right.id}"
            if conn is None:
                structures.append(
                    StructureSpec(
                        f"{wall_id_base}_full",
                        "ff_y_wall",
                        _int_rect(wall_x, deck.top, th, deck.height),
                    )
                )
                partition_count += 1
            else:
                opening_center_y = deck.bottom + DOOR_FLOOR_OFFSET
                opening_bottom = opening_center_y - DOOR_HEIGHT / 2.0
                opening_top = opening_center_y + DOOR_HEIGHT / 2.0
                lower_height = opening_bottom - deck.bottom
                upper_height = deck.top - opening_top
                if lower_height > 0:
                    structures.append(
                        StructureSpec(
                            f"{wall_id_base}_lower",
                            "ff_y_wall",
                            _int_rect(wall_x, opening_bottom, th, lower_height),
                        )
                    )
                    partition_count += 1
                if upper_height > 0:
                    structures.append(
                        StructureSpec(
                            f"{wall_id_base}_upper",
                            "ff_y_wall",
                            _int_rect(wall_x, deck.top, th, upper_height),
                        )
                    )
                    partition_count += 1

    # ---- doors / hatches / ladders -----------------------------------
    for conn in blueprint.connections:
        room_a = layout.room(conn.a)
        room_b = layout.room(conn.b)
        if conn.kind == "door":
            left_room = room_a if room_a.left <= room_b.left else room_b
            deck = layout.deck(left_room.deck)
            boundary_x = left_room.right
            center_y = deck.bottom + DOOR_FLOOR_OFFSET
            item_pos, gap_rect = _door_geometry(boundary_x, center_y)
            door_id = f"door_{conn.id}"
            gap_id = f"gap_{conn.id}"
            gaps.append(GapSpec(gap_id, gap_rect, True))
            items.append(SealedItem(door_id, rules.horizontal_door_prefab, item_pos, (gap_id,)))
            connections[conn.id] = SealedConnection(
                id=conn.id,
                kind="door",
                a=conn.a,
                b=conn.b,
                deck=left_room.deck,
                upper_room=None,
                lower_room=None,
                x=boundary_x,
                y=center_y,
                door_id=door_id,
                gap_id=gap_id,
            )
            radius = DOOR_EXCLUSION_RADIUS
            exclusions[left_room.id].append(Exclusion(boundary_x, radius, "door", conn.id))
            right_room = room_b if left_room is room_a else room_a
            exclusions[right_room.id].append(Exclusion(boundary_x, radius, "door", conn.id))
        else:
            upper_room = room_a if room_a.deck_index < room_b.deck_index else room_b
            lower_room = room_b if upper_room is room_a else room_a
            upper_deck = layout.deck(upper_room.deck)
            lower_deck = layout.deck(lower_room.deck)
            boundary_y = upper_deck.bottom
            hatch_x = _choose_hatch_x(blueprint, layout, conn)
            item_pos, gap_rect = _hatch_geometry(hatch_x, boundary_y)
            hatch_id = f"hatch_{conn.id}"
            gap_id = f"gap_{conn.id}"
            gaps.append(GapSpec(gap_id, gap_rect, False))
            items.append(SealedItem(hatch_id, rules.vertical_hatch_prefab, item_pos, (gap_id,)))
            # Vanilla horizontal hatches sit on a resized Platform structure;
            # the official subs use 128x27 at offset (0,-1) relative to the
            # 128x49 hatch item rect (mined in vanilla_design_rules.json).
            platform_rect = _int_rect(
                gap_rect["x"] + rules.hatch_platform_offset_x,
                gap_rect["y"] + rules.hatch_platform_offset_y,
                rules.hatch_platform_width,
                rules.hatch_platform_height,
            )
            structures.append(StructureSpec(f"platform_{conn.id}", rules.hatch_platform_prefab, platform_rect))
            platform_count += 1
            span = upper_deck.top - lower_deck.bottom
            ladder_ids: list[str] = []
            for index, offset_y in enumerate(_ladder_span(span, 120)):
                ladder_id = f"ladder_{conn.id}_{index + 1}"
                ladder_ids.append(ladder_id)
                items.append(SealedItem(ladder_id, "ladder", {"x": hatch_x, "y": boundary_y + offset_y}))
            connections[conn.id] = SealedConnection(
                id=conn.id,
                kind="hatch",
                a=conn.a,
                b=conn.b,
                deck=upper_deck.name,
                upper_room=upper_room.id,
                lower_room=lower_room.id,
                x=hatch_x,
                y=boundary_y,
                hatch_id=hatch_id,
                gap_id=gap_id,
                ladder_ids=tuple(ladder_ids),
            )
            radius = LADDER_EXCLUSION_RADIUS
            exclusions[upper_room.id].append(Exclusion(hatch_x, radius, "ladder", conn.id))
            exclusions[lower_room.id].append(Exclusion(hatch_x, radius, "ladder", conn.id))

    structure_ids = [structure.id for structure in structures]
    if len(structure_ids) != len(set(structure_ids)):
        raise SealError("duplicate generated structure id")
    gap_ids = [gap.id for gap in gaps]
    if len(gap_ids) != len(set(gap_ids)):
        raise SealError("duplicate generated gap id")

    return SealResult(
        structures=tuple(structures),
        gaps=tuple(gaps),
        items=tuple(items),
        connections=connections,
        exclusions={k: tuple(v) for k, v in exclusions.items()},
        outer_wall_count=outer_wall_count,
        partition_count=partition_count,
        floor_count=floor_count,
        platform_count=platform_count,
    )
