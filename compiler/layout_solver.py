"""Deterministic layout solver: logical grid -> exact Hull rectangles.

Conventions:
  - x grows to the right, y grows upward (Barotrauma rect.Y is the TOP edge).
  - The whole ship is centered on (0, 0): ship_left = -ship_width/2,
    ship_bottom = -ship_height/2, ship_top = +ship_height/2.
  - Each room is one rectangular Hull. Deck 0 is the top deck.
  - GRID_H is 384 (not 256) because the real vanilla `engine` prefab is
    659x317 px at scale 1.0 and does not fit inside a 256 px deck.

Ballast auto-balancing:
  ballast hull area / total hull area must lie in [0.08, 0.13] (target 0.10).
  The solver widens/shrinks the ballast room and compensates by shrinking or
  growing neighbouring rooms, keeping both decks the same length.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .blueprint_schema import BlueprintError, RoomSpec, SubBlueprint

GRID_W = 128
# 448 px decks: the vanilla engine prefab is 317 px tall and a 48 px ceiling
# lamp plus wall/floor margins needs a little more vertical clearance than the
# old 384 px Phase 2B deck could provide.
GRID_H = 448
WALL_THICKNESS = 32
WALL_HALF = WALL_THICKNESS // 2
ROOM_MARGIN = 16

BALLAST_RATIO_MIN = 0.08
BALLAST_RATIO_MAX = 0.13
BALLAST_RATIO_TARGET = 0.10
MIN_ROOM_WIDTH = GRID_W

DEFAULT_ROOM_NAMES = {
    "command": "RoomName.CommandRoom",
    "engineering": "RoomName.ReactorRoom",
    "engine": "RoomName.EngineRoom",
    "corridor": "RoomName.Corridor",
    "airlock": "RoomName.Airlock",
    "ballast": "RoomName.Ballast",
    "medical": "RoomName.MedBay",
    "production": "RoomName.Fabrication",
    "weapon": "RoomName.WeaponRoom",
    "storage": "RoomName.Storage",
}


class LayoutError(ValueError):
    """Raised when a blueprint cannot be laid out."""


@dataclass(frozen=True)
class RoomRect:
    id: str
    deck: str
    deck_index: int
    role: str
    col_start: int
    col_span: int
    x: int
    top: int
    width: int
    height: int
    room_name: str

    @property
    def bottom(self) -> int:
        return self.top - self.height

    @property
    def left(self) -> int:
        return self.x

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2.0

    @property
    def center_y(self) -> float:
        return self.top - self.height / 2.0

    @property
    def area(self) -> int:
        return self.width * self.height

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "deck": self.deck,
            "role": self.role,
            "x": self.x,
            "top": self.top,
            "bottom": self.bottom,
            "width": self.width,
            "height": self.height,
            "roomName": self.room_name,
        }


@dataclass(frozen=True)
class DeckRect:
    name: str
    index: int
    left: int
    right: int
    top: int
    bottom: int
    width: int
    height: int
    room_ids: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "index": self.index,
            "left": self.left,
            "right": self.right,
            "top": self.top,
            "bottom": self.bottom,
            "width": self.width,
            "height": self.height,
            "rooms": list(self.room_ids),
        }


@dataclass(frozen=True)
class Layout:
    rooms: dict[str, RoomRect]
    decks: tuple[DeckRect, ...]
    ship_width: int
    ship_height: int
    ship_left: int
    ship_right: int
    ship_top: int
    ship_bottom: int
    total_hull_area: int
    ballast_area: int
    ballast_ratio: float
    ballast_room_ids: tuple[str, ...]
    min_widths: dict[str, int]

    def room(self, room_id: str) -> RoomRect:
        try:
            return self.rooms[room_id]
        except KeyError as exc:
            raise LayoutError(f"unknown room id: {room_id!r}") from exc

    def deck(self, name: str) -> DeckRect:
        for deck in self.decks:
            if deck.name == name:
                return deck
        raise LayoutError(f"unknown deck: {name!r}")

    def deck_bounds(self) -> dict[str, tuple[int, int]]:
        return {deck.name: (deck.left, deck.right) for deck in self.decks}

    def to_dict(self) -> dict:
        return {
            "shipWidth": self.ship_width,
            "shipHeight": self.ship_height,
            "shipLeft": self.ship_left,
            "shipRight": self.ship_right,
            "shipTop": self.ship_top,
            "shipBottom": self.ship_bottom,
            "totalHullArea": self.total_hull_area,
            "ballastArea": self.ballast_area,
            "ballastAreaRatio": self.ballast_ratio,
            "ballastRooms": list(self.ballast_room_ids),
            "decks": [deck.to_dict() for deck in self.decks],
            "rooms": [room.to_dict() for room in self.rooms.values()],
        }


def _room_min_width(room: RoomSpec, min_widths: dict[str, int]) -> int:
    return max(MIN_ROOM_WIDTH, int(min_widths.get(room.id, 0)))


def _slack(room_id: str, widths: dict[str, int], floors: dict[str, int]) -> int:
    return max(0, widths[room_id] - floors[room_id])


def _deck_total(deck: str, blueprint: SubBlueprint, widths: dict[str, int]) -> int:
    return sum(widths[room.id] for room in blueprint.rooms_on_deck(deck))


def _widen_room(room_id: str, amount: int, widths: dict[str, int]) -> None:
    widths[room_id] += amount


def _shrink_room(room_id: str, amount: int, widths: dict[str, int], floors: dict[str, int]) -> int:
    take = min(amount, _slack(room_id, widths, floors))
    widths[room_id] -= take
    return take


def _pad_deck(deck: str, target_total: int, blueprint: SubBlueprint, widths: dict[str, int], min_widths: dict[str, int]) -> None:
    """Pad a deck up to target_total, preferring a non-ballast room."""
    total = _deck_total(deck, blueprint, widths)
    missing = target_total - total
    if missing <= 0:
        return
    rooms = blueprint.rooms_on_deck(deck)
    candidates = [room for room in rooms if room.role != "ballast"]
    if not candidates:
        candidates = rooms
    # add all padding to the widest room (deterministic id tie-break)
    candidates.sort(key=lambda room: (-widths[room.id], room.id))
    _widen_room(candidates[0].id, missing, widths)


def solve_layout(blueprint: SubBlueprint, min_widths: dict[str, int] | None = None) -> Layout:
    """Compute the deterministic Hull layout and balance the ballast area ratio."""
    min_widths = {k: int(v) for k, v in (min_widths or {}).items()}
    decks = blueprint.deck_order()
    if len(decks) < 2:
        raise LayoutError("at least two decks are required")

    # Blueprint column widths are a hard floor: item packing may widen a room,
    # but ballast balancing must never shrink a room below its logical width.
    floors: dict[str, int] = {}
    for deck in decks:
        for room in blueprint.rooms_on_deck(deck):
            floors[room.id] = max(room.col_span * GRID_W, int(min_widths.get(room.id, 0)))
    widths: dict[str, int] = dict(floors)

    ballast_rooms = [room for room in blueprint.rooms if room.role == "ballast"]
    if len(ballast_rooms) != 1:
        raise LayoutError(f"exactly one ballast room is supported, found {len(ballast_rooms)}")
    ballast = ballast_rooms[0]
    ballast_id = ballast.id
    ballast_deck = ballast.deck

    for _ in range(400):
        # Keep both decks the same length.
        max_total = max(_deck_total(deck, blueprint, widths) for deck in decks)
        for deck in decks:
            _pad_deck(deck, max_total, blueprint, widths, min_widths)

        total = sum(widths.values())
        target_ballast = BALLAST_RATIO_TARGET * total
        delta = target_ballast - widths[ballast_id]
        if abs(delta) <= 1.0:
            break

        if delta > 0:
            need = int(round(delta))
            donors = [
                room
                for room in blueprint.rooms_on_deck(ballast_deck)
                if room.id != ballast_id and _slack(room.id, widths, floors) > 0
            ]
            donors.sort(key=lambda room: (-_slack(room.id, widths, floors), room.id))
            for donor in donors:
                if need <= 0:
                    break
                taken = _shrink_room(donor.id, need, widths, floors)
                widths[ballast_id] += taken
                need -= taken
            if need > 0:
                # No room can give up more width: grow the ballast room and let
                # the next iteration pad the other deck to the new ship length.
                widths[ballast_id] += need
        else:
            need = int(round(-delta))
            ballast_floor = floors[ballast_id]
            can_shrink = min(need, widths[ballast_id] - ballast_floor)
            if can_shrink > 0:
                widths[ballast_id] -= can_shrink
                need -= can_shrink
                # Grow other rooms on the same deck / other decks to keep the
                # ratio and the deck length consistent.
                consumers = [
                    room for room in blueprint.rooms if room.id != ballast_id and room.deck == ballast_deck
                ]
                consumers.sort(key=lambda room: (-widths[room.id], room.id))
                if consumers:
                    widths[consumers[0].id] += can_shrink
            if need > 0:
                # Ballast room already at its minimum; increase the rest of the
                # ship so the ratio reaches the target from above.
                others = [room for room in blueprint.rooms if room.id != ballast_id]
                others.sort(key=lambda room: (-widths[room.id], room.id))
                widths[others[0].id] += need
    else:
        raise LayoutError("ballast balancing did not converge")

    # Final equalize pass.
    max_total = max(_deck_total(deck, blueprint, widths) for deck in decks)
    for deck in decks:
        _pad_deck(deck, max_total, blueprint, widths, min_widths)

    total_width = sum(widths.values())
    ballast_width = widths[ballast_id]
    ballast_ratio = ballast_width / total_width
    if not (BALLAST_RATIO_MIN - 1e-9 <= ballast_ratio <= BALLAST_RATIO_MAX + 1e-9):
        raise LayoutError(
            f"ballast area ratio {ballast_ratio:.4f} outside [{BALLAST_RATIO_MIN}, {BALLAST_RATIO_MAX}]"
        )

    for room in blueprint.rooms:
        if widths[room.id] < floors[room.id]:
            raise LayoutError(f"room {room.id!r} narrower than its measured minimum")

    ship_height = len(decks) * GRID_H
    ship_width = max(_deck_total(deck, blueprint, widths) for deck in decks)
    ship_left = -ship_width // 2
    ship_right = ship_left + ship_width
    ship_top = ship_height // 2
    ship_bottom = ship_top - ship_height

    rooms: dict[str, RoomRect] = {}
    deck_rects: list[DeckRect] = []
    for deck_index, deck in enumerate(decks):
        deck_top = ship_top - deck_index * GRID_H
        deck_bottom = deck_top - GRID_H
        ordered = blueprint.rooms_on_deck(deck)
        deck_width = sum(widths[room.id] for room in ordered)
        deck_left = -deck_width // 2
        cursor = deck_left
        room_ids: list[str] = []
        for room in ordered:
            width = widths[room.id]
            room_name = room.room_name or DEFAULT_ROOM_NAMES.get(room.role, "")
            rect = RoomRect(
                id=room.id,
                deck=deck,
                deck_index=deck_index,
                role=room.role,
                col_start=room.col_start,
                col_span=room.col_span,
                x=cursor,
                top=deck_top,
                width=width,
                height=GRID_H,
                room_name=room_name,
            )
            rooms[room.id] = rect
            room_ids.append(room.id)
            cursor += width
        deck_rects.append(
            DeckRect(
                name=deck,
                index=deck_index,
                left=deck_left,
                right=deck_left + deck_width,
                top=deck_top,
                bottom=deck_bottom,
                width=deck_width,
                height=GRID_H,
                room_ids=tuple(room_ids),
            )
        )

    total_hull_area = sum(room.area for room in rooms.values())
    ballast_area = sum(rooms[room_id].area for room_id in (room.id for room in ballast_rooms))
    ballast_ratio = ballast_area / total_hull_area if total_hull_area else 0.0
    if not (BALLAST_RATIO_MIN - 1e-9 <= ballast_ratio <= BALLAST_RATIO_MAX + 1e-9):
        raise LayoutError(
            f"ballast hull area ratio {ballast_ratio:.4f} outside [{BALLAST_RATIO_MIN}, {BALLAST_RATIO_MAX}]"
        )

    return Layout(
        rooms=rooms,
        decks=tuple(deck_rects),
        ship_width=ship_width,
        ship_height=ship_height,
        ship_left=ship_left,
        ship_right=ship_right,
        ship_top=ship_top,
        ship_bottom=ship_bottom,
        total_hull_area=total_hull_area,
        ballast_area=ballast_area,
        ballast_ratio=ballast_ratio,
        ballast_room_ids=tuple(room.id for room in ballast_rooms),
        min_widths=floors,
    )
