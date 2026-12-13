#!/usr/bin/env python3
"""Extract real Barotrauma vanilla item/structure prefab data into a JSON catalog.

The compiler must never guess prefab identifiers, sizes or connection pin names.
This script parses the locally installed game content XML (Content/Items and the
structure prefab XML files) and writes compiler/vanilla_catalog.json.

Output highlights per item:
  identifier, scale, sprite raw/render sizes (px), body size, tags, components,
  connection pins (name/kind/maxwires/displayname), door/ladder/pump/engine/
  reactor/turret/powercontainer attributes.

Usage:
  python tools/extract_item_catalog.py
  python tools/extract_item_catalog.py --game-dir "D:/.../Barotrauma" --output compiler/vanilla_catalog.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

DEFAULT_GAME_DIR = r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma"

# Base item prefabs that must exist for the Phase 2B scout compiler.
REQUIRED_ITEMS = [
    "reactor1",
    "pump",
    "engine",
    "oxygenerator",
    "navterminal",
    "supercapacitor",
    "coilgun",
    "periscope",
    "door",
    "hatch",
    "ladder",
    "lamp",
    "junctionbox",
    "wire",
    "coilgunloader",
    "divingsuitlocker",
    "fabricator",
    "deconstructor",
    "medcabinet",
    "memorycomponent",
    "dividecomponent",
    "multiplycomponent",
    # Phase 3.2: vanilla-proven passage / lighting / survival prefabs.
    "doorwbuttons",
    "hatchwbuttons",
    "coilgunammobox",
    "extinguisher",
    "relaycomponent",
]
REQUIRED_STRUCTURES = ["ff_x_wall", "ff_y_wall", "platform"]

STRUCTURE_FILES = [
    "Content/Map/StructurePrefabs.xml",
    "Content/Map/Outposts/OutpostStructurePrefabs.xml",
    "Content/Map/Pirates/PirateStructures.xml",
    "Content/Map/Thalamus/thalamusstructures.xml",
    "Content/Items/Shipwrecks/StructurePrefabsWrecked.xml",
]


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_int(value: str | None, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def parse_float(value: str | None, default: float = 1.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def parse_rect(value: str | None) -> dict | None:
    if not value:
        return None
    parts = [p.strip() for p in value.split(",")]
    if len(parts) != 4:
        return None
    try:
        x, y, w, h = (int(float(p)) for p in parts)
    except ValueError:
        return None
    return {"x": x, "y": y, "width": w, "height": h}


def attributes_dict(element: ET.Element) -> dict:
    return {local(k): v for k, v in element.attrib.items()}


def extract_item(item: ET.Element, source: str) -> dict:
    identifier = (item.get("identifier") or "").strip()
    # Content uses both `scale` and `Scale` casing (e.g. the engine prefab uses
    # Scale="0.5"), so read both explicitly.
    scale = parse_float(item.get("scale") or item.get("Scale"), 1.0)
    sprite = None
    body = None
    connections: list[dict] = []
    components: list[str] = []
    special: dict[str, dict] = {}

    for child in item:
        name = local(child.tag)
        components.append(name)
        if name == "sprite" and sprite is None:
            sprite = {
                "texture": child.get("texture"),
                "source_rect": parse_rect(child.get("sourcerect")),
                "raw_width": parse_rect(child.get("sourcerect"))["width"] if parse_rect(child.get("sourcerect")) else 0,
                "raw_height": parse_rect(child.get("sourcerect"))["height"] if parse_rect(child.get("sourcerect")) else 0,
            }
        elif name == "body":
            body = {
                "width": parse_int(child.get("width")) or None,
                "height": parse_int(child.get("height")) or None,
                "radius": parse_int(child.get("radius")) or None,
            }
        elif name == "connectionpanel":
            for pin in child:
                kind = local(pin.tag)
                if kind not in ("input", "output"):
                    continue
                pin_name = (pin.get("name") or "").strip()
                if not pin_name:
                    continue
                connections.append(
                    {
                        "name": pin_name,
                        "kind": kind,
                        "maxwires": parse_int(pin.get("maxwires"), 5),
                        "displayname": pin.get("displayname"),
                        "fallbackdisplayname": pin.get("fallbackdisplayname"),
                        "ispower": (pin.get("ispower") or "").strip().lower() in ("true", "1", "yes"),
                    }
                )
        elif name in (
            "door",
            "ladder",
            "pump",
            "engine",
            "reactor",
            "turret",
            "controller",
            "steering",
            "powercontainer",
            "oxygenator",
            "lightcomponent",
            "itemcontainer",
            "holdable",
            "staticbody",
            "wire",
        ) and name not in special:
            special[name] = attributes_dict(child)

    raw_w = int(sprite["raw_width"]) if sprite else 0
    raw_h = int(sprite["raw_height"]) if sprite else 0
    render_w = int(raw_w * scale) if raw_w else 0
    render_h = int(raw_h * scale) if raw_h else 0

    return {
        "identifier": identifier,
        "source": source,
        "scale": scale,
        "name": item.get("name"),
        "tags": [t.strip() for t in (item.get("tags") or item.get("Tags") or "").split(",") if t.strip()],
        "category": item.get("category"),
        "subcategory": item.get("subcategory"),
        "allowrotatingineditor": (item.get("allowrotatingineditor") or "").strip().lower() == "true",
        "sprite": sprite,
        "render_width": render_w,
        "render_height": render_h,
        "body": body,
        "components": sorted(set(components)),
        "connections": connections,
        "special": special,
    }


def extract_structure(element: ET.Element, source: str) -> dict:
    identifier = (element.get("identifier") or element.get("Identifier") or "").strip()
    scale = parse_float(element.get("scale"), 1.0)
    width = parse_int(element.get("width"))
    height = parse_int(element.get("height"))
    return {
        "identifier": identifier,
        "source": source,
        "scale": scale,
        "width": width,
        "height": height,
        "render_width": int(width * scale),
        "render_height": int(height * scale),
        "tags": [t.strip() for t in (element.get("tags") or "").split(",") if t.strip()],
        "category": element.get("category"),
        "body": (element.get("body") or "").strip().lower() == "true",
    }


def read_xml(path: Path) -> ET.Element | None:
    try:
        return ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None


def item_priority(record: dict) -> int:
    source = record["source"].lower()
    identifier = record["identifier"]
    if "assemblies" in source:
        return 3
    if "shipwrecks" in source or "wreck" in identifier:
        return 2
    if "legacy" in source:
        return 2
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract vanilla Barotrauma prefab catalog")
    parser.add_argument("--game-dir", default=os.environ.get("BARO_GAME_DIR", DEFAULT_GAME_DIR))
    parser.add_argument("--output", default=str(Path(__file__).resolve().parent.parent / "compiler" / "vanilla_catalog.json"))
    args = parser.parse_args()

    game_dir = Path(args.game_dir)
    if not (game_dir / "Content" / "Items").is_dir():
        print(f"ERROR: Content/Items not found under {game_dir}", file=sys.stderr)
        return 1

    items: dict[str, dict] = {}
    item_candidates: dict[str, list[dict]] = {}

    for path in sorted((game_dir / "Content" / "Items").rglob("*.xml")):
        root = read_xml(path)
        if root is None:
            continue
        rel_source = str(path.relative_to(game_dir)).replace("\\", "/")
        if local(root.tag) == "item":
            candidates = [root]
        elif local(root.tag) == "items":
            candidates = [child for child in root if local(child.tag) == "item"]
        else:
            continue
        for child in candidates:
            record = extract_item(child, rel_source)
            if not record["identifier"]:
                continue
            item_candidates.setdefault(record["identifier"], []).append(record)

    for identifier, candidates in item_candidates.items():
        candidates.sort(key=item_priority)
        items[identifier] = candidates[0]

    structures: dict[str, dict] = {}
    for rel in STRUCTURE_FILES:
        path = game_dir / rel
        root = read_xml(path)
        if root is None:
            continue
        for child in root:
            if local(child.tag) == "structure" or (
                child.get("identifier") is not None and child.get("width") is not None and child.get("height") is not None
            ):
                record = extract_structure(child, rel)
                if record["identifier"] and record["identifier"] not in structures:
                    structures[record["identifier"]] = record

    missing_items = [i for i in REQUIRED_ITEMS if i not in items]
    missing_structures = [s for s in REQUIRED_STRUCTURES if s not in structures]
    if missing_items or missing_structures:
        print(f"ERROR: missing required prefabs: items={missing_items} structures={missing_structures}", file=sys.stderr)
        return 1

    catalog = {
        "generatedBy": "tools/extract_item_catalog.py",
        "gameDir": str(game_dir),
        "itemCount": len(items),
        "structureCount": len(structures),
        "requiredItems": REQUIRED_ITEMS,
        "requiredStructures": REQUIRED_STRUCTURES,
        "items": items,
        "structures": structures,
    }

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"catalog written: {output} ({output.stat().st_size} bytes)")
    print(f"items: {len(items)}  structures: {len(structures)}")
    print("required device summary:")
    for identifier in REQUIRED_ITEMS:
        rec = items[identifier]
        pins = ", ".join(f"{p['name']}[{p['kind'][0]},{p['maxwires']}]" for p in rec["connections"]) or "(none)"
        print(
            f"  {identifier:16s} {rec['render_width']:4d}x{rec['render_height']:4d}px "
            f"scale={rec['scale']} pins: {pins}"
        )
    for identifier in REQUIRED_STRUCTURES:
        rec = structures[identifier]
        print(f"  {identifier:16s} {rec['width']}x{rec['height']} scale={rec['scale']} body={rec['body']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
