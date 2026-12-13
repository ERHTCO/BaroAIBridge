"""High-level, pixel-free submarine blueprint schema for the BaroAIBridge compiler.

A SubBlueprint only describes *logical* structure:
  meta         - name / crew / role / version
  rooms        - one entry per hull, placed on a named deck by logical grid columns
  connections  - doors (same deck) and hatches/ladders (between decks)
  turrets      - weapons mounted on top of a room
  automation   - semantic control links (steer / ballast / turret)

Pixel coordinates are produced later by layout_solver / hull_sealer / item_packer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

DECK_ORDER_DEFAULT = ("upper", "lower")

ROOM_ROLES = {
    "command",
    "engineering",
    "engine",
    "corridor",
    "airlock",
    "ballast",
    "medical",
    "production",
    "weapon",
    "storage",
}

CONNECTION_KINDS = {"door", "hatch"}
TURRET_MOUNTS = {"top"}
AUTOMATION_KINDS = {
    "steer",
    "ballast",
    "turret",
    "auto_reactor_controller",
    "auto_reactor",
    "custom",
}


class BlueprintError(ValueError):
    """Raised when a SubBlueprint is structurally invalid."""


@dataclass(frozen=True)
class Meta:
    name: str
    crew: int = 3
    role: str = "scout"
    version: str = "2b"

    def to_dict(self) -> dict:
        return {"name": self.name, "crew": self.crew, "role": self.role, "version": self.version}


@dataclass(frozen=True)
class RoomSpec:
    id: str
    deck: str
    col_start: int
    col_span: int
    role: str
    room_name: str | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "deck": self.deck,
            "col_start": self.col_start,
            "col_span": self.col_span,
            "role": self.role,
            "roomName": self.room_name,
        }


@dataclass(frozen=True)
class ConnectionSpec:
    id: str
    kind: str
    a: str
    b: str

    def to_dict(self) -> dict:
        return {"id": self.id, "type": self.kind, "between": [self.a, self.b]}


@dataclass(frozen=True)
class TurretSpec:
    id: str
    prefab: str
    room: str
    mount: str = "top"

    def to_dict(self) -> dict:
        return {"id": self.id, "prefab": self.prefab, "room": self.room, "mount": self.mount}


@dataclass(frozen=True)
class AutomationSpec:
    id: str
    kind: str
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, **self.params}


@dataclass(frozen=True)
class SubBlueprint:
    meta: Meta
    rooms: tuple[RoomSpec, ...]
    connections: tuple[ConnectionSpec, ...]
    turrets: tuple[TurretSpec, ...]
    automation: tuple[AutomationSpec, ...]

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    @classmethod
    def from_dict(cls, data: dict) -> "SubBlueprint":
        if not isinstance(data, dict):
            raise BlueprintError("blueprint must be a JSON object")

        meta_raw = data.get("meta") or {}
        meta = Meta(
            name=str(meta_raw.get("name") or ""),
            crew=int(meta_raw.get("crew", 3)),
            role=str(meta_raw.get("role", "scout")),
            version=str(meta_raw.get("version", "2b")),
        )

        rooms = tuple(
            RoomSpec(
                id=str(item.get("id")),
                deck=str(item.get("deck")),
                col_start=int(item.get("col_start")),
                col_span=int(item.get("col_span")),
                role=str(item.get("role")),
                room_name=(str(item["roomName"]) if item.get("roomName") is not None else None),
            )
            for item in (data.get("rooms") or [])
        )

        connections = []
        for item in data.get("connections") or []:
            between = item.get("between") or []
            if len(between) != 2:
                raise BlueprintError(f"connection {item.get('id')!r} must have exactly two endpoints")
            connections.append(
                ConnectionSpec(
                    id=str(item.get("id")),
                    kind=str(item.get("type") or item.get("kind")),
                    a=str(between[0]),
                    b=str(between[1]),
                )
            )

        turrets = tuple(
            TurretSpec(
                id=str(item.get("id")),
                prefab=str(item.get("prefab")),
                room=str(item.get("room")),
                mount=str(item.get("mount", "top")),
            )
            for item in (data.get("turrets") or [])
        )

        automation = tuple(
            AutomationSpec(
                id=str(item.get("id")),
                kind=str(item.get("kind")),
                params={k: v for k, v in item.items() if k not in ("id", "kind")},
            )
            for item in (data.get("automation") or [])
        )

        blueprint = cls(
            meta=meta,
            rooms=rooms,
            connections=tuple(connections),
            turrets=turrets,
            automation=automation,
        )
        blueprint.validate()
        return blueprint

    def to_dict(self) -> dict:
        return {
            "meta": self.meta.to_dict(),
            "rooms": [room.to_dict() for room in self.rooms],
            "connections": [conn.to_dict() for conn in self.connections],
            "turrets": [turret.to_dict() for turret in self.turrets],
            "automation": [auto.to_dict() for auto in self.automation],
        }

    # ------------------------------------------------------------------
    # validation
    # ------------------------------------------------------------------
    def validate(self) -> None:
        if not self.meta.name.strip():
            raise BlueprintError("meta.name must not be empty")
        if self.meta.crew < 1:
            raise BlueprintError("meta.crew must be >= 1")
        if not self.rooms:
            raise BlueprintError("blueprint has no rooms")

        room_ids: set[str] = set()
        decks: dict[str, list[RoomSpec]] = {}
        for room in self.rooms:
            if not room.id or room.id in room_ids:
                raise BlueprintError(f"duplicate or empty room id: {room.id!r}")
            room_ids.add(room.id)
            if room.role not in ROOM_ROLES:
                raise BlueprintError(f"room {room.id!r}: unsupported role {room.role!r}")
            if room.col_span < 1:
                raise BlueprintError(f"room {room.id!r}: col_span must be >= 1")
            if room.col_start < 0:
                raise BlueprintError(f"room {room.id!r}: col_start must be >= 0")
            decks.setdefault(room.deck, []).append(room)

        if not decks:
            raise BlueprintError("blueprint has no decks")
        for deck, rooms in decks.items():
            rooms.sort(key=lambda r: r.col_start)
            expected = 0
            for room in rooms:
                if room.col_start != expected:
                    raise BlueprintError(
                        f"deck {deck!r}: rooms must be contiguous from column 0; "
                        f"{room.id!r} starts at {room.col_start}, expected {expected}"
                    )
                expected += room.col_span

        if not any(room.role == "ballast" for room in self.rooms):
            raise BlueprintError("blueprint must contain a ballast room")
        if not any(room.role == "command" for room in self.rooms):
            raise BlueprintError("blueprint must contain a command room")
        if len(decks) < 2:
            raise BlueprintError("blueprint must contain at least two decks")

        deck_room_order = {deck: [r.id for r in sorted(rooms, key=lambda r: r.col_start)] for deck, rooms in decks.items()}

        conn_ids: set[str] = set()
        for conn in self.connections:
            if not conn.id or conn.id in conn_ids:
                raise BlueprintError(f"duplicate or empty connection id: {conn.id!r}")
            conn_ids.add(conn.id)
            if conn.kind not in CONNECTION_KINDS:
                raise BlueprintError(f"connection {conn.id!r}: unsupported type {conn.kind!r}")
            if conn.a not in room_ids or conn.b not in room_ids:
                raise BlueprintError(f"connection {conn.id!r} references unknown room")
            if conn.a == conn.b:
                raise BlueprintError(f"connection {conn.id!r} connects a room to itself")
            room_a = next(r for r in self.rooms if r.id == conn.a)
            room_b = next(r for r in self.rooms if r.id == conn.b)
            if conn.kind == "door":
                if room_a.deck != room_b.deck:
                    raise BlueprintError(f"connection {conn.id!r}: doors must connect rooms on the same deck")
                order = deck_room_order[room_a.deck]
                if abs(order.index(conn.a) - order.index(conn.b)) != 1:
                    raise BlueprintError(f"connection {conn.id!r}: door endpoints must be adjacent rooms")
            else:
                if room_a.deck == room_b.deck:
                    raise BlueprintError(f"connection {conn.id!r}: hatch must connect different decks")

        turret_ids: set[str] = set()
        for turret in self.turrets:
            if not turret.id or turret.id in turret_ids:
                raise BlueprintError(f"duplicate or empty turret id: {turret.id!r}")
            turret_ids.add(turret.id)
            if turret.room not in room_ids:
                raise BlueprintError(f"turret {turret.id!r}: unknown room {turret.room!r}")
            if turret.mount not in TURRET_MOUNTS:
                raise BlueprintError(f"turret {turret.id!r}: unsupported mount {turret.mount!r}")

        auto_ids: set[str] = set()
        for automation in self.automation:
            if not automation.id or automation.id in auto_ids:
                raise BlueprintError(f"duplicate or empty automation id: {automation.id!r}")
            auto_ids.add(automation.id)
            if automation.kind not in AUTOMATION_KINDS:
                raise BlueprintError(f"automation {automation.id!r}: unsupported kind {automation.kind!r}")

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def deck_order(self) -> list[str]:
        seen: list[str] = []
        for room in self.rooms:
            if room.deck not in seen:
                seen.append(room.deck)
        return seen

    def rooms_on_deck(self, deck: str) -> list[RoomSpec]:
        return sorted((room for room in self.rooms if room.deck == deck), key=lambda r: r.col_start)

    def room(self, room_id: str) -> RoomSpec:
        for room in self.rooms:
            if room.id == room_id:
                return room
        raise BlueprintError(f"unknown room id: {room_id!r}")

    def connections_between(self, a: str, b: str) -> list[ConnectionSpec]:
        return [c for c in self.connections if {c.a, c.b} == {a, b}]
