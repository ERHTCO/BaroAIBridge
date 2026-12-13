#!/usr/bin/env python3
"""Mine engineering rules from the official Barotrauma .sub files.

The official submarines are gzip-compressed XML. This script scans all of them,
and writes compiler/vanilla_design_rules.json with statistics and practical
recommendations for the deterministic compiler:

  - door/hatch prefab usage in real vanilla ships
  - horizontal hatch <-> Platform support geometry (size + relative offset)
  - light fixture identifiers, horizontal spacing median/quartiles
  - extinguisher / divingsuitlocker / ammo-container counts and hull distribution
  - most common outer armour slope/shell structure identifiers

Usage:
  python tools/mine_vanilla_subs.py
  python tools/mine_vanilla_subs.py --game-dir "D:\\...\\Barotrauma" --output compiler/vanilla_design_rules.json
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import statistics
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

DEFAULT_GAME_DIR = r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma"
DEFAULT_CATALOG = Path(__file__).resolve().parent.parent / "compiler" / "vanilla_catalog.json"
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "compiler" / "vanilla_design_rules.json"


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_rect(value: str | None) -> tuple[int, int, int, int] | None:
    if not value:
        return None
    try:
        x, y, w, h = (int(float(part)) for part in value.split(","))
    except ValueError:
        return None
    return x, y, w, h


def rect_center(rect: tuple[int, int, int, int]) -> tuple[float, float]:
    x, y, w, h = rect
    return x + w / 2.0, y - h / 2.0


def point_in_rect(point: tuple[float, float], rect: tuple[int, int, int, int]) -> bool:
    x, y = point
    rx, ry, rw, rh = rect
    return rx <= x <= rx + rw and ry - rh <= y <= ry


def median_or_none(values: Iterable[float]) -> float | None:
    values = list(values)
    return float(statistics.median(values)) if values else None


def quartiles(values: Iterable[float]) -> tuple[float | None, float | None]:
    values = sorted(values)
    if not values:
        return None, None
    if len(values) == 1:
        return float(values[0]), float(values[0])
    q1 = float(statistics.quantiles(values, n=4, method="inclusive")[0])
    q3 = float(statistics.quantiles(values, n=4, method="inclusive")[2])
    return q1, q3


def item_is_light(identifier: str, item_record: dict | None) -> bool:
    lowered = identifier.lower()
    if "lamp" in lowered or "light" in lowered:
        return True
    if item_record is None:
        return False
    tags = [str(tag).lower() for tag in item_record.get("tags", [])]
    components = [str(component).lower() for component in item_record.get("components", [])]
    return ("light" in tags or "lamp" in tags) and "lightcomponent" in components


def item_is_door_class(item: ET.Element, item_record: dict | None) -> bool:
    if item.find("Door") is not None:
        return True
    if item_record is not None:
        return "door" in [str(component).lower() for component in item_record.get("components", [])]
    return False


def load_catalog(path: Path) -> dict:
    if not path.is_file():
        raise SystemExit(f"catalog not found: {path}\nRun tools/extract_item_catalog.py first")
    return json.loads(path.read_text(encoding="utf-8"))


def read_sub(path: Path) -> ET.Element:
    with gzip.open(path, "rb") as handle:
        return ET.fromstring(handle.read().decode("utf-8"))


def is_horizontal_hatch(identifier: str, catalog: dict) -> bool:
    record = catalog.get("items", {}).get(identifier)
    if record is None:
        return "hatch" in identifier.lower()
    door = record.get("special", {}).get("door") or {}
    horizontal = str(door.get("horizontal", "")).lower() == "true"
    return horizontal and "hatch" in identifier.lower()


def main() -> int:
    parser = argparse.ArgumentParser(description="Mine vanilla Barotrauma submarine design rules")
    parser.add_argument("--game-dir", default=os.environ.get("BARO_GAME_DIR", DEFAULT_GAME_DIR))
    parser.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()

    game_dir = Path(args.game_dir)
    sub_dir = game_dir / "Content" / "Submarines"
    if not sub_dir.is_dir():
        print(f"ERROR: submarine directory not found: {sub_dir}", file=sys.stderr)
        return 1
    catalog = load_catalog(Path(args.catalog))
    items_catalog = catalog.get("items", {})
    structures_catalog = catalog.get("structures", {})

    sub_paths = sorted(sub_dir.glob("*.sub"))
    if not sub_paths:
        print(f"ERROR: no .sub files under {sub_dir}", file=sys.stderr)
        return 1

    door_class_counts: Counter[str] = Counter()
    item_counts: Counter[str] = Counter()
    structure_counts: Counter[str] = Counter()
    light_counts: Counter[str] = Counter()
    survival_counts: dict[str, Counter[str]] = {
        "extinguisher": Counter(),
        "divingsuitlocker": Counter(),
        "ammo": Counter(),
    }
    crossgun_ammo_counts: Counter[str] = Counter()
    extinguisher_hulls: list[str] = []
    locker_hulls: list[str] = []
    per_sub_lights: dict[str, int] = {}
    light_gaps_all: list[float] = []
    light_gaps_by_sub: dict[str, float | None] = {}
    lamp_gaps_all: list[float] = []
    hatch_platform_samples: list[dict] = []
    hatch_total = 0
    hatch_with_platform = 0
    hatch_without_exact_platform = 0
    platform_rects_near_hatches: Counter[tuple[int, int, int, int]] = Counter()
    per_sub_summary: list[dict] = []

    for path in sub_paths:
        try:
            root = read_sub(path)
        except (OSError, ET.ParseError, EOFError) as exc:
            print(f"WARNING: cannot read {path.name}: {exc}", file=sys.stderr)
            continue

        hulls: list[tuple[tuple[int, int, int, int], str]] = []
        for hull in root.findall("Hull"):
            rect = parse_rect(hull.get("rect"))
            if rect is not None:
                hulls.append((rect, hull.get("RoomName") or ""))

        structures: list[tuple[str, tuple[int, int, int, int]]] = []
        for structure in root.findall("Structure"):
            identifier = structure.get("identifier") or ""
            rect = parse_rect(structure.get("rect"))
            if rect is None:
                continue
            structure_counts[identifier] += 1
            structures.append((identifier, rect))

        def hull_name_for(rect: tuple[int, int, int, int]) -> str:
            center = rect_center(rect)
            for hull_rect, room_name in hulls:
                if point_in_rect(center, hull_rect):
                    return room_name
            return "<outside>"

        horizontal_hatches: list[tuple[str, tuple[int, int, int, int]]] = []
        lights_in_sub: list[tuple[int, tuple[int, int, int, int], str]] = []
        platform_structures = [(identifier, rect) for identifier, rect in structures if identifier == "platform"]

        for item in root.findall("Item"):
            identifier = item.get("identifier") or ""
            rect = parse_rect(item.get("rect"))
            if rect is None:
                continue
            item_counts[identifier] += 1
            record = items_catalog.get(identifier)
            if item_is_door_class(item, record):
                door_class_counts[identifier] += 1
            elif identifier in ("dockinghatch", "dockinghatchwbuttons"):
                door_class_counts[identifier] += 1
            if is_horizontal_hatch(identifier, catalog):
                horizontal_hatches.append((identifier, rect))
            if item_is_light(identifier, record):
                light_counts[identifier] += 1
                lights_in_sub.append((rect_center(rect)[0], rect, identifier))
            hull_name = hull_name_for(rect)

            if identifier == "extinguisher":
                survival_counts["extinguisher"][hull_name] += 1
                extinguisher_hulls.append(hull_name)
            elif identifier.startswith("divingsuitlocker"):
                survival_counts["divingsuitlocker"][hull_name] += 1
                locker_hulls.append(hull_name)
            elif "ammo" in identifier.lower():
                survival_counts["ammo"][identifier] += 1
                if identifier in ("coilgunammobox", "coilgunammoshelf"):
                    crossgun_ammo_counts[identifier] += 1

        # Horizontal hatch -> accompanying Platform geometry.
        for hatch_identifier, hatch_rect in horizontal_hatches:
            hatch_total += 1
            hx, hy, hw, hh = hatch_rect
            candidates: list[tuple[float, str, tuple[int, int, int, int], tuple[int, int, int, int]]] = []
            for structure_identifier, structure_rect in platform_structures:
                sx, sy, sw, sh = structure_rect
                rel = (sx - hx, sy - hy, sw, sh)
                center_dx = abs((sx + sw / 2.0) - (hx + hw / 2.0))
                center_dy = abs((sy - sh / 2.0) - (hy - hh / 2.0))
                if center_dx > 256 or center_dy > 128:
                    continue
                score = center_dx + center_dy
                candidates.append((score, structure_identifier, rel, structure_rect))
            exact = [
                entry
                for entry in candidates
                if abs(entry[2][0]) <= 4
                and abs(entry[2][1]) <= 4
                and abs(entry[2][2] - hw) <= 4
            ]
            chosen = None
            if exact:
                exact.sort(key=lambda entry: (abs(entry[2][1]), abs(entry[2][0]), entry[1]))
                chosen = exact[0]
            elif candidates:
                hatch_without_exact_platform += 1
            if chosen is not None:
                hatch_with_platform += 1
                rel = chosen[2]
                platform_rects_near_hatches[rel] += 1
                hatch_platform_samples.append(
                    {
                        "sub": path.name,
                        "hatch": hatch_identifier,
                        "hatchRect": list(hatch_rect),
                        "platformRect": list(chosen[3]),
                        "relative": list(rel),
                    }
                )

        # Light spacing per hull.
        per_hull_lights: dict[str, list[float]] = defaultdict(list)
        lamp_xs: list[float] = []
        for x, _rect, identifier in lights_in_sub:
            hull_name = hull_name_for(_rect)
            if hull_name == "<outside>":
                continue
            per_hull_lights[hull_name].append(x)
            if identifier == "lamp":
                lamp_xs.append(x)
        sub_gaps: list[float] = []
        for hull_name, xs in per_hull_lights.items():
            xs = sorted(xs)
            for first, second in zip(xs, xs[1:]):
                gap = abs(second - first)
                if gap >= 1:
                    sub_gaps.append(gap)
                    light_gaps_all.append(gap)
        light_gaps_by_sub[path.name] = median_or_none(sub_gaps)
        per_sub_lights[path.name] = len(lights_in_sub)
        lamp_xs.sort()
        lamp_gaps_all.extend(abs(b - a) for a, b in zip(lamp_xs, lamp_xs[1:]) if abs(b - a) >= 1)

        per_sub_summary.append(
            {
                "file": path.name,
                "hulls": len(hulls),
                "items": len(root.findall("Item")),
                "structures": len(structures),
                "horizontalHatches": len(horizontal_hatches),
                "lights": len(lights_in_sub),
                "extinguishers": survival_counts["extinguisher"].total()
                if False
                else sum(1 for item in root.findall("Item") if item.get("identifier") == "extinguisher"),
                "divingsuitlockers": sum(
                    1 for item in root.findall("Item") if (item.get("identifier") or "").startswith("divingsuitlocker")
                ),
            }
        )

    # --------------------------------------------------------------
    # Aggregate statistics
    # --------------------------------------------------------------
    plain_vertical_doors = {"door", "windoweddoor"}
    button_vertical_doors = {"doorwbuttons", "windoweddoorwbuttons"}
    plain_hatches = {"hatch"}
    button_hatches = {"hatchwbuttons"}
    vertical_doors_total = sum(door_class_counts[key] for key in plain_vertical_doors | button_vertical_doors)
    vertical_buttons = sum(door_class_counts[key] for key in button_vertical_doors)
    hatch_total_plain = sum(door_class_counts[key] for key in plain_hatches)
    hatch_total_buttons = sum(door_class_counts[key] for key in button_hatches)

    platform_widths = Counter(sample["relative"][2] for sample in hatch_platform_samples)
    platform_heights = Counter(sample["relative"][3] for sample in hatch_platform_samples)
    platform_dx = Counter(sample["relative"][0] for sample in hatch_platform_samples)
    platform_dy = Counter(sample["relative"][1] for sample in hatch_platform_samples)
    recommended_platform = {
        "prefab": "platform",
        "width": platform_widths.most_common(1)[0][0] if platform_widths else 128,
        "height": platform_heights.most_common(1)[0][0] if platform_heights else 27,
        "offsetX": platform_dx.most_common(1)[0][0] if platform_dx else 0,
        "offsetY": platform_dy.most_common(1)[0][0] if platform_dy else -1,
    }

    light_spacing_median = median_or_none(light_gaps_all)
    light_q1, light_q3 = quartiles(light_gaps_all)
    lamp_spacing_median = median_or_none(lamp_gaps_all)
    lamp_q1, lamp_q3 = quartiles(lamp_gaps_all)

    def round_to_grid(value: float | None, grid: int = 16) -> int | None:
        if value is None:
            return None
        return max(grid, int(round(value / grid) * grid))

    extinguisher_room_counts = Counter()
    for room in extinguisher_hulls:
        lowered = room.lower()
        if "reactor" in lowered:
            extinguisher_room_counts["reactor"] += 1
        elif "engine" in lowered:
            extinguisher_room_counts["engine"] += 1
        elif "command" in lowered:
            extinguisher_room_counts["command"] += 1
        else:
            extinguisher_room_counts[room or "<empty>"] += 1
    locker_room_counts = Counter()
    for room in locker_hulls:
        lowered = room.lower()
        if "airlock" in lowered:
            locker_room_counts["airlock"] += 1
        elif "docking" in lowered:
            locker_room_counts["docking"] += 1
        else:
            locker_room_counts[room or "<empty>"] += 1

    # Outer armour candidates: genuine shell/slope/fin structures. Do not
    # match generic words like "background" or "inwallcap".
    armour_pattern = re.compile(r"(slope|shell|fin)", re.IGNORECASE)
    armour_candidates = []
    for identifier, count in structure_counts.items():
        record = structures_catalog.get(identifier, {})
        if armour_pattern.search(identifier) or armour_pattern.search(str(record.get("tags", ""))):
            armour_candidates.append(
                {
                    "identifier": identifier,
                    "count": count,
                    "width": record.get("width"),
                    "height": record.get("height"),
                    "scale": record.get("scale"),
                    "renderWidth": record.get("render_width"),
                    "renderHeight": record.get("render_height"),
                }
            )
    armour_candidates.sort(key=lambda entry: (-entry["count"], entry["identifier"]))

    # Validate recommendations exist in the extracted catalog.
    recommendations_errors: list[str] = []
    for item_identifier in (
        "doorwbuttons",
        "hatchwbuttons",
        "lamp",
        "extinguisher",
        "coilgunammobox",
        "divingsuitlocker",
    ):
        if item_identifier not in items_catalog:
            recommendations_errors.append(f"missing item prefab: {item_identifier}")
    if recommended_platform["prefab"] not in structures_catalog:
        recommendations_errors.append(f"missing structure prefab: {recommended_platform['prefab']}")

    report = {
        "generatedBy": "tools/mine_vanilla_subs.py",
        "gameDir": str(game_dir),
        "submarineDirectory": str(sub_dir),
        "scannedSubmarines": [path.name for path in sub_paths],
        "submarineCount": len(sub_paths),
        "catalog": str(Path(args.catalog)),
        "doorUsage": {
            "doorClassCounts": dict(door_class_counts.most_common()),
            "doorClassTotal": sum(door_class_counts.values()),
            "verticalDoorCounts": {key: door_class_counts[key] for key in sorted(plain_vertical_doors | button_vertical_doors)},
            "verticalDoorButtons": vertical_buttons,
            "verticalDoorTotal": vertical_doors_total,
            "doorwbuttonsRatio": vertical_buttons / vertical_doors_total if vertical_doors_total else None,
            "hatchCounts": {key: door_class_counts[key] for key in sorted(plain_hatches | button_hatches)},
            "hatchButtons": hatch_total_buttons,
            "hatchTotal": hatch_total_plain + hatch_total_buttons,
            "hatchwbuttonsRatio": hatch_total_buttons / (hatch_total_plain + hatch_total_buttons)
            if (hatch_total_plain + hatch_total_buttons)
            else None,
            "dockingHatchCount": door_class_counts.get("dockinghatch", 0),
            "ductblockCount": door_class_counts.get("ductblock", 0),
        },
        "hatchPlatform": {
            "horizontalHatches": hatch_total,
            "withPlatform": hatch_with_platform,
            "withPlatformRatio": hatch_with_platform / hatch_total if hatch_total else None,
            "withoutExactPlatform": hatch_without_exact_platform,
            "widthDistribution": dict(platform_widths.most_common()),
            "heightDistribution": dict(platform_heights.most_common()),
            "offsetXDistribution": dict(platform_dx.most_common()),
            "offsetYDistribution": dict(platform_dy.most_common()),
            "recommended": recommended_platform,
            "samples": hatch_platform_samples,
        },
        "lighting": {
            "lightPrefabCounts": dict(light_counts.most_common()),
            "totalLights": sum(light_counts.values()),
            "perSubmarineLightCount": per_sub_lights,
            "lightSpacing": {
                "median": light_spacing_median,
                "q1": light_q1,
                "q3": light_q3,
                "samples": len(light_gaps_all),
                "recommendedGridSpacing": round_to_grid(light_spacing_median),
            },
            "lampSpacing": {
                "median": lamp_spacing_median,
                "q1": lamp_q1,
                "q3": lamp_q3,
                "samples": len(lamp_gaps_all),
                "recommendedGridSpacing": round_to_grid(lamp_spacing_median),
            },
            "lightGapsBySubmarine": light_gaps_by_sub,
        },
        "survival": {
            "extinguisher": {
                "total": sum(survival_counts["extinguisher"].values()),
                "identifiers": dict(survival_counts["extinguisher"]),
                "hullRoomCounts": dict(extinguisher_room_counts),
                "perSubmarineMedian": median_or_none(
                    [sum(1 for item in read_sub(path).findall("Item") if (item.get("identifier") or "") == "extinguisher") for path in sub_paths]
                ),
            },
            "divingsuitlocker": {
                "total": sum(survival_counts["divingsuitlocker"].values()),
                "hullRoomCounts": dict(locker_room_counts),
            },
            "ammoContainers": {
                "total": sum(survival_counts["ammo"].values()),
                "identifiers": dict(survival_counts["ammo"].most_common()),
                "coilgunAmmo": dict(crossgun_ammo_counts.most_common()),
                "coilgunLoaders": item_counts.get("coilgunloader", 0),
                "ammoPerLoader": (
                    sum(crossgun_ammo_counts.values()) / item_counts.get("coilgunloader", 0)
                    if item_counts.get("coilgunloader", 0)
                    else None
                ),
            },
            "topItemIdentifiers": dict(item_counts.most_common(80)),
        },
        "outerArmor": {
            "topStructureIdentifiers": dict(structure_counts.most_common(80)),
            "armourCandidates": armour_candidates,
            "recommendedSlopePrefabs": [entry["identifier"] for entry in armour_candidates[:8]],
        },
        "perSubmarine": per_sub_summary,
        "recommendations": {
            "horizontalDoorPrefab": "doorwbuttons",
            "verticalHatchPrefab": "hatchwbuttons",
            "hatchPlatform": recommended_platform,
            "lampPrefab": "lamp",
            "lampGridSpacing": round_to_grid(lamp_spacing_median),
            "lightSourceGridSpacing": round_to_grid(light_spacing_median),
            "extinguisherPrefab": "extinguisher",
            "ammoPrefab": "coilgunammobox",
            "lockerPrefab": "divingsuitlocker",
        },
        "validationErrors": recommendations_errors,
    }

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"design rules written: {output} ({output.stat().st_size} bytes)")
    print(f"scanned {len(sub_paths)} submarines")
    print(f"doorwbuttons ratio: {report['doorUsage']['doorwbuttonsRatio']:.3f}")
    print(f"hatchwbuttons ratio: {report['doorUsage']['hatchwbuttonsRatio']:.3f}")
    print(
        "hatch platform:",
        recommended_platform,
        f"({hatch_with_platform}/{hatch_total} hatches have a nearby platform)",
    )
    print(
        "light spacing median:",
        light_spacing_median,
        "-> grid", round_to_grid(light_spacing_median),
        "  lamp median:", lamp_spacing_median,
    )
    print("extinguishers:", report["survival"]["extinguisher"]["total"],
          "lockers:", report["survival"]["divingsuitlocker"]["total"],
          "ammo:", report["survival"]["ammoContainers"]["total"])
    print("top armour candidates:", [entry["identifier"] for entry in armour_candidates[:8]])
    if recommendations_errors:
        print(f"ERROR: validation errors: {recommendations_errors}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
