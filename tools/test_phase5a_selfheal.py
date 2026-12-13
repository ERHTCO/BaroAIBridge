"""Phase 5A offline self-heal demonstration for the modular AssemblyPlan loop.

Uses a scripted planner: attempt 1 intentionally changes a passage connection to
an incompatible port kind, the assembler must reject it with an exact error, and
attempt 2 returns the valid modular_mk1 plan. No API key or LLM is used.
"""

from __future__ import annotations

import copy
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.architect_agent import ModularArchitectAgent  # noqa: E402
from agent.bridge_client import BridgeClient  # noqa: E402
from agent.presets import get_modular_preset  # noqa: E402


class ScriptedHealPlanner:
    label = "phase5a_selfheal"

    def __init__(self, valid_plan: dict):
        self.valid_plan = valid_plan
        self.initial_called = False

    def initial(self, prompt: str) -> dict:
        self.initial_called = True
        broken = copy.deepcopy(self.valid_plan)
        # Change the ballast->airlock hatch target to a door port: exact kind
        # mismatch must be reported by module_assembler.
        for connection in broken["connections"]:
            if connection["fromModule"] == "ballast":
                connection["toPort"] = "p_airlock_left"
                break
        return broken

    def repair(self, error_feedback: str) -> dict:
        if "port type mismatch" not in error_feedback and "port size mismatch" not in error_feedback:
            raise RuntimeError(f"expected a port compatibility error, got: {error_feedback}")
        return copy.deepcopy(self.valid_plan)


def main() -> int:
    log_dir = ROOT / "logs" / "phase5a" / "selfheal"
    log_dir.mkdir(parents=True, exist_ok=True)
    catalog = json.loads((ROOT / "modules" / "catalog.json").read_text(encoding="utf-8"))
    valid_plan = get_modular_preset("modular_mk1")
    planner = ScriptedHealPlanner(valid_plan)
    bridge = BridgeClient(timeout=180.0)
    agent = ModularArchitectAgent(bridge=bridge, log_dir=log_dir, module_catalog=catalog)
    started = time.monotonic()
    result = agent.run(planner_override=planner)
    payload = {
        "ok": result.ok,
        "attempts": result.attempts,
        "error": result.error,
        "elapsedSeconds": round(time.monotonic() - started, 2),
        "assembled": result.report.to_dict() if result.report else None,
        "snapshot": result.snapshot,
        "buildResult": result.build_result,
    }
    (log_dir / "selfheal_result.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps({
        "ok": result.ok,
        "attemptCount": len(result.attempts),
        "firstError": result.attempts[0].get("error") if result.attempts else None,
        "finalSummary": result.attempts[-1].get("summary") if result.attempts else None,
    }, ensure_ascii=False, indent=2))
    return 0 if result.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
