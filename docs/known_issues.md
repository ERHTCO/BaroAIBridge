# Known issues / experimental status

This repository is an experimental research project. The basic Phase 3.2
rectangular submarine pipeline is usable, but some details are intentionally
left open for contributors.

## Phase 3.2 live placement

- `compiler/item_packer.py` places floor equipment using centre coordinates:
  `Y = hull.bottom + item.height / 2`.
- With the currently deployed client DLL
  `B8571F193E8C858240C21F22E6505D68`, the editor save places scaled items with
  an offset of roughly `height / 2`; autosave checks report floor/wall
  alignment failures.
- The project baseline calls for DLL
  `236BE4EB7F2BEE203A4DF26A736A2574`. That DLL was not present on the test
  machine, so this issue is unresolved rather than hidden by changing payload
  coordinates.

## Phase 5A modular path

- The modular path is opt-in and still experimental.
- Remora turret group extraction keeps official relative positions, but
  Test Mode watertightness and live functionality have not been signed off.
- The auto-shell is a basic deterministic skin, not an art pass.

## Test policy

Do not treat a successful compile or editor snapshot as proof of in-game
functionality. Test Mode pressure, leaks, propulsion, turret firing, oxygen and
ballast pumps must be checked separately.

## Secrets

API keys and local editor autosaves are intentionally excluded from Git.
Use environment variables for LLM credentials:

```text
BARO_LLM_BASE_URL
BARO_LLM_API_KEY
BARO_LLM_MODEL
```
