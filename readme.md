# BaroAIBridge

Experimental deterministic submarine-generation bridge for **Barotrauma 1.15.38.1**.

This repository is a research prototype. The basic framework works, but many
detail-level behaviours are unfinished; contributions and experiments are
welcome.

## What is here

- **Phase 3.2 default pipeline** — `SubBlueprint` JSON -> deterministic grid
  compiler -> rectangular two-deck submarine.
  Default CLI path:
  `tools/generate_sub.py` (`--pipeline legacy`).
- **Phase 4 editor bridge** — C# client plus Python bridge for creating hulls,
  structures, gaps, items, wires and waypoints in the Submarine Editor.
- **Phase 5A module assets** — extracted official modules, catalog, schemas and
  the optional module assembler. These are preserved as assets, but modular
  assembly is **not** the default path.
- **LLM planner** — optional OpenAI-compatible natural-language planning into a
  `SubBlueprint`.

## Quick start

### Preset, no API key

```powershell
cd <repo>
python tools\generate_sub.py --preset attack_mk2 --compile-only
```

Compiled JSON is written under `logs\phase3\`.

### Live editor build

Start Barotrauma, open the **Submarine Editor**, then run without
`--compile-only` from the project directory:

```powershell
python tools\generate_sub.py --preset attack_mk2
```

The editor bridge listens on `127.0.0.1:47621`.

### Natural language / LLM

```powershell
$env:BARO_LLM_BASE_URL = "https://api.deepseek.com"
$env:BARO_LLM_API_KEY  = "sk-..."
$env:BARO_LLM_MODEL    = "deepseek-chat"

python tools\generate_sub.py --prompt "Build a two-deck attack submarine..." --compile-only
```

The default pipeline is Phase 3.2; use `--pipeline modular` only when you
explicitly want the experimental Phase 5A module assembler.

## Layout

```text
agent/            Bridge client, architect agents, LLM planners
compiler/         Blueprint compiler, layout, sealing, packing, wiring
tools/            generation, extraction, validation and build utilities
modules/          Phase 5A module assets and catalog
schemas/          JSON schemas
docs/             contracts and known issues
ClientProject/    C# editor bridge source
logs/             local-only generated evidence (ignored by Git)
```

## Status

This is an experiment. Known issues and the current test limitations are listed
in [`docs/known_issues.md`](docs/known_issues.md).

In particular, the deployed C# client DLL in the test environment does not match
the DLL baseline stated by the project, and Phase 3.2 live floor/wall alignment
fails its autosave checks. Do not present compile-only success as live
acceptance.

## Requirements

- Barotrauma `1.15.38.1`
- Python 3.12
- .NET / Barotrauma modding toolchain for rebuilding the C# client
- Git is not required to compile the generated JSON

## License

MIT — see [`LICENSE`](LICENSE).
