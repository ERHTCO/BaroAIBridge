# Phase 4 official room modules

These are slices of `Content/Submarines/Barsuk.sub` (official Barotrauma 1.15.38.1
submarine) converted to the module contract in
`docs/modular_assembly_contract.md` and `schemas/module.schema.json`.

| module file | source Hull IDs | role | rooms | ports | netPorts |
|---|---|---|---|---|---|
| `barsuk_reactor.json` | 36, 61 | reactor / power | 2 hulls (upper + lower reactor) | 2 (right door to gunnery; left door sealed if unused) | 5 (2 explicit power, 3 auto cross-wire) |
| `barsuk_gunnery.json` | 39 | gunnery / weapon | 1 | 3 (left/right doors, floor hatch down) | 5 (1 explicit + 4 auto cross-wire) |
| `barsuk_command.json` | 40 | command | 1 | 1 (left door) | 3 (1 explicit + 2 auto cross-wire) |
| `barsuk_ballast.json` | 41 | ballast | 1 | 1 (top hatch opening) | 4 (1 explicit + 3 auto cross-wire) |

Every module also carries `passagePorts[].whenConnected` and
`passagePorts[].whenSealed`. The reactor's unused left door is the seal test:
it removes the source door/Gap and adds a replacement `ff_y_wall` wall.

`assembly_plan.json` places reactor at `(0,0)` and solves the others with
`originB = originA + anchorA - anchorB`:

- gunnery: `(752, 256)`
- command: `(1632, 240)`
- ballast: `(704, 32)`

Connections:

1. reactor `p_reactor_right` (door 136/gap 139) -> gunnery `p_gunnery_left`
2. gunnery `p_gunnery_right` (door 148/gap 151) -> command `p_command_left`
3. gunnery `p_gunnery_bottom` (hatch 156/gap 159) -> ballast `p_ballast_top`

Cross-module wiring: reactor netPort `net_reactor_command_power`
(`i52.power`) is merged with command `net_command_power_in`
(`i6.power_in`) into one assembler-generated net wire. The gunnery and ballast
netPorts are present as metadata (unconnected in this first plan).

Build/regenerate:

```bat
python tools\build_phase4_modules.py
python -m compiler.module_assembler --plan modules\assembly_plan.json --output logs\phase4\module_assembly_payload.json
python tools\test_phase4_module_assembly.py --plan modules\assembly_plan.json --log-dir logs\phase4
```

Evidence: `logs/phase4/module_assembly_*` and
`logs/phase4/screenshot_phase4_module_assembly_*.webp`.

## Phase 5A expanded library

`python tools/build_module_library.py` regenerates the full library and
`modules/catalog.json`:

| module | role | source | size | passage ports |
|---|---|---|---|---|
| barsuk_reactor | reactor | Barsuk | 784x544 | 2 |
| barsuk_gunnery | weapon | Barsuk | 912x288 | 3 |
| barsuk_command | command | Barsuk | 800x272 | 1 |
| barsuk_ballast | ballast | Barsuk | 960x256 | 2 |
| dugong_airlock | airlock | Dugong | 272x272 | 3 |
| dugong_medbay | production_medical | Dugong | 480x288 | 2 |
| dugong_engine | engine | Dugong | 688x352 | 3 |
| dugong_bow_cap | bow / armor / ballast-space / sonar-space | Dugong | 432x320 | 2 |
| barsuk_stern_cap | stern / armor-shell | Barsuk | 480x256 | 2 |
| remora_production | production / fabricator / deconstructor | Remora | 1040x272 | 2 |

`modules/assembly_plan_modular_mk1.json` is the offline modular preset. It uses
the four validated Barsuk rooms plus the Dugong engine and airlock modules.
Natural-language planning uses `modules/catalog.json` +
`schemas/assembly_plan.schema.json`; see `logs/phase5a/verification_evidence_phase5a.txt`.

## Phase 5B-P0 complete Remora style

`modular_mk1` now uses a single `hullStyle: "remora"` set:

```text
remora_stern_cap  (stern)
remora_engine     (stern)
remora_reactor    (midship)
remora_gunnery    (midship)
remora_turret     (midship; official coilgun, mirrorX)
remora_command    (midship)
remora_airlock    (midship; p_external_dock externalDockOnly)
remora_production (midship; fabricator/deconstructor/medbay)
remora_bow_cap    (bow)
remora_keel       (keel)
```

The engine is at the stern, the airlock is inside the midship row, the bow and
stern caps close both ends, and the keel ballast is the only lower module.
Placement-zone, style, external-dock and keel-baseline checks live in
`compiler/module_assembler.py`; P0 evidence is in `logs/phase5b_p0/`.

## Phase 5C layers and automatic shell

Generated functional entities use `AI_Core`; the deterministic outer wall
strips use `AI_BasicShell`; manual editor additions belong on `User_Decor` or
the editor's `Default` layer. `editor.clear_all` accepts an optional `layers`
array so the modular pipeline can rebuild only the two AI layers while
preserving user decoration. Auto-shell walls are body-enabled structure strips
around exposed hull edges, with external dock openings left open.
