"""AI waypoint graph generation.

Builds one horizontal walkway chain per deck (with door nodes that carry the
real `doorId` so the game can bind them to the door gap), connects the decks
through the hatch/ladder shaft, and adds three `Human` spawn points in the
command room / living area.  Every edge is undirected and checked to form a
single connected component.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .blueprint_schema import BlueprintError, SubBlueprint
from .hull_sealer import DOOR_FLOOR_OFFSET, SealedConnection
from .layout_solver import Layout

SPAWN_TYPE_HUMAN = "Human"
SPAWN_TYPE_PATH = "Path"


class WaypointError(ValueError):
    """Raised when the generated waypoint graph is invalid."""


@dataclass(frozen=True)
class WaypointSpec:
    id: str
    x: float
    y: float
    spawn_type: str = SPAWN_TYPE_PATH
    door_id: str | None = None

    def to_dict(self) -> dict:
        payload = {"id": self.id, "x": self.x, "y": self.y, "spawnType": self.spawn_type}
        if self.door_id:
            payload["doorId"] = self.door_id
        return payload


@dataclass(frozen=True)
class WaypointPlan:
    waypoints: tuple[WaypointSpec, ...]
    edges: tuple[tuple[str, str], ...]
    component_count: int
    largest_component: int
    isolated: tuple[str, ...]
    spawn_counts: dict[str, int]

    @property
    def human_spawn_count(self) -> int:
        return self.spawn_counts.get(SPAWN_TYPE_HUMAN, 0)

    def to_dict(self) -> dict:
        return {
            "waypointCount": len(self.waypoints),
            "edgeCount": len(self.edges),
            "componentCount": self.component_count,
            "largestComponent": self.largest_component,
            "isolated": list(self.isolated),
            "spawnCounts": dict(self.spawn_counts),
            "waypoints": [waypoint.to_dict() for waypoint in self.waypoints],
            "edges": [list(edge) for edge in self.edges],
        }


class _GraphBuilder:
    def __init__(self) -> None:
        self.waypoints: list[WaypointSpec] = []
        self.by_id: dict[str, WaypointSpec] = {}
        self.edges: set[tuple[str, str]] = set()

    def add(self, waypoint: WaypointSpec) -> WaypointSpec:
        if waypoint.id in self.by_id:
            raise WaypointError(f"duplicate waypoint id: {waypoint.id!r}")
        self.by_id[waypoint.id] = waypoint
        self.waypoints.append(waypoint)
        return waypoint

    def connect(self, first: str, second: str) -> None:
        if first == second:
            raise WaypointError(f"waypoint {first!r} cannot connect to itself")
        if first not in self.by_id or second not in self.by_id:
            raise WaypointError(f"waypoint edge references unknown node: {first!r} <-> {second!r}")
        edge = (first, second) if first <= second else (second, first)
        self.edges.add(edge)

    def connect_to_nearest(self, waypoint_id: str, candidates: Iterable[str]) -> None:
        waypoint = self.by_id[waypoint_id]
        best: str | None = None
        best_distance = float("inf")
        for candidate_id in candidates:
            if candidate_id == waypoint_id:
                continue
            candidate = self.by_id[candidate_id]
            distance = (candidate.x - waypoint.x) ** 2 + (candidate.y - waypoint.y) ** 2
            if distance < best_distance:
                best_distance = distance
                best = candidate_id
        if best is None:
            raise WaypointError(f"no candidate waypoint to connect {waypoint_id!r} to")
        self.connect(waypoint_id, best)


def build_waypoints(
    blueprint: SubBlueprint,
    layout: Layout,
    sealed_connections: dict[str, SealedConnection],
) -> WaypointPlan:
    graph = _GraphBuilder()
    deck_nodes: dict[str, list[str]] = {}
    room_nodes: dict[str, str] = {}

    door_by_pair: dict[frozenset[str], SealedConnection] = {
        frozenset((conn.a, conn.b)): conn for conn in sealed_connections.values() if conn.kind == "door"
    }
    hatch_connections = [conn for conn in sealed_connections.values() if conn.kind == "hatch"]

    # --- horizontal walkway chains ------------------------------------
    for deck in layout.decks:
        walkway_y = deck.bottom + DOOR_FLOOR_OFFSET
        nodes: list[str] = []
        for room_id in deck.room_ids:
            room = layout.rooms[room_id]
            waypoint = WaypointSpec(
                id=f"wp_{deck.name}_{room_id}",
                x=round(room.center_x, 2),
                y=walkway_y,
            )
            graph.add(waypoint)
            room_nodes[room_id] = waypoint.id
            nodes.append(waypoint.id)
        # doors between adjacent rooms of this deck
        ordered = [layout.rooms[room_id] for room_id in deck.room_ids]
        for room_left, room_right in zip(ordered, ordered[1:]):
            conn = door_by_pair.get(frozenset((room_left.id, room_right.id)))
            if conn is None:
                continue
            door_node = WaypointSpec(
                id=f"wp_door_{conn.id}",
                x=round(conn.x, 2),
                y=walkway_y,
                door_id=conn.door_id,
            )
            graph.add(door_node)
            graph.connect(room_nodes[room_left.id], door_node.id)
            graph.connect(door_node.id, room_nodes[room_right.id])

        # chain the room/door nodes in x order for a clean walkway
        deck_nodes[deck.name] = nodes

    # --- vertical hatch/ladder chains ---------------------------------
    for conn in hatch_connections:
        upper_room = layout.room(conn.upper_room) if conn.upper_room else None
        lower_room = layout.room(conn.lower_room) if conn.lower_room else None
        if upper_room is None or lower_room is None:
            raise WaypointError(f"hatch {conn.id!r} has no upper/lower room")
        upper_deck = layout.deck(upper_room.deck)
        lower_deck = layout.deck(lower_room.deck)
        upper_walkway = upper_deck.bottom + DOOR_FLOOR_OFFSET
        lower_walkway = lower_deck.bottom + DOOR_FLOOR_OFFSET
        hatch_x = round(conn.x, 2)
        hatch_y = round(conn.y, 2)
        low = f"wp_hatch_{conn.id}_lo"
        mid_low = f"wp_hatch_{conn.id}_midlo"
        mid_high = f"wp_hatch_{conn.id}_midhi"
        high = f"wp_hatch_{conn.id}_hi"
        graph.add(WaypointSpec(low, hatch_x, lower_walkway))
        graph.add(WaypointSpec(mid_low, hatch_x, round((lower_walkway + hatch_y) / 2.0, 2)))
        graph.add(WaypointSpec(mid_high, hatch_x, round((hatch_y + upper_walkway) / 2.0, 2)))
        graph.add(WaypointSpec(high, hatch_x, upper_walkway))
        graph.connect(low, mid_low)
        graph.connect(mid_low, mid_high)
        graph.connect(mid_high, high)
        graph.connect(room_nodes[lower_room.id], low)
        graph.connect(room_nodes[upper_room.id], high)

    # --- spawn points --------------------------------------------------
    # At least 3 crew spawns; larger blueprints (4+ crew) get one spawn per
    # declared crew member so a trial run can spawn the whole crew.
    spawn_target = max(3, blueprint.meta.crew)
    spawn_positions: list[tuple[str, float, float]] = []
    command_rooms = [room for room in blueprint.rooms if room.role == "command"]
    for room in command_rooms[:1]:
        rect = layout.room(room.id)
        walkway_y = layout.deck(rect.deck).bottom + DOOR_FLOOR_OFFSET
        spawn_positions.append((f"wp_spawn_command_1", round(rect.left + rect.width * 0.25, 2), walkway_y))
        spawn_positions.append((f"wp_spawn_command_2", round(rect.left + rect.width * 0.55, 2), walkway_y))
    spawn_role_order = ("corridor", "medical", "production", "storage", "airlock", "engineering")
    spawn_rooms = [
        layout.room(room.id)
        for role in spawn_role_order
        for room in blueprint.rooms
        if room.role == role
    ]
    spawn_index = 0
    while len(spawn_positions) < spawn_target and spawn_rooms:
        rect = spawn_rooms[spawn_index % len(spawn_rooms)]
        walkway_y = layout.deck(rect.deck).bottom + DOOR_FLOOR_OFFSET
        spawn_positions.append(
            (
                f"wp_spawn_{rect.id}_{spawn_index + 1}",
                round(rect.center_x + 32.0 * (spawn_index % 2), 2),
                walkway_y,
            )
        )
        spawn_index += 1
    if len(spawn_positions) < spawn_target:
        raise WaypointError(f"could not place {spawn_target} spawn points")

    for spawn_id, x, y in spawn_positions:
        spawn = WaypointSpec(spawn_id, x, y, spawn_type=SPAWN_TYPE_HUMAN)
        graph.add(spawn)
        candidates = [
            wp.id
            for wp in graph.waypoints
            if wp.id != spawn_id and wp.spawn_type == SPAWN_TYPE_PATH
        ]
        graph.connect_to_nearest(spawn.id, candidates)

    # --- graph validation ----------------------------------------------
    adjacency: dict[str, set[str]] = {wp.id: set() for wp in graph.waypoints}
    for first, second in graph.edges:
        adjacency[first].add(second)
        adjacency[second].add(first)

    isolated = tuple(sorted(node for node, neighbours in adjacency.items() if not neighbours))
    if isolated:
        raise WaypointError(f"isolated waypoints: {list(isolated)}")

    visited: set[str] = set()
    components = 0
    largest = 0
    for node in adjacency:
        if node in visited:
            continue
        components += 1
        stack = [node]
        visited.add(node)
        size = 0
        while stack:
            current = stack.pop()
            size += 1
            for neighbour in adjacency[current]:
                if neighbour not in visited:
                    visited.add(neighbour)
                    stack.append(neighbour)
        largest = max(largest, size)
    if components != 1:
        raise WaypointError(f"waypoint graph has {components} connected components (expected 1)")

    spawn_counts: dict[str, int] = {}
    for waypoint in graph.waypoints:
        spawn_counts[waypoint.spawn_type] = spawn_counts.get(waypoint.spawn_type, 0) + 1
    if spawn_counts.get(SPAWN_TYPE_HUMAN, 0) < 3:
        raise WaypointError(f"only {spawn_counts.get(SPAWN_TYPE_HUMAN, 0)} Human spawn points (need >= 3)")

    return WaypointPlan(
        waypoints=tuple(graph.waypoints),
        edges=tuple(sorted(graph.edges)),
        component_count=components,
        largest_component=largest,
        isolated=isolated,
        spawn_counts=spawn_counts,
    )
