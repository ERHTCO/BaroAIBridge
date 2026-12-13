"""Mined vanilla design rules used by the deterministic compiler.

The rules are produced by tools/mine_vanilla_subs.py from the official .sub
files. The compiler uses them for real vanilla-style doors/hatches/platforms,
ceiling lighting density and survival equipment.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_RULES_PATH = Path(__file__).resolve().parent / "vanilla_design_rules.json"


class DesignRulesError(ValueError):
    pass


@dataclass(frozen=True)
class DesignRules:
    horizontal_door_prefab: str = "doorwbuttons"
    vertical_hatch_prefab: str = "hatchwbuttons"
    hatch_platform_prefab: str = "platform"
    hatch_platform_width: int = 128
    hatch_platform_height: int = 27
    hatch_platform_offset_x: int = 0
    hatch_platform_offset_y: int = -1
    lamp_prefab: str = "lamp"
    lamp_spacing: int = 240
    extinguisher_prefab: str = "extinguisher"
    ammo_prefab: str = "coilgunammobox"
    locker_prefab: str = "divingsuitlocker"
    source: str = "builtin-defaults"

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "horizontalDoorPrefab": self.horizontal_door_prefab,
            "verticalHatchPrefab": self.vertical_hatch_prefab,
            "hatchPlatform": {
                "prefab": self.hatch_platform_prefab,
                "width": self.hatch_platform_width,
                "height": self.hatch_platform_height,
                "offsetX": self.hatch_platform_offset_x,
                "offsetY": self.hatch_platform_offset_y,
            },
            "lampPrefab": self.lamp_prefab,
            "lampSpacing": self.lamp_spacing,
            "extinguisherPrefab": self.extinguisher_prefab,
            "ammoPrefab": self.ammo_prefab,
            "lockerPrefab": self.locker_prefab,
        }


def _validate_against_catalog(rules: DesignRules, catalog: dict) -> None:
    items = catalog.get("items", {})
    structures = catalog.get("structures", {})
    required_items = {
        "horizontal door": rules.horizontal_door_prefab,
        "vertical hatch": rules.vertical_hatch_prefab,
        "lamp": rules.lamp_prefab,
        "extinguisher": rules.extinguisher_prefab,
        "ammo container": rules.ammo_prefab,
        "diving suit locker": rules.locker_prefab,
    }
    mismatches = [
        f"{label}={identifier!r}"
        for label, identifier in required_items.items()
        if identifier not in items
    ]
    if rules.hatch_platform_prefab not in structures:
        mismatches.append(f"hatch platform={rules.hatch_platform_prefab!r}")
    if mismatches:
        raise DesignRulesError(
            "mined design rules reference prefabs missing from vanilla_catalog.json: " + ", ".join(mismatches)
        )
    if rules.lamp_spacing <= 0:
        raise DesignRulesError("lamp spacing must be positive")
    if rules.hatch_platform_width <= 0 or rules.hatch_platform_height <= 0:
        raise DesignRulesError("hatch platform size must be positive")


def load_design_rules(path: str | Path | None = None, catalog: dict | None = None) -> DesignRules:
    rules_path = Path(path) if path is not None else DEFAULT_RULES_PATH
    if not rules_path.is_file():
        # Keep the compiler usable without the mining step, but make the source
        # explicit in every compiled summary.
        rules = DesignRules()
        if catalog is not None:
            _validate_against_catalog(rules, catalog)
        return rules
    data: dict[str, Any] = json.loads(rules_path.read_text(encoding="utf-8"))
    recommendations = data.get("recommendations") or {}
    platform = recommendations.get("hatchPlatform") or {}
    default = DesignRules()
    rules = DesignRules(
        horizontal_door_prefab=str(recommendations.get("horizontalDoorPrefab") or default.horizontal_door_prefab),
        vertical_hatch_prefab=str(recommendations.get("verticalHatchPrefab") or default.vertical_hatch_prefab),
        hatch_platform_prefab=str(platform.get("prefab") or default.hatch_platform_prefab),
        hatch_platform_width=int(platform.get("width") or default.hatch_platform_width),
        hatch_platform_height=int(platform.get("height") or default.hatch_platform_height),
        hatch_platform_offset_x=int(platform.get("offsetX", default.hatch_platform_offset_x)),
        hatch_platform_offset_y=int(platform.get("offsetY", default.hatch_platform_offset_y)),
        lamp_prefab=str(recommendations.get("lampPrefab") or default.lamp_prefab),
        lamp_spacing=int(recommendations.get("lampGridSpacing") or default.lamp_spacing),
        extinguisher_prefab=str(recommendations.get("extinguisherPrefab") or default.extinguisher_prefab),
        ammo_prefab=str(recommendations.get("ammoPrefab") or default.ammo_prefab),
        locker_prefab=str(recommendations.get("lockerPrefab") or default.locker_prefab),
        source=str(rules_path),
    )
    if catalog is not None:
        _validate_against_catalog(rules, catalog)
    return rules
