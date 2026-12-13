"""Phase 4 official-submarine roundtrip test.

Extract a complete official .sub as a single module, rebuild it through
editor.clear_all + editor.build_batch, take a snapshot, wait for the editor
autosave, then compare the saved XML against the extracted module.

Run while Barotrauma is in the Submarine Editor (Edit Mode):
  python tools/test_phase4_roundtrip.py --sub ".../Barsuk.sub" --log-dir logs/phase4
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import traceback
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.autosave_verify import (  # noqa: E402
    latest_autosave,
    read_sub_xml,
    save_evidence,
    wait_for_new_autosave,
)
from agent.bridge_client import BridgeClient, BridgeError  # noqa: E402
from compiler.module_extractor import (  # noqa: E402
    extract_whole_sub,
    remap_module_payload,
    write_module,
)

DEFAULT_GAME = Path(r"D:\Program Files (x86)\Steam\steamapps\common\Barotrauma")
WIRE_COMPONENT_TAGS = {"Wire"}


def _attr(element: ET.Element, *names: str) -> str | None:
    lowered = {key.lower(): value for key, value in element.attrib.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


def _bool(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes")


def _float(value: str | None, default: float = 0.0) -> float:
    try:
        return float(default if value in (None, "") else value)
    except ValueError:
        return default


def _int(value: str | None, default: int = 0) -> int:
    try:
        return int(default if value in (None, "") else value)
    except ValueError:
        return default


def _rect(element: ET.Element) -> tuple[int, int, int, int]:
    raw = element.get("rect") or "0,0,0,0"
    parts = [int(float(part)) for part in raw.split(",")]
    return tuple(parts)  # type: ignore[return-value]


def _norm_float(value: float) -> float:
    return round(float(value), 3)


def _first_component(element: ET.Element, name: str) -> ET.Element | None:
    for child in element:
        if child.tag.lower() == name.lower():
            return child
    return None


def _item_record(element: ET.Element) -> dict:
    light = _first_component(element, "LightComponent")
    relay = _first_component(element, "RelayComponent")
    return {
        "prefab": element.get("identifier") or "",
        "rect": _rect(element),
        "scale": _norm_float(_float(_attr(element, "Scale", "scale"), 1.0)),
        "flippedX": _bool(_attr(element, "flippedX", "flippedx")),
        "flippedY": _bool(_attr(element, "flippedY", "flippedy")),
        "lightOn": _bool(_attr(light, "IsOn")) if light is not None else None,
        "relayOn": _bool(_attr(relay, "IsOn")) if relay is not None else None,
    }


def _structure_record(element: ET.Element) -> tuple:
    return (
        element.get("identifier") or "",
        _rect(element),
        _norm_float(_float(_attr(element, "Scale", "scale"), 1.0)),
        _bool(_attr(element, "flippedX", "flippedx")),
        _bool(_attr(element, "flippedY", "flippedy")),
    )


def _wire_link_index(root: ET.Element) -> dict[str, list[tuple[str, str]]]:
    endpoints: dict[str, list[tuple[str, str]]] = {}
    for item in root.findall("Item"):
        panel = _first_component(item, "ConnectionPanel")
        if panel is None:
            continue
        owner = item.get("ID") or ""
        for connection in panel:
            if connection.tag.lower() not in ("input", "output"):
                continue
            pin = connection.get("name") or ""
            for link in connection.findall("link"):
                wire_id = link.get("w")
                if wire_id:
                    endpoints.setdefault(wire_id, []).append((owner, pin))
    return endpoints


def _saved_waypoint_graph(root: ET.Element) -> dict:
    waypoints = root.findall("WayPoint")
    ids = {wp.get("ID") for wp in waypoints}
    adjacency: dict[str, set[str]] = {wp.get("ID") or "": set() for wp in waypoints}
    ladders = 0
    for wp in waypoints:
        owner = wp.get("ID") or ""
        if wp.get("ladders"):
            ladders += 1
        for key, value in wp.attrib.items():
            if key.lower().startswith("linkedto") and value in ids:
                adjacency[owner].add(value)
                adjacency[value].add(owner)
    visited: set[str] = set()
    components = 0
    for start in adjacency:
        if start in visited:
            continue
        components += 1
        stack = [start]
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            stack.extend(adjacency[current] - visited)
    return {
        "count": len(waypoints),
        "ladderWaypoints": ladders,
        "components": components,
        "adjacency": adjacency,
    }


def _count_wires_in_saved(root: ET.Element) -> tuple[int, int]:
    endpoints = _wire_link_index(root)
    dual = 0
    single = 0
    for values in endpoints.values():
        unique = set(values)
        if len(unique) >= 2:
            dual += 1
        else:
            single += 1
    return dual, single


def _match_records(expected: list[tuple], actual: list[tuple]) -> tuple[int, list[tuple]]:
    actual_counter = Counter(actual)
    matched = 0
    missing: list[tuple] = []
    for record in expected:
        if actual_counter[record] > 0:
            actual_counter[record] -= 1
            matched += 1
        else:
            missing.append(record)
    return matched, missing


def _write_json(path: Path, value: object) -> None:
    def safe(obj: object) -> object:
        if isinstance(obj, dict):
            return {str(key): safe(item) for key, item in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [safe(item) for item in obj]
        return obj

    path.write_text(json.dumps(safe(value), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sub", default=str(DEFAULT_GAME / "Content" / "Submarines" / "Barsuk.sub"))
    parser.add_argument("--log-dir", default=str(ROOT / "logs" / "phase4"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47621)
    parser.add_argument("--wait-autosave", type=float, default=420.0)
    parser.add_argument("--no-autosave", action="store_true")
    parser.add_argument("--skip-extract", action="store_true")
    args = parser.parse_args()

    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    module_path = log_dir / "official_barsuk_full.json"
    if args.skip_extract and module_path.exists():
        module = json.loads(module_path.read_text(encoding="utf-8"))
    else:
        module = extract_whole_sub(args.sub, module_id=Path(args.sub).stem.lower())
        write_module(module, module_path)
    payload = remap_module_payload(module, instance_id="rt")
    (log_dir / "roundtrip_payload.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    bridge = BridgeClient(host=args.host, port=args.port, timeout=180.0)
    previous_autosave = None if args.no_autosave else latest_autosave()
    result: dict = {
        "phase": 4,
        "submarine": Path(args.sub).name,
        "module": str(module_path),
        "sourceCounts": {
            "hulls": len(module["hulls"]),
            "structures": len(module["structures"]),
            "gaps": len(module["gaps"]),
            "items": len(module["items"]),
            "wires": len(module["wires"]),
            "waypoints": len(module["waypoints"]),
        },
        "checks": [],
    }

    def check(name: str, ok: bool, detail: object = None) -> None:
        result["checks"].append({"name": name, "ok": bool(ok), "detail": detail})

    try:
        bridge.clear_all()
        build = bridge.build_batch(payload)
        result["build"] = build
        snapshot = bridge.get_snapshot()
        _write_json(log_dir / "roundtrip_snapshot.json", snapshot)
        snapshot_counts = snapshot.get("counts", {})
        normal_item_count = sum(1 for item in module["items"] if not item.get("isWire"))
        dangling_wire_item_count = sum(1 for item in module["items"] if item.get("isWire"))
        expected_counts = {
            "hulls": len(payload["hulls"]),
            "structures": len(payload["structures"]),
            "gaps": len(payload["gaps"]),
            "items": normal_item_count,
            "wires": len(payload["wires"]) + dangling_wire_item_count,
            "waypoints": len(payload["waypoints"]),
        }
        check("snapshotCountsMatchPayload", snapshot_counts == expected_counts,
              {"snapshot": snapshot_counts, "expected": expected_counts})

        if not args.no_autosave:
            new_autosave = wait_for_new_autosave(previous_autosave, timeout=args.wait_autosave)
            if new_autosave is None:
                check("autosaveArrived", False, "timeout")
            else:
                result["autosave"] = str(new_autosave)
                check("autosaveArrived", True, new_autosave.name)
                raw_copy, xml_copy = save_evidence(new_autosave, log_dir, stem="roundtrip_barsuk")
                raw_root = ET.fromstring(read_sub_xml(raw_copy))
                saved_path = xml_copy
                saved_root = ET.fromstring(saved_path.read_text(encoding="utf-8"))

                saved_hulls = [
                    (h.get("RoomName") or "", _rect(h))
                    for h in raw_root.findall("Hull")
                ]
                expected_hulls = [
                    (h.get("roomName", ""), (h["rect"]["x"], h["rect"]["y"], h["rect"]["width"], h["rect"]["height"]))
                    for h in module["hulls"]
                ]
                check("hullRectsAndRoomsExact", Counter(saved_hulls) == Counter(expected_hulls),
                      {"saved": len(saved_hulls), "expected": len(expected_hulls)})

                saved_structures = [_structure_record(s) for s in raw_root.findall("Structure")]
                expected_structures = [
                    (
                        s["prefab"],
                        (s["rect"]["x"], s["rect"]["y"], s["rect"]["width"], s["rect"]["height"]),
                        _norm_float(s.get("scale", 1.0)),
                        bool(s.get("flippedX", False)),
                        bool(s.get("flippedY", False)),
                    )
                    for s in module["structures"]
                ]
                matched_structures, missing_structures = _match_records(expected_structures, saved_structures)
                check("structureCount", len(saved_structures) == len(module["structures"]),
                      {"saved": len(saved_structures), "expected": len(module["structures"])})
                check("structureRectsScalesFlipsExact",
                      not missing_structures and matched_structures == len(expected_structures),
                      {"matched": matched_structures, "missingSample": missing_structures[:5]})

                # The saved item list contains all normal items plus the wire items
                # created by the wire command. Compare every expected normal item
                # (including loose wires preserved as ordinary items).
                saved_items = [_item_record(i) for i in raw_root.findall("Item")]
                normal_expected = [i for i in module["items"] if not i.get("isWire")]
                expected_normal = [
                    (
                        i["prefab"],
                        (i["sourceRect"]["x"], i["sourceRect"]["y"], i["sourceRect"]["width"], i["sourceRect"]["height"]),
                        _norm_float(i.get("scale", 1.0)),
                        bool(i.get("flippedX", False)),
                        bool(i.get("flippedY", False)),
                        i.get("componentProperties", {}).get("LightComponent.IsOn"),
                    )
                    for i in normal_expected
                ]
                saved_normal_tuples = [
                    (
                        i["prefab"], i["rect"], i["scale"], i["flippedX"], i["flippedY"], i["lightOn"]
                    )
                    for i in saved_items
                ]
                matched_items, missing_items = _match_records(expected_normal, saved_normal_tuples)
                expected_saved_item_count = len(module["items"]) + len(module["wires"])
                check("savedTotalItemCount", len(saved_items) == expected_saved_item_count,
                      {"saved": len(saved_items), "expected": expected_saved_item_count})
                check("itemsRectsScalesFlipsLightsExact",
                      not missing_items and matched_items == len(expected_normal),
                      {"matched": matched_items, "missingSample": missing_items[:5]})

                dual_wires, single_wires = _count_wires_in_saved(raw_root)
                check("wireCountExact", dual_wires == len(module["wires"]),
                      {"dualEnded": dual_wires, "singleEnded": single_wires,
                       "expected": len(module["wires"])})

                expected_lights = Counter()
                for item in module["items"]:
                    light_on = item.get("componentProperties", {}).get("LightComponent.IsOn")
                    if light_on is not None:
                        expected_lights[(item["prefab"], bool(light_on))] += 1
                saved_lights = Counter()
                for item in raw_root.findall("Item"):
                    light = _first_component(item, "LightComponent")
                    if light is not None and light.get("IsOn") is not None:
                        saved_lights[(item.get("identifier") or "", _bool(light.get("IsOn")))] += 1
                check("lightStatesExactByPrefab", saved_lights == expected_lights,
                      {"savedTrue": sum(v for (p, on), v in saved_lights.items() if on),
                       "expectedTrue": sum(v for (p, on), v in expected_lights.items() if on),
                       "savedTotal": sum(saved_lights.values()), "expectedTotal": sum(expected_lights.values())})

                expected_relays = Counter()
                for item in module["items"]:
                    relay_on = item.get("componentProperties", {}).get("RelayComponent.IsOn")
                    if relay_on is not None:
                        expected_relays[(item["prefab"], bool(relay_on))] += 1
                saved_relays = Counter()
                for item in raw_root.findall("Item"):
                    relay = _first_component(item, "RelayComponent")
                    if relay is not None and relay.get("IsOn") is not None:
                        saved_relays[(item.get("identifier") or "", _bool(relay.get("IsOn")))] += 1
                check("relayStatesExactByPrefab", saved_relays == expected_relays,
                      {"saved": [[list(key), value] for key, value in saved_relays.items()],
                       "expected": [[list(key), value] for key, value in expected_relays.items()]})

                ladder_expected = sum(1 for wp in module["waypoints"] if wp.get("ladderItemId"))
                graph = _saved_waypoint_graph(raw_root)
                check("waypointCountExact", graph["count"] == len(module["waypoints"]),
                      {"saved": graph["count"], "expected": len(module["waypoints"])})
                check("ladderWaypointsBound", graph["ladderWaypoints"] == ladder_expected,
                      {"saved": graph["ladderWaypoints"], "expected": ladder_expected})
                expected_adjacency: dict[str, set[str]] = {
                    wp["id"]: set(wp.get("connections", [])) for wp in module["waypoints"]
                }
                for wp in module["waypoints"]:
                    for target in wp.get("connections", []):
                        expected_adjacency.setdefault(wp["id"], set()).add(target)
                        expected_adjacency.setdefault(target, set()).add(wp["id"])
                visited: set[str] = set()
                expected_components = 0
                for start in expected_adjacency:
                    if start in visited:
                        continue
                    expected_components += 1
                    stack = [start]
                    while stack:
                        current = stack.pop()
                        if current in visited:
                            continue
                        visited.add(current)
                        stack.extend(expected_adjacency.get(current, set()) - visited)
                check("waypointGraphMatchesSource", graph["components"] == expected_components,
                      {"savedComponents": graph["components"], "sourceComponents": expected_components,
                       "count": graph["count"]})

                result["savedCounts"] = {
                    "hulls": len(saved_hulls),
                    "structures": len(saved_structures),
                    "items": len(saved_items),
                    "dualWires": dual_wires,
                    "waypoints": graph["count"],
                    "ladderWaypoints": graph["ladderWaypoints"],
                    "waypointComponents": graph["components"],
                }
                result["savedEvidence"] = {"raw": str(raw_copy), "xml": str(saved_path)}
    except BridgeError as exc:
        check("bridgeCall", False, exc.summary())
        result["error"] = exc.summary()
    except Exception as exc:  # noqa: BLE001
        check("unexpected", False, f"{type(exc).__name__}: {exc}")
        result["error"] = traceback.format_exc()

    result["ok"] = bool(result["checks"]) and all(c["ok"] for c in result["checks"])
    _write_json(log_dir / "roundtrip_result.json", result)
    failed = [c for c in result["checks"] if not c["ok"]]
    print(json.dumps({k: v for k, v in result.items() if k != "checks"}, ensure_ascii=False, indent=2))
    for item in result["checks"]:
        print(("OK  " if item["ok"] else "FAIL") + " " + item["name"] + " " +
              json.dumps(item["detail"], ensure_ascii=False))
    if failed:
        print(f"ROUNDTRIP FAILED: {len(failed)} check(s)")
        return 2
    print(f"ROUNDTRIP PASSED: {len(result['checks'])} checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
