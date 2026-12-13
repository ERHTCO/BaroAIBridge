"""LLM submarine architect: natural language -> blueprint -> build -> snapshot -> repair.

Two planners are supported:
  * PresetPlanner - deterministic offline blueprints (scout_mk1 / attack_mk2)
  * OpenAICompatiblePlanner - any OpenAI-compatible chat completions endpoint
    configured with BARO_LLM_BASE_URL / BARO_LLM_API_KEY / BARO_LLM_MODEL

The agent compiles the blueprint with the deterministic compiler, builds it in
the live Submarine Editor through the Phase 2 TCP bridge, reads back a snapshot,
and feeds any validation error to the planner for up to 3 total attempts.
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from compiler import BlueprintError, CompileError, CompiledSub, SubBlueprint, compile_blueprint
from compiler.module_assembler import AssemblyError, AssemblyReport, assemble

from .bridge_client import BridgeClient, BridgeError
from .presets import PresetError, get_modular_preset, get_preset, list_presets

MAX_ATTEMPTS = 3
BALLAST_MIN = 0.08
BALLAST_MAX = 0.13
PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODULE_CATALOG_PATH = PROJECT_ROOT / "modules" / "catalog.json"
ASSEMBLY_SCHEMA_PATH = PROJECT_ROOT / "schemas" / "assembly_plan.schema.json"


class AgentError(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


def _sanitize_slug(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", text.strip()).strip("_").lower()
    return slug[:48] or "sub"


def _detect_provider(catalog: dict) -> dict[str, Any]:
    items = catalog.get("items", {})
    required = [
        "reactor1",
        "engine",
        "pump",
        "oxygenerator",
        "navterminal",
        "supercapacitor",
        "coilgun",
        "coilgunloader",
        "periscope",
        "junctionbox",
        "divingsuitlocker",
        "fabricator",
        "deconstructor",
        "medcabinet",
        "memorycomponent",
        "dividecomponent",
        "multiplycomponent",
    ]
    missing = [item for item in required if item not in items]
    if missing:
        raise AgentError(f"vanilla catalog is missing Phase 3 prefabs: {missing}")
    return {
        "turrets": sorted(
            identifier
            for identifier, record in items.items()
            if "turret" in record.get("tags", []) and record.get("render_width", 0) <= 300
        )[:12]
    }


def _system_prompt(catalog: dict) -> str:
    detected = _detect_provider(catalog)
    turret_list = ", ".join(detected["turrets"]) or "coilgun"
    return f"""You are a deterministic Barotrauma submarine architect.
Return ONLY a single JSON object (no markdown, no comments, no pixel coordinates).
The game is Barotrauma 1.15.38.1 and a deterministic compiler will turn your logical
blueprint into hulls, walls, doors, items and wires.

SubBlueprint JSON schema:
{{
  "meta": {{"name": string, "crew": integer 1-8, "role": string, "version": "3"}},
  "rooms": [
    {{"id": string, "deck": "upper"|"lower", "col_start": integer,
      "col_span": integer, "role": string,
      "roomName": optional string}}
  ],
  "connections": [
    {{"id": string, "type": "door"|"hatch", "between": [roomIdA, roomIdB]}}
  ],
  "turrets": [
    {{"id": string, "prefab": "coilgun", "room": roomId, "mount": "top"}}
  ],
  "automation": [
    {{"id": string, "kind": "steer"|"ballast"|"turret"|"auto_reactor_controller"}}
  ]
}}

Hard rules:
- Use exactly two decks named "upper" and "lower".
- Per deck, rooms must start at col_start=0 and be contiguous: next.col_start = previous.col_start + previous.col_span.
- Room ids unique; connection ids unique; turret ids unique.
- Doors connect adjacent rooms on the SAME deck. Hatches connect different decks; the two
  rooms must overlap horizontally (choose room orders so they do).
- Allowed roles: command, engineering, engine, corridor, airlock, ballast, production, medical, weapon, storage.
  Roles automatically install equipment and power wiring (do not list devices):
    command: navterminal + lamp
    engineering: reactor1 + oxygenerator + supercapacitor + lamp
    engine: engine
    corridor: lamp
    airlock: divingsuitlocker
    ballast: pump (use roomName "RoomName.Ballast")
    production: fabricator + deconstructor + medcabinet + lamp
    medical: medcabinet + lamp
