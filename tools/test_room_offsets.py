"""Verify a regenerated room against official source relative offsets.

This is the single-room gate required before reconnecting rooms or adding the
auto shell. It does not use mirrorX and does not run Auto-Shell.
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compiler.module_extractor import load_sub_root, remap_module_payload, _rect_xml  # noqa: E402
from compiler.rect_geometry import rect_bounds, rect_center  # noqa: E402

GAME = Path(r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma")
SOURCE = GAME / "Content" / "Submarines" / "Remora.sub"
MODULE = ROOT / "modules" / "remora_gunnery.json"


def main() -> int:
    module = json.loads(MODULE.read_text(encoding="utf-8"))
    root = load_sub_root(SOURCE)
    source_hull = next(h for h in root.findall("Hull") if h.get("ID") == "23")
    source_rect = _rect_xml(source_hull)
    local_hull = module["hulls"][0]["rect"]
    origin = (source_rect["x"] - local_hull["x"], source_rect["y"] - local_hull["y"])

    source_items = {i.get("ID"): i for i in root.findall("Item")}
    mismatches = []
    checked = 0
    for item in module["items"]:
        if item["id"] == "i293":
            # Synthetic official coilgun support relocated into the room; the
            # source room did not contain it in this hull.
            continue
        source = source_items.get(item["id"].removeprefix("i"))
        if source is None:
            continue  # synthetic coilgun support
        expected = _rect_xml(source)
        actual = item["sourceRect"]
        checked += 1
        if (
            actual["x"] + origin[0] != expected["x"]
            or actual["y"] + origin[1] != expected["y"]
            or actual["width"] != expected["width"]
            or actual["height"] != expected["height"]
        ):
            mismatches.append(
                {
                    "id": item["id"],
                    "expected": expected,
                    "actualPlusOrigin": {
                        "x": actual["x"] + origin[0],
                        "y": actual["y"] + origin[1],
                        "width": actual["width"],
                        "height": actual["height"],
                    },
                }
            )

    hull_left, hull_bottom, hull_right, hull_top = rect_bounds(local_hull)
    boundary_prefabs = {
        "door", "doorwbuttons", "windoweddoor", "windoweddoorwbuttons",
        "hatch", "hatchwbuttons", "dockinghatch", "delaycomponent",
        "motiondetector", "waterdetector", "notcomponent", "ductblock",
        "relaycomponent", "signalcheckcomponent",
    }
    outside = []
    outside_whitelisted = []
    for item in module["items"]:
        cx, cy = rect_center(item["sourceRect"])
        if not (hull_left <= cx <= hull_right and hull_bottom <= cy <= hull_top):
            row = {"id": item["id"], "prefab": item["prefab"], "center": [cx, cy]}
            if item["prefab"] in boundary_prefabs or item["prefab"].endswith("wire"):
                outside_whitelisted.append(row)
            else:
                outside.append(row)

    payload = remap_module_payload(module, "single_room")
    no_shell = not any(s.get("layer") == "AI_BasicShell" for s in payload["structures"])
    result = {
        "ok": not mismatches and not outside and no_shell,
        "module": str(MODULE),
        "origin": origin,
        "checkedSources": checked,
        "mismatches": mismatches,
        "outside": outside,
        "outsideWhitelisted": outside_whitelisted,
        "payloadCounts": {key: len(value) for key, value in payload.items()},
        "autoShell": no_shell,
    }
    out = ROOT / "logs" / "phase5c_rework" / "room_offset_validation.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
