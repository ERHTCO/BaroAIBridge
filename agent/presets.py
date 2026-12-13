"""Built-in offline SubBlueprint presets for Phase 3.

These use only the pixel-free logical grid schema; the compiler turns them into
exact hull/item/wire coordinates. The attack preset intentionally includes
every Phase 3 feature: two coilguns with per-turret periscope+loader, diving
suit locker, fabricator/deconstructor/medcabinet production room, and the
auto_reactor_controller automation macro.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODULAR_MK1_PLAN = PROJECT_ROOT / "modules" / "assembly_plan_modular_mk1.json"
MODULAR_PRESETS = {"modular_mk1": MODULAR_MK1_PLAN}
MODULAR_MK1_HULL_STYLE = "remora"

SCOUT_MK1: dict[str, Any] = {
    "meta": {"name": "Scout_Mk1", "crew": 3, "role": "scout", "version": "3"},
    "rooms": [
        {"id": "command", "deck": "upper", "col_start": 0, "col_span": 5, "role": "command"},
        {"id": "engineering", "deck": "upper", "col_start": 5, "col_span": 8, "role": "engineering"},
        {"id": "engine_room", "deck": "lower", "col_start": 0, "col_span": 7, "role": "engine"},
        {"id": "corridor", "deck": "lower", "col_start": 7, "col_span": 2, "role": "corridor"},
        {"id": "airlock", "deck": "lower", "col_start": 9, "col_span": 2, "role": "airlock"},
        {
            "id": "ballast",
            "deck": "lower",
            "col_start": 11,
            "col_span": 2,
            "role": "ballast",
            "roomName": "RoomName.Ballast",
        },
    ],
    "connections": [
        {"id": "door_cmd_eng", "type": "door", "between": ["command", "engineering"]},
        {"id": "door_engine_corridor", "type": "door", "between": ["engine_room", "corridor"]},
        {"id": "door_corridor_airlock", "type": "door", "between": ["corridor", "airlock"]},
        {"id": "door_airlock_ballast", "type": "door", "between": ["airlock", "ballast"]},
        {"id": "hatch_eng_engine", "type": "hatch", "between": ["engineering", "engine_room"]},
    ],
    "turrets": [{"id": "coilgun_top", "prefab": "coilgun", "room": "command", "mount": "top"}],
    "automation": [
        {"id": "steer", "kind": "steer"},
        {"id": "ballast", "kind": "ballast"},
    ],
}

ATTACK_MK2: dict[str, Any] = {
    "meta": {"name": "Attack_Mk2", "crew": 4, "role": "medium_attack", "version": "3"},
    "rooms": [
        # Upper deck: left reactor/electrical room, centre bridge, right weapons
        # and observation room (so each turret's loader/periscope stays local).
        {"id": "engineering", "deck": "upper", "col_start": 0, "col_span": 8, "role": "engineering"},
        {"id": "command", "deck": "upper", "col_start": 8, "col_span": 7, "role": "command"},
        {"id": "weapon", "deck": "upper", "col_start": 15, "col_span": 7, "role": "weapon"},
        # Lower deck: three wide balanced zones instead of narrow corridor slivers.
        {"id": "engine_room", "deck": "lower", "col_start": 0, "col_span": 8, "role": "engine"},
        {"id": "production", "deck": "lower", "col_start": 8, "col_span": 8, "role": "production"},
        {"id": "airlock", "deck": "lower", "col_start": 16, "col_span": 3, "role": "airlock"},
        {
            "id": "ballast",
            "deck": "lower",
            "col_start": 19,
            "col_span": 3,
            "role": "ballast",
            "roomName": "RoomName.Ballast",
        },
    ],
    "connections": [
        {"id": "door_cmd_eng", "type": "door", "between": ["command", "engineering"]},
        {"id": "door_command_weapon", "type": "door", "between": ["command", "weapon"]},
        {"id": "door_engine_production", "type": "door", "between": ["engine_room", "production"]},
        {"id": "door_production_airlock", "type": "door", "between": ["production", "airlock"]},
        {"id": "door_airlock_ballast", "type": "door", "between": ["airlock", "ballast"]},
        {"id": "hatch_eng_engine", "type": "hatch", "between": ["engineering", "engine_room"]},
    ],
    "turrets": [
        {"id": "coilgun_port", "prefab": "coilgun", "room": "command", "mount": "top"},
        {"id": "coilgun_starboard", "prefab": "coilgun", "room": "weapon", "mount": "top"},
    ],
    "automation": [
        {"id": "steer", "kind": "steer"},
        {"id": "ballast", "kind": "ballast"},
        {"id": "auto_reactor", "kind": "auto_reactor_controller"},
    ],
}

PRESETS: dict[str, dict[str, Any]] = {
    "scout_mk1": SCOUT_MK1,
    "attack_mk2": ATTACK_MK2,
}


class PresetError(ValueError):
    pass


def list_presets() -> list[str]:
    return sorted([*PRESETS, *MODULAR_PRESETS])


def get_preset(name: str) -> dict[str, Any]:
    key = name.strip().lower()
    if key not in PRESETS:
        raise PresetError(f"unknown preset {name!r}; available: {', '.join(list_presets())}")
    return copy.deepcopy(PRESETS[key])


def get_modular_preset(name: str = "modular_mk1") -> dict[str, Any]:
    key = name.strip().lower()
    if key not in MODULAR_PRESETS:
        raise PresetError(
            f"unknown modular preset {name!r}; available: {', '.join(sorted(MODULAR_PRESETS))}"
        )
    path = MODULAR_PRESETS[key]
    if not path.is_file():
        raise PresetError(f"modular preset plan not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))