- Exactly one each of command / engineering / engine / ballast is required.
- Every turret automatically gets a periscope and a coilgunloader in its room, and is
  wired to a supercapacitor. Turrets must be in a room on the "upper" deck.
- "{",".join(["coilgun"])}" is the only supported turret prefab; 1-2 turrets are sensible.
- Include an automation entry with kind "auto_reactor_controller" when the user asks for
  automatic reactor control.
- The ballast room must be role "ballast" with roomName "RoomName.Ballast".
- Keep the total deck width around 12-20 columns per deck for a sensible ship.
- No items, wires, pixels, or coordinates other than deck+column logic.

Valid example skeleton:
{{"meta":{{"name":"Scout_Mk1","crew":3,"role":"scout","version":"3"}},"rooms":[{{"id":"command","deck":"upper","col_start":0,"col_span":5,"role":"command"}},{{"id":"engineering","deck":"upper","col_start":5,"col_span":8,"role":"engineering"}},{{"id":"engine_room","deck":"lower","col_start":0,"col_span":7,"role":"engine"}},{{"id":"corridor","deck":"lower","col_start":7,"col_span":2,"role":"corridor"}},{{"id":"ballast","deck":"lower","col_start":9,"col_span":2,"role":"ballast","roomName":"RoomName.Ballast"}}],"connections":[{{"id":"door_cmd_eng","type":"door","between":["command","engineering"]}},{{"id":"door_engine_corridor","type":"door","between":["engine_room","corridor"]}},{{"id":"door_corridor_ballast","type":"door","between":["corridor","ballast"]}},{{"id":"hatch_eng_engine","type":"hatch","between":["engineering","engine_room"]}}],"turrets":[{{"id":"coilgun_top","prefab":"coilgun","room":"command","mount":"top"}}],"automation":[{{"id":"steer","kind":"steer"}},{{"id":"ballast","kind":"ballast"}}]}}
"""


def _modular_system_prompt(module_catalog: dict) -> str:
    schema = ASSEMBLY_SCHEMA_PATH.read_text(encoding="utf-8") if ASSEMBLY_SCHEMA_PATH.is_file() else "{}"
    catalog_json = json.dumps(module_catalog, ensure_ascii=False, separators=(",", ":"))
    return f"""You are a deterministic Barotrauma 1.15.38.1 modular submarine architect.
Return ONLY one AssemblyPlan JSON object (no markdown, no comments, no pixel coordinates).
The deterministic module assembler will instantiate the selected official modules,
remap all IDs, solve module positions from passage anchors, remove duplicate walls,
seal unused ports and merge netPort wires.

AssemblyPlan schema:
{schema}

Official module catalog (choose module IDs and passage/net port IDs from here):
{catalog_json}

Hard rules:
- Do NOT invent module IDs, port IDs, prefabs or coordinates.
- `modules[].module` must be a catalog module ID (for example "dugong_engine" or "barsuk_reactor").
- The first module entry must have an explicit "origin": {{"x":0,"y":0}}. Other origins are
  optional; the assembler derives them from connections.
- Use `"mirrorX": true` on a module instance when mirroring improves the layout.
- Connect modules only through ports whose `kind` and `width` tags are compatible.
- NEVER connect a passagePort with `externalDockOnly: true`. Airlock/outboard
  docking ports must remain unconnected (the assembler seals/segregates them).
- Respect module `placementZone`:
  * "stern" modules (stern cap and independent engine) must stay in the leftmost
    40% of the vessel; never put an engine in the midship or below the hull.
  * "bow" must be the rightmost module and must not have a connected right port.
  * "keel" modules must be below the main hull; no midship module may extend
    below the keel baseline.
  * "midship" covers command, reactor, weapons, airlock, production/medical.
- All modules must use the same `hullStyle` unless the plan explicitly sets
  `allowMixedHullStyle: true`. The P0/offline choice is "remora".
- The vessel must be closed at both ends: leftmost module zone "stern", rightmost
  zone "bow". Do not leave a functional room exposed at either end.
- Every module instance should be connected into one vessel (or be an intentional cap).
- Do not specify item/device coordinates. The official modules carry their own contents.
- Use the user's requested roles: command, reactor/power, weapon, engine, airlock,
  production/medical, ballast, bow/stern.

