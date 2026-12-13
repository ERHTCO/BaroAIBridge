#!/usr/bin/env python3
"""Phase 3.2 unified CLI: natural language / preset -> SubBlueprint -> live sub.

Examples:
  python tools/generate_sub.py --preset attack_mk2
  python tools/generate_sub.py --prompt "造一艘4人中型双炮攻击潜艇，带自动反应堆控制电路"
  python tools/generate_sub.py --preset attack_mk2 --compile-only

The default mode is the deterministic Phase 3.2 rectangular hull pipeline:
  SubBlueprint -> compiler/compiler.py (legacy) -> editor build.
The Phase 5A modular pipeline is available only with an explicit --pipeline modular.

The LLM mode uses any OpenAI-compatible chat completions API configured by:
  BARO_LLM_BASE_URL, BARO_LLM_API_KEY, BARO_LLM_MODEL
The preset mode needs no API key and is fully deterministic.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from agent.architect_agent import (  # noqa: E402
    AgentError,
    ArchitectAgent,
    LLMConfig,
    LLMError,
    ModularArchitectAgent,
    ModularPresetPlanner,
    OpenAICompatiblePlanner,
    OpenAICompatibleModularPlanner,
    PresetPlanner,
    _sanitize_slug,
    _system_prompt,
    default_blueprint_agent,
)
from agent.autosave_verify import (  # noqa: E402
    autosave_directory,
    latest_autosave,
    save_evidence,
    verify_autosave,
    wait_for_new_autosave,
)
from agent.bridge_client import BridgeClient  # noqa: E402
from agent.presets import get_preset, list_presets  # noqa: E402
from compiler import SubBlueprint, compile_blueprint  # noqa: E402
from compiler.module_assembler import assemble  # noqa: E402

LOG_DIR = PROJECT_ROOT / "logs" / "phase3"
CATALOG_PATH = PROJECT_ROOT / "compiler" / "vanilla_catalog.json"
MODULE_CATALOG_PATH = PROJECT_ROOT / "modules" / "catalog.json"


def setup_logging() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / "generate_sub.log"
    logging.basicConfig(
        filename=str(path),
        filemode="a",
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )
    return path


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BaroAIBridge Phase 3.2 rectangular SubBlueprint generator")
    parser.add_argument("--prompt", help="natural-language requirement (LLM mode)")
    parser.add_argument("--preset", choices=list_presets(), help="offline deterministic preset")
    parser.add_argument("--pipeline", choices=["legacy", "modular"], default="legacy",
                        help="default legacy (Phase 3.2 SubBlueprint); modular is opt-in")
    parser.add_argument("--list-presets", action="store_true", help="print available presets")
    parser.add_argument("--compile-only", action="store_true", help="compile to JSON without touching the game")
    parser.add_argument("--catalog", default=str(CATALOG_PATH))
    parser.add_argument("--log-dir", default=str(PROJECT_ROOT / "logs" / "phase3"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=47621)
    parser.add_argument("--wait-autosave", type=float, default=360.0,
                        help="seconds to wait for the editor autosave (0 disables)")
    parser.add_argument("--no-wait-autosave", action="store_true")
    return parser


def load_catalog(path: Path) -> dict:
    if not path.is_file():
        raise SystemExit(
            f"catalog not found: {path}\nRun: python tools/extract_item_catalog.py"
        )
    return json.loads(path.read_text(encoding="utf-8"))


def load_module_catalog() -> dict:
    if not MODULE_CATALOG_PATH.is_file():
        raise SystemExit(
            f"module catalog not found: {MODULE_CATALOG_PATH}\n"
            "Run: python tools/build_module_library.py"
        )
    return json.loads(MODULE_CATALOG_PATH.read_text(encoding="utf-8"))


def modular_mode(args) -> bool:
    if args.pipeline == "modular":
        return True
    # Phase 3.2 is the default. Only an explicit --pipeline modular selects the
    # Phase 5A module assembler, including for natural-language prompts.
    return False


def make_planner(args, catalog: dict):
    if args.preset:
        return PresetPlanner(args.preset), _sanitize_slug(args.preset)
    try:
        config = LLMConfig.from_env()
    except LLMError as exc:
        raise SystemExit(str(exc)) from exc
    return OpenAICompatiblePlanner(config, catalog), _sanitize_slug(args.prompt or "sub")


def compile_only(args, catalog: dict) -> int:
    planner, slug = make_planner(args, catalog)
    prompt = args.prompt or ""
    blueprint_data = planner.initial(prompt)
    (LOG_DIR / f"{slug}_blueprint.json").write_text(
        json.dumps(blueprint_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    blueprint = SubBlueprint.from_dict(blueprint_data)
    compiled = compile_blueprint(blueprint, catalog)
    summary = compiled.summary()
    (LOG_DIR / f"{slug}_compiled.json").write_text(
        json.dumps(compiled.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (LOG_DIR / f"{slug}_payload.json").write_text(
        json.dumps(compiled.payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    result = {
        "ok": True,
        "mode": "compile-only",
        "pipeline": "legacy",
        "slug": slug,
        "summary": summary,
        "designRules": summary.get("designRules"),
        "passability": summary.get("passability"),
        "lighting": summary.get("lighting"),
        "survival": summary.get("survival"),
    }
    (LOG_DIR / f"{slug}_result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"[generate_sub] compiled JSON saved to {LOG_DIR}")
    rules_source = PROJECT_ROOT / "compiler" / "vanilla_design_rules.json"
    if rules_source.is_file():
        shutil.copy2(rules_source, LOG_DIR / "vanilla_design_rules.json")
    return 0


def _make_modular_planner(args, module_catalog: dict):
    if args.preset:
        return ModularPresetPlanner(args.preset), _sanitize_slug(args.preset)
    config = LLMConfig.from_env()
    return OpenAICompatibleModularPlanner(config, module_catalog), _sanitize_slug(args.prompt or "modular")


def compile_only_modular(args, module_catalog: dict) -> int:
    planner, slug = _make_modular_planner(args, module_catalog)
    plan = planner.initial(args.prompt or "")
    plan_path = LOG_DIR / f"{slug}_assembly_plan.json"
    plan_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    payload, report = assemble(str(plan_path), root=PROJECT_ROOT)
    summary = ModularArchitectAgent.summary(plan, payload, report)
    (LOG_DIR / f"{slug}_payload.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (LOG_DIR / f"{slug}_assembly_report.json").write_text(
        json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    result = {
        "ok": True,
        "mode": "modular-compile-only",
        "pipeline": "modular",
        "slug": slug,
        "plan": str(plan_path),
        "summary": summary,
        "assemblyReport": report.to_dict(),
    }
    (LOG_DIR / f"{slug}_result.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"[generate_sub] modular payload/report saved to {LOG_DIR}")
    return 0


def _modular_autosave_summary(path: Path, payload: dict) -> dict:
    root = ET.fromstring(path.read_text(encoding="utf-8"))
    ai_layers = {"AI_Core", "AI_BasicShell"}

    def ai_elements(tag: str) -> list:
        return [
            element for element in root.findall(tag)
            if (element.get("Layer") or element.get("layer") or "AI_Core") in ai_layers
        ]

    counts = {
        "hulls": len(ai_elements("Hull")),
        "structures": len(ai_elements("Structure")),
        "gaps": len(ai_elements("Gap")),
        "items": len(ai_elements("Item")),
        "waypoints": len(ai_elements("WayPoint")),
    }
    all_counts = {
        "hulls": len(root.findall("Hull")),
        "structures": len(root.findall("Structure")),
        "gaps": len(root.findall("Gap")),
        "items": len(root.findall("Item")),
        "waypoints": len(root.findall("WayPoint")),
    }
    expected_items = len(payload["items"]) + len(payload["wires"])
    checks = [
        {"name": "hullCount", "ok": counts["hulls"] == len(payload["hulls"]),
         "detail": {"saved": counts["hulls"], "expected": len(payload["hulls"])}},
        {"name": "structureCount", "ok": counts["structures"] == len(payload["structures"]),
         "detail": {"saved": counts["structures"], "expected": len(payload["structures"])}},
        {"name": "gapCount", "ok": counts["gaps"] == len(payload["gaps"]),
         "detail": {"saved": counts["gaps"], "expected": len(payload["gaps"])}},
        {"name": "savedItemCount", "ok": counts["items"] == expected_items,
         "detail": {"saved": counts["items"], "expected": expected_items}},
        {"name": "waypointCount", "ok": counts["waypoints"] == len(payload["waypoints"]),
         "detail": {"saved": counts["waypoints"], "expected": len(payload["waypoints"])}},
    ]
    return {
        "ok": all(c["ok"] for c in checks),
        "checks": checks,
        "counts": counts,
        "allCounts": all_counts,
        "layerFilter": sorted(ai_layers),
    }


def run_modular_generate(args, module_catalog: dict) -> int:
    bridge = BridgeClient(host=args.host, port=args.port)
    agent = ModularArchitectAgent(bridge=bridge, log_dir=LOG_DIR, module_catalog=module_catalog)
    previous_autosave = None if args.no_wait_autosave else latest_autosave()
    started = time.monotonic()
    try:
        result = agent.run(prompt=args.prompt, preset=args.preset)
    except (AgentError, LLMError, OSError) as exc:
        logging.exception("modular agent failed to start")
        print(f"[generate_sub] MODULAR AGENT ERROR: {exc}")
        return 1

    base_result = {
        "ok": result.ok,
        "mode": "modular",
        "pipeline": "modular",
        "preset": args.preset,
        "prompt": args.prompt,
        "elapsedSeconds": round(time.monotonic() - started, 2),
        "attempts": result.attempts,
        "error": result.error,
        "plan": result.plan,
        "summary": (
            ModularArchitectAgent.summary(result.plan, result.payload, result.report)
            if result.payload is not None and result.report is not None else None
        ),
        "assemblyReport": result.report.to_dict() if result.report else None,
        "buildResult": result.build_result,
        "snapshot": result.snapshot,
        "autosave": None,
    }
    (LOG_DIR / f"{result.slug}_final_plan.json").write_text(
        json.dumps(result.plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    if result.payload is not None:
        (LOG_DIR / f"{result.slug}_final_payload.json").write_text(
            json.dumps(result.payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if result.report is not None:
        (LOG_DIR / f"{result.slug}_final_assembly_report.json").write_text(
            json.dumps(result.report.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if result.snapshot is not None:
        (LOG_DIR / f"{result.slug}_final_snapshot.json").write_text(
            json.dumps(result.snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if not result.ok:
        (LOG_DIR / f"{result.slug}_result.json").write_text(
            json.dumps(base_result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"[generate_sub] MODULAR FAILED after {len(result.attempts)} attempt(s): {result.error}")
        return 1

    summary = base_result["summary"]
    print("[generate_sub] MODULAR BUILD + SNAPSHOT VALIDATION PASSED")
    print(json.dumps(summary, indent=2, ensure_ascii=False))

    if not args.no_wait_autosave and args.wait_autosave > 0:
        print(f"[generate_sub] waiting up to {args.wait_autosave:.0f}s for the editor autosave...")
        new_autosave = wait_for_new_autosave(previous_autosave, timeout=args.wait_autosave)
        if new_autosave is None:
            print("[generate_sub] WARNING: no new autosave appeared")
            base_result["autosave"] = {"ok": False, "error": "autosave timeout"}
        else:
            raw_copy, xml_copy = save_evidence(new_autosave, LOG_DIR, stem=result.slug)
            verification = _modular_autosave_summary(xml_copy, result.payload)
            (LOG_DIR / f"{result.slug}_autosave_verification.json").write_text(
                json.dumps(verification, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            base_result["autosave"] = {
                "source": str(new_autosave),
                "raw": str(raw_copy),
                "extracted": str(xml_copy),
                "verification": verification,
            }
            if verification["ok"]:
                print(f"[generate_sub] modular autosave verified: {new_autosave.name}")
            else:
                print("[generate_sub] modular autosave verification FAILED")
                (LOG_DIR / f"{result.slug}_result.json").write_text(
                    json.dumps(base_result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                return 2

    (LOG_DIR / f"{result.slug}_result.json").write_text(
        json.dumps(base_result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"[generate_sub] evidence saved to {LOG_DIR}")
    return 0


def write_final_artifacts(result, log_dir: Path) -> None:
    slug = result.slug
    (log_dir / f"{slug}_final_blueprint.json").write_text(
        json.dumps(result.blueprint, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    if result.compiled is not None:
        (log_dir / f"{slug}_final_compiled.json").write_text(
            json.dumps(result.compiled.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (log_dir / f"{slug}_final_payload.json").write_text(
            json.dumps(result.compiled.payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if result.snapshot is not None:
        (log_dir / f"{slug}_final_snapshot.json").write_text(
            json.dumps(result.snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def main(argv: list[str] | None = None) -> int:
    global LOG_DIR
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.list_presets:
        print("\n".join(list_presets()))
        return 0
    if not args.prompt and not args.preset:
        if not sys.stdin.isatty():
            parser.error("provide --prompt or --preset")
        print("Available presets: " + ", ".join(list_presets()))
        args.prompt = input("Describe the submarine you want: ").strip()
        if not args.prompt:
            parser.error("empty prompt")

    LOG_DIR = Path(args.log_dir)
    log_path = setup_logging()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.info("generate_sub start: preset=%s prompt=%s", args.preset, args.prompt)
    print(f"[generate_sub] log: {log_path}")

    if modular_mode(args):
        module_catalog = load_module_catalog()
        if args.compile_only:
            try:
                return compile_only_modular(args, module_catalog)
            except Exception as exc:  # noqa: BLE001
                logging.exception("modular compile-only failed")
                print(f"[generate_sub] MODULAR COMPILE FAILED: {exc}")
                return 1
        return run_modular_generate(args, module_catalog)

    catalog = load_catalog(Path(args.catalog))

    if args.compile_only:
        try:
            return compile_only(args, catalog)
        except Exception as exc:  # noqa: BLE001
            logging.exception("compile-only failed")
            print(f"[generate_sub] COMPILE FAILED: {exc}")
            return 1

    bridge = BridgeClient(host=args.host, port=args.port)
    agent = default_blueprint_agent(catalog=catalog, bridge=bridge, log_dir=LOG_DIR)
    previous_autosave = None if args.no_wait_autosave else latest_autosave()
    started = time.monotonic()
    try:
        result = agent.run(prompt=args.prompt, preset=args.preset)
    except (AgentError, LLMError, OSError) as exc:
        logging.exception("agent failed to start")
        print(f"[generate_sub] AGENT ERROR: {exc}")
        return 1

    write_final_artifacts(result, LOG_DIR)
    elapsed = round(time.monotonic() - started, 2)
    base_result = {
        "ok": result.ok,
        "mode": "preset" if args.preset else "llm",
        "pipeline": "legacy",
        "preset": args.preset,
        "prompt": args.prompt,
        "elapsedSeconds": elapsed,
        "attempts": result.attempts,
        "error": result.error,
        "summary": result.compiled.summary() if result.compiled else None,
        "buildResult": result.build_result,
        "snapshot": result.snapshot,
        "autosave": None,
    }
    if not result.ok:
        (LOG_DIR / f"{result.slug}_result.json").write_text(
            json.dumps(base_result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"[generate_sub] FAILED after {len(result.attempts)} attempt(s): {result.error}")
        return 1

    summary = result.compiled.summary()
    print("[generate_sub] BUILD + SNAPSHOT VALIDATION PASSED")
    print(json.dumps(
        {
            key: summary[key]
            for key in (
                "name", "crew", "hullCount", "structureCount", "gapCount", "itemCount",
                "wireCount", "waypointCount", "ballastAreaRatio", "waypointComponents",
                "spawnCounts", "junctionBoxCount", "requestBytes",
            )
        },
        indent=2,
        ensure_ascii=False,
    ))
    print(f"[generate_sub] turrets={summary['turrets']}")
    print(f"[generate_sub] facilities={ {k: v for k, v in summary['facilities'].items() if v} }")
    print(f"[generate_sub] autoReactor={summary['autoReactor']}")

    # Optional autosave wait + saved-state verification.
    if not args.no_wait_autosave and args.wait_autosave > 0:
        print(f"[generate_sub] waiting up to {args.wait_autosave:.0f}s for the editor autosave...")
        new_autosave = wait_for_new_autosave(previous_autosave, timeout=args.wait_autosave)
        if new_autosave is None:
            print("[generate_sub] WARNING: no new autosave appeared; snapshot evidence was still saved")
            base_result["autosave"] = {"ok": False, "error": "autosave timeout"}
            (LOG_DIR / f"{result.slug}_result.json").write_text(
                json.dumps(base_result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            return 2
        raw_copy, xml_copy = save_evidence(new_autosave, LOG_DIR, stem=result.slug)
        verification = verify_autosave(raw_copy, result.compiled.payload, summary)
        (LOG_DIR / f"{result.slug}_autosave_verification.json").write_text(
            json.dumps(verification, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        base_result["autosave"] = {
            "source": str(new_autosave),
            "raw": str(raw_copy),
            "extracted": str(xml_copy),
            "verification": verification,
        }
        if not verification["ok"]:
            failed = [check for check in verification["checks"] if not check["ok"]]
            print(f"[generate_sub] AUTOSAVE VERIFICATION FAILED: {failed}")
            (LOG_DIR / f"{result.slug}_result.json").write_text(
                json.dumps(base_result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            return 2
        print(f"[generate_sub] autosave verified: {new_autosave.name} -> {raw_copy}")
        for check in verification["checks"]:
            print(f"  {check['name']}: {'OK' if check['ok'] else 'FAIL'} {check.get('detail') or ''}")

    (LOG_DIR / f"{result.slug}_result.json").write_text(
        json.dumps(base_result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"[generate_sub] evidence saved to {LOG_DIR}")
    rules_source = PROJECT_ROOT / "compiler" / "vanilla_design_rules.json"
    if rules_source.is_file():
        shutil.copy2(rules_source, LOG_DIR / "vanilla_design_rules.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