Example skeleton:
{{"schemaVersion":1,"name":"Example","modules":[{{"instanceId":"reactor","module":"barsuk_reactor","origin":{{"x":0,"y":0}}}},{{"instanceId":"engine","module":"dugong_engine"}}],"connections":[{{"fromModule":"reactor","fromPort":"p_reactor_left_sealed","toModule":"engine","toPort":"p_engine_right"}}],"netConnections":[]}}
"""


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise LLMError("LLM response did not contain a JSON object")
    candidate = text[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise LLMError(f"LLM response is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("LLM response JSON root is not an object")
    return parsed


@dataclass
class LLMConfig:
    base_url: str
    api_key: str | None
    model: str
    timeout: float = 90.0

    @classmethod
    def from_env(cls) -> "LLMConfig":
        base_url = os.environ.get("BARO_LLM_BASE_URL", "").strip()
        api_key = os.environ.get("BARO_LLM_API_KEY") or None
        model = os.environ.get("BARO_LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat"
        if not base_url:
            raise LLMError(
                "BARO_LLM_BASE_URL is not set. Configure BARO_LLM_BASE_URL / BARO_LLM_API_KEY / "
                "BARO_LLM_MODEL, or use --preset attack_mk2 for the offline mode."
            )
        return cls(base_url=base_url, api_key=api_key, model=model)


class OpenAICompatiblePlanner:
    """Chat-completions planner with JSON-only responses and retry feedback."""

    def __init__(self, config: LLMConfig, catalog: dict):
        self.config = config
        self.system_prompt = _system_prompt(catalog)
        self.messages: list[dict] = [{"role": "system", "content": self.system_prompt}]

    def _endpoint_candidates(self) -> list[str]:
        base = self.config.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return [base]
        if base.endswith("/v1"):
            return [f"{base}/chat/completions"]
        return [f"{base}/v1/chat/completions", f"{base}/chat/completions"]

    def _chat(self) -> str:
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        body = {
            "model": self.config.model,
            "messages": self.messages,
            "temperature": 0.2,
            "max_tokens": 4096,
        }
        last_error: Exception | None = None
        for url in self._endpoint_candidates():
            request = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.config.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                content = payload["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise LLMError("LLM response content is not text")
                return content
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:1000]
                last_error = LLMError(f"LLM HTTP {exc.code} at {url}: {detail}")
                if exc.code != 404:
                    break
            except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
                last_error = LLMError(f"LLM request failed at {url}: {exc}")
        raise last_error or LLMError("LLM request failed")

    def initial(self, prompt: str) -> dict:
        self.messages.append({"role": "user", "content": prompt})
        content = self._chat()
        self.messages.append({"role": "assistant", "content": content})
        return _extract_json(content)

    def repair(self, error_feedback: str) -> dict:
        feedback = (
            "Your previous blueprint failed validation/build. Fix only what is needed and "
            "return the complete corrected SubBlueprint JSON (no markdown, no explanations).\n"
            f"Exact error:\n{error_feedback}"
        )
        self.messages.append({"role": "user", "content": feedback})
        content = self._chat()
        self.messages.append({"role": "assistant", "content": content})
        return _extract_json(content)


class PresetPlanner:
    def __init__(self, preset_name: str):
        self.preset_name = preset_name
        self.blueprint = get_preset(preset_name)

    def initial(self, prompt: str) -> dict:
        return copy.deepcopy(self.blueprint)

    def repair(self, error_feedback: str) -> dict:
        # Presets are hand-tuned and expected to pass. Apply the one safe deterministic
        # repair (ballast span) if the validator complains about ballast, otherwise retry
        # the same preset so the error report remains reproducible.
        blueprint = copy.deepcopy(self.blueprint)
        if "ballast" in error_feedback.lower() or "0.08" in error_feedback:
            ballast = next((room for room in blueprint["rooms"] if room.get("role") == "ballast"), None)
            if ballast is not None:
                delta = 1 if ("low" in error_feedback.lower() or "outside" in error_feedback.lower()) else -1
                ballast["col_span"] = max(2, min(5, int(ballast["col_span"]) + delta))
                # Keep the deck contiguous after the resize.
                deck = ballast["deck"]
                order = sorted(
                    (room for room in blueprint["rooms"] if room["deck"] == deck),
                    key=lambda room: int(room["col_start"]),
                )
                cursor = 0
                for room in order:
                    room["col_start"] = cursor
                    cursor += int(room["col_span"])
        return blueprint


@dataclass
class AgentResult:
    ok: bool
    blueprint: dict
    compiled: CompiledSub | None = None
    snapshot: dict | None = None
    build_result: dict | None = None
    attempts: list[dict] = field(default_factory=list)
    error: str | None = None
    slug: str = "sub"


class ValidationError(RuntimeError):
    pass


class ArchitectAgent:
    def __init__(
        self,
        catalog: dict,
        bridge: BridgeClient,
        log_dir: Path,
        verbose: bool = True,
    ):
        self.catalog = catalog
        self.bridge = bridge
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.verbose = verbose

    def _log(self, message: str) -> None:
        if self.verbose:
            print(f"[architect] {message}", flush=True)

    def _validate_snapshot(self, compiled: CompiledSub, build_result: dict, snapshot: dict) -> None:
        expected = {
            "hulls": len(compiled.payload["hulls"]),
            "structures": len(compiled.payload["structures"]),
            "gaps": len(compiled.payload["gaps"]),
            "items": len(compiled.payload["items"]),
            "wires": len(compiled.payload["wires"]),
            "waypoints": len(compiled.payload["waypoints"]),
        }
        errors: list[str] = []
        created = build_result.get("created") or {}
        for key, count in expected.items():
            if created.get(key) != count:
                errors.append(f"build created.{key}={created.get(key)}, expected {count}")
        counts = snapshot.get("counts") or {}
        for key, count in expected.items():
            if counts.get(key) != count:
                errors.append(f"snapshot counts.{key}={counts.get(key)}, expected {count}")
        wire_checks = build_result.get("wires") or []
        if len(wire_checks) != expected["wires"]:
            errors.append(f"wire check count {len(wire_checks)} != {expected['wires']}")
        for wire in wire_checks:
            if not wire.get("connected") or wire.get("connectedEndCount") != 2:
                errors.append(f"wire {wire.get('id')} is not dual-ended: {wire}")
        wires = snapshot.get("wires") or {}
        if wires.get("dualEnded") != wires.get("total"):
            errors.append(f"snapshot wires dualEnded={wires.get('dualEnded')} total={wires.get('total')}")
        panels = snapshot.get("connectionPanels") or []
        over = [panel for panel in panels if panel.get("overLimit")]
        if over:
            errors.append(f"connection panels over limit: {json.dumps(over, ensure_ascii=False)}")
        graph = snapshot.get("waypointGraph") or {}
        if graph.get("componentCount") != 1:
            errors.append(f"waypoint componentCount={graph.get('componentCount')}")
        if graph.get("isolatedWaypoints"):
            errors.append(f"isolated waypoints: {graph.get('isolatedWaypoints')}")
        hulls = snapshot.get("hulls") or {}
        ratio = float(hulls.get("ballastAreaRatio") or 0.0)
        if not (BALLAST_MIN <= ratio <= BALLAST_MAX):
            errors.append(
                f"ballastAreaRatio={ratio} outside [{BALLAST_MIN}, {BALLAST_MAX}] "
                f"(too low/outside)" if ratio < BALLAST_MIN else
                f"ballastAreaRatio={ratio} outside [{BALLAST_MIN}, {BALLAST_MAX}] (too high)"
            )
        if errors:
            raise ValidationError("\n".join(errors))

    @staticmethod
    def _error_text(exc: Exception) -> str:
        if isinstance(exc, BridgeError):
            return exc.summary()
        if isinstance(exc, ValidationError):
            return f"SNAPSHOT_VALIDATION_FAILED: {exc}"
        if isinstance(exc, (BlueprintError, CompileError, PresetError, LLMError)):
            return f"{type(exc).__name__}: {exc}"
        return f"{type(exc).__name__}: {exc}"

    def run(
        self,
        prompt: str | None = None,
        preset: str | None = None,
        planner_override: Any | None = None,
    ) -> AgentResult:
        """Run the plan -> compile -> build -> snapshot -> repair loop.

        planner_override is used by the offline self-heal test to inject a
        scripted failing/succeeding planner without a live LLM.
        """
        if preset:
            planner: Any = PresetPlanner(preset)
            label = preset
        elif planner_override is not None:
            planner = planner_override
            label = getattr(planner, "label", prompt or "self_test")
        else:
            if not prompt:
                raise AgentError("either --preset or --prompt is required")
            planner = OpenAICompatiblePlanner(LLMConfig.from_env(), self.catalog)
            label = _sanitize_slug(prompt)
        slug = _sanitize_slug(label)
        attempts: list[dict] = []
        last_error = "unknown error"
        blueprint_data: dict | None = None

        for attempt in range(1, MAX_ATTEMPTS + 1):
            started = time.monotonic()
            attempt_info: dict[str, Any] = {"attempt": attempt, "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
            try:
                blueprint_data = planner.initial(prompt or "") if attempt == 1 else planner.repair(last_error)
                attempt_info["planner"] = "preset" if preset else "llm"
                (self.log_dir / f"{slug}_attempt{attempt}_blueprint.json").write_text(
                    json.dumps(blueprint_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                blueprint = SubBlueprint.from_dict(blueprint_data)
                self._log(f"attempt {attempt}: blueprint validated; compiling...")
                compiled = compile_blueprint(blueprint, self.catalog)
                summary = compiled.summary()
                self._log(
                    f"attempt {attempt}: compiled hulls={summary['hullCount']} items={summary['itemCount']} "
                    f"wires={summary['wireCount']} waypoints={summary['waypointCount']} "
                    f"ballast={summary['ballastAreaRatio']:.4f}"
                )
                (self.log_dir / f"{slug}_attempt{attempt}_compiled.json").write_text(
                    json.dumps(compiled.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                (self.log_dir / f"{slug}_attempt{attempt}_payload.json").write_text(
                    json.dumps(compiled.payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                self._log(f"attempt {attempt}: clearing editor and building...")
                self.bridge.clear_all(layers=["AI_Core", "AI_BasicShell"])
                build_result = self.bridge.build_batch(compiled.payload)
                snapshot = self.bridge.get_snapshot()
                (self.log_dir / f"{slug}_attempt{attempt}_snapshot.json").write_text(
                    json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                self._validate_snapshot(compiled, build_result, snapshot)
                attempt_info["durationSeconds"] = round(time.monotonic() - started, 2)
                attempt_info["summary"] = summary
                attempt_info["ok"] = True
                attempts.append(attempt_info)
                self._log(f"attempt {attempt}: ALL VALIDATIONS PASSED")
                return AgentResult(
                    ok=True,
                    blueprint=blueprint_data,
                    compiled=compiled,
                    snapshot=snapshot,
                    build_result=build_result,
                    attempts=attempts,
                    slug=slug,
                )
            except Exception as exc:  # noqa: BLE001 - all failures become planner feedback
                last_error = self._error_text(exc)
                attempt_info["ok"] = False
                attempt_info["error"] = last_error
                attempt_info["durationSeconds"] = round(time.monotonic() - started, 2)
                attempts.append(attempt_info)
                self._log(f"attempt {attempt} failed: {last_error}")
                (self.log_dir / f"{slug}_attempt{attempt}_error.txt").write_text(
                    last_error + "\n", encoding="utf-8"
                )

        return AgentResult(ok=False, blueprint=blueprint_data or {}, attempts=attempts,
                           error=last_error, slug=slug)


def default_blueprint_agent(
    catalog: dict,
    bridge: BridgeClient,
    log_dir: Path,
    verbose: bool = True,
) -> ArchitectAgent:
    """Phase 3.2 default entry for natural-language and preset planning.

    This returns the SubBlueprint -> compiler/compiler.py agent. Callers that
    explicitly want the Phase 5A module pipeline must construct
    ModularArchitectAgent themselves.
    """
    return ArchitectAgent(
        catalog=catalog,
        bridge=bridge,
        log_dir=log_dir,
        verbose=verbose,
    )


# ---------------------------------------------------------------------------
# Phase 5A: modular AssemblyPlan planner / agent
# ---------------------------------------------------------------------------

class ModularValidationError(RuntimeError):
    pass


class OpenAICompatibleModularPlanner(OpenAICompatiblePlanner):
    """Chat planner whose output contract is an AssemblyPlan, not a SubBlueprint."""

    def __init__(self, config: LLMConfig, module_catalog: dict):
        self.config = config
        self.system_prompt = _modular_system_prompt(module_catalog)
        self.messages: list[dict] = [{"role": "system", "content": self.system_prompt}]
        self.label = "modular_llm"

    def repair(self, error_feedback: str) -> dict:
        feedback = (
            "Your previous AssemblyPlan failed validation/build. Fix only what is needed and "
            "return the complete corrected AssemblyPlan JSON (no markdown, no explanations).\n"
            f"Exact error:\n{error_feedback}"
        )
        self.messages.append({"role": "user", "content": feedback})
        content = self._chat()
        self.messages.append({"role": "assistant", "content": content})
        return _extract_json(content)


class ModularPresetPlanner:
    def __init__(self, preset_name: str = "modular_mk1"):
        self.preset_name = preset_name
        self.plan = get_modular_preset(preset_name)
        self.label = preset_name

    def initial(self, prompt: str) -> dict:
        return copy.deepcopy(self.plan)

    def repair(self, error_feedback: str) -> dict:
        # Offline preset is deterministic; retrying gives the exact reproducible
        # error trail for the self-heal test.
        return copy.deepcopy(self.plan)


@dataclass
class ModularAgentResult:
    ok: bool
    plan: dict
    payload: dict | None = None
    report: AssemblyReport | None = None
    snapshot: dict | None = None
    build_result: dict | None = None
    attempts: list[dict] = field(default_factory=list)
    error: str | None = None
    slug: str = "modular"


class ModularArchitectAgent:
    """AssemblyPlan -> deterministic module assembler -> editor build -> snapshot repair."""

    def __init__(
        self,
        bridge: BridgeClient,
        log_dir: Path,
        module_catalog: dict | None = None,
        verbose: bool = True,
    ):
        self.bridge = bridge
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.module_catalog = module_catalog or json.loads(MODULE_CATALOG_PATH.read_text(encoding="utf-8"))
        self.verbose = verbose

    def _log(self, message: str) -> None:
        if self.verbose:
            print(f"[modular-architect] {message}", flush=True)

    @staticmethod
    def _error_text(exc: Exception) -> str:
        if isinstance(exc, BridgeError):
            return exc.summary()
        if isinstance(exc, ModularValidationError):
            return f"SNAPSHOT_VALIDATION_FAILED: {exc}"
        if isinstance(exc, AssemblyError):
            return f"ASSEMBLY_FAILED: {exc}"
        if isinstance(exc, (PresetError, LLMError)):
            return f"{type(exc).__name__}: {exc}"
        return f"{type(exc).__name__}: {exc}"

    @staticmethod
    def summary(plan: dict, payload: dict, report: AssemblyReport) -> dict:
        return {
            "name": plan.get("name", "Modular_Sub"),
            "moduleCount": len(plan.get("modules", [])),
            "hullCount": len(payload["hulls"]),
            "structureCount": len(payload["structures"]),
            "gapCount": len(payload["gaps"]),
            "itemCount": len(payload["items"]),
            "wireCount": len(payload["wires"]),
            "waypointCount": len(payload["waypoints"]),
            "requestBytes": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
            "origins": report.origins,
            "netWires": report.netWires,
            "sealedPorts": report.sealedPorts,
        }

    def _validate_snapshot(self, payload: dict, build_result: dict, snapshot: dict) -> None:
        errors: list[str] = []
        expected = {
            "hulls": len(payload["hulls"]),
            "structures": len(payload["structures"]),
            "gaps": len(payload["gaps"]),
            "items": len(payload["items"]),
            "wires": len(payload["wires"]),
            "waypoints": len(payload["waypoints"]),
        }
        created = build_result.get("created") or {}
        for key, count in expected.items():
            if created.get(key) != count:
                errors.append(f"build created.{key}={created.get(key)}, expected {count}")

        # A layered rebuild preserves User_Decor/Default entities. Compare only
        # the AI-owned layers against the newly compiled payload.
        counts = snapshot.get("counts") or {}
        layer_counts = snapshot.get("layers") or {}
        if layer_counts:
            ai_counts = {
                key: sum(
                    int((layer_counts.get(layer) or {}).get(key, 0) or 0)
                    for layer in ("AI_Core", "AI_BasicShell")
                )
                for key in ("hulls", "structures", "gaps", "items", "wires", "waypoints")
            }
            counts = ai_counts
        for key in ("hulls", "structures", "gaps", "waypoints"):
            if counts.get(key) != expected[key]:
                errors.append(f"snapshot counts.{key}={counts.get(key)}, expected {expected[key]}")
        snapshot_total = (counts.get("items") or 0) + (counts.get("wires") or 0)
        expected_total = expected["items"] + expected["wires"]
        if snapshot_total != expected_total:
            errors.append(
                f"snapshot saved item total={snapshot_total}, expected {expected_total} "
                f"(items {counts.get('items')}+wires {counts.get('wires')})"
            )

        wire_checks = build_result.get("wires") or []
        if len(wire_checks) != expected["wires"]:
            errors.append(f"wire check count {len(wire_checks)} != {expected['wires']}")
        for wire in wire_checks:
            if not wire.get("connected") or wire.get("connectedEndCount") != 2:
                errors.append(f"wire {wire.get('id')} is not dual-ended: {wire}")

        panels = snapshot.get("connectionPanels") or []
        over = [panel for panel in panels if panel.get("overLimit")]
        if over:
            errors.append(f"connection panels over limit: {json.dumps(over, ensure_ascii=False)}")
        wires = snapshot.get("wires") or {}
        if wires.get("total", 0) and wires.get("dualEnded", 0) != wires.get("total"):
            errors.append(f"snapshot wires dualEnded={wires.get('dualEnded')} total={wires.get('total')}")
        if errors:
            raise ModularValidationError("\n".join(errors))

    def run(
        self,
        prompt: str | None = None,
        preset: str | None = None,
        planner_override: Any | None = None,
    ) -> ModularAgentResult:
        if preset:
            planner: Any = ModularPresetPlanner(preset)
            label = preset
        elif planner_override is not None:
            planner = planner_override
            label = getattr(planner, "label", prompt or "modular_self_test")
        else:
            if not prompt:
                raise AgentError("either --preset modular_mk1 or --prompt is required")
            planner = OpenAICompatibleModularPlanner(LLMConfig.from_env(), self.module_catalog)
            label = _sanitize_slug(prompt)

        slug = _sanitize_slug(label)
        attempts: list[dict] = []
        last_error = "unknown error"
        plan_data: dict | None = None

        for attempt in range(1, MAX_ATTEMPTS + 1):
            started = time.monotonic()
            attempt_info: dict[str, Any] = {
                "attempt": attempt,
                "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "planner": "preset" if preset else "llm",
            }
            try:
                plan_data = planner.initial(prompt or "") if attempt == 1 else planner.repair(last_error)
                attempt_info["planner"] = "preset" if preset else "llm"
                plan_path = self.log_dir / f"{slug}_attempt{attempt}_plan.json"
                plan_path.write_text(json.dumps(plan_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                self._log(f"attempt {attempt}: AssemblyPlan received; compiling modules...")
                payload, report = assemble(str(plan_path), root=PROJECT_ROOT)
                summary = self.summary(plan_data, payload, report)
                (self.log_dir / f"{slug}_attempt{attempt}_payload.json").write_text(
                    json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                (self.log_dir / f"{slug}_attempt{attempt}_assembly_report.json").write_text(
                    json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                self._log(
                    f"attempt {attempt}: assembled hulls={summary['hullCount']} "
                    f"structures={summary['structureCount']} items={summary['itemCount']} "
                    f"wires={summary['wireCount']} waypoints={summary['waypointCount']}"
                )
                self._log(f"attempt {attempt}: clearing editor and building...")
                self.bridge.clear_all(layers=["AI_Core", "AI_BasicShell"])
                build_result = self.bridge.build_batch(payload)
                snapshot = self.bridge.get_snapshot()
                (self.log_dir / f"{slug}_attempt{attempt}_snapshot.json").write_text(
                    json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                self._validate_snapshot(payload, build_result, snapshot)
                attempt_info["durationSeconds"] = round(time.monotonic() - started, 2)
                attempt_info["summary"] = summary
                attempt_info["assemblyReport"] = report.to_dict()
                attempt_info["ok"] = True
                attempts.append(attempt_info)
                self._log(f"attempt {attempt}: ALL MODULAR VALIDATIONS PASSED")
                return ModularAgentResult(
                    ok=True,
                    plan=plan_data,
                    payload=payload,
                    report=report,
                    snapshot=snapshot,
                    build_result=build_result,
                    attempts=attempts,
                    slug=slug,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = self._error_text(exc)
                attempt_info["ok"] = False
                attempt_info["error"] = last_error
                attempt_info["durationSeconds"] = round(time.monotonic() - started, 2)
                attempts.append(attempt_info)
                self._log(f"attempt {attempt} failed: {last_error}")
                (self.log_dir / f"{slug}_attempt{attempt}_error.txt").write_text(
                    last_error + "\n", encoding="utf-8"
                )

        return ModularAgentResult(
            ok=False,
            plan=plan_data or {},
            attempts=attempts,
            error=last_error,
            slug=slug,
        )
