# BaroAIBridge Modular Assembly Contract (Phase 4)

Status: normative for module extraction, assembly compilation, C# `editor.build_batch`
payloads and roundtrip tests.

## 1. Coordinate system

- A module has a **local coordinate system whose origin is the lower-left corner of the
  module's outer-wall bounding box**, with **+Y upward**.
- All geometry is in integer layout pixels, matching `Submarine` layout units.
- `rect.x` / `rect.y` are always the **top-left** corner of the rectangle. This is the
  convention already used by `EditorBatchExecutor` and by the `.sub` XML.
- `rect` fields are `{ "x", "y", "width", "height" }`.
- When extracting an XML `Item`/`Structure`/`Gap` rectangle, convert to the editor's
  center-point payload form as:
  - `center.x = rect.x + rect.w / 2`
  - `center.y = rect.y - rect.h / 2`
- A module instance is placed by a single integer translation `origin` (its local origin
  in assembly/world coordinates). All local geometry is translated by `origin`; no
  per-entity coordinate rewriting is otherwise permitted.
- Module extraction normalizes source XML coordinates: the module's source outer-wall
  bbox lower-left becomes `(0, 0)`. Entities keep their relative top-left rects.
- Module local `rect.y` remains top-left (Y downward inside the rect field); the local
  origin/Y-up statement refers to the placement coordinate frame. Converters must not
  mix the two conventions.

## 2. ID namespace and remapping

Every module-local entity has a `localId` unique inside that module. When instantiated
with `instanceId`:

```
globalId = instanceId + "__" + localId
```

Rules:

1. Build the **complete** localId -> globalId map before compiling the instance.
2. Rewrite every reference through that map, including:
   - `item.linkedTo`
   - `wire.from.itemId` and `wire.to.itemId`
   - `waypoint.ladderItemId`
   - `waypoint.connections`
   - `passagePort.doorId`, `passagePort.gapId`, `passagePort.ladderItemId`
   - `whenConnected.removeIds`, `whenSealed.removeIds`
   - netPort pin `itemId`s
3. Wire IDs and waypoint IDs are also namespaced (`{instanceId}__{wireId}`, etc.).
4. A local reference to an entity not instantiated by that module is a compile error
   unless it is explicitly a boundary reference handled by a port.
5. Instance IDs must match `^[A-Za-z0-9_]+$`; generated build_batch IDs must not contain
   characters that the C# protocol rejects.

## 3. Passage ports and deterministic placement

A `passagePort` describes one open doorway/hatch on a module boundary.

```json
{
  "id": "p_door_aft",
  "kind": "door",
  "anchor": {"x": 128, "y": 224},
  "normal": "left",
  "width": 128,
  "gapId": "gap_0001",
  "doorId": "item_door_0001",
  "ladderItemId": null,
  "whenConnected": {
    "keepWallOn": "from",
    "removeIds": ["wall_aft_0003", "gap_0001", "item_door_0001"]
  },
  "whenSealed": {
    "removeIds": [],
    "addWalls": [
      {"prefab": "ff_y_wall", "rect": {"x": 0, "y": 0, "width": 16, "height": 448}}
    ]
  }
}
```

- `anchor` lies **on the shared-wall centerline**, not on either wall's inner edge.
- `normal` is the outward direction of the port (`left`, `right`, `up`, `down`).
- Placing module B relative to already-placed module A with ports A and B connected:

```
originB = originA + anchorA - anchorB
```

- `connection.from` (module A side) **keeps** the shared wall + door/Gap. The
  `connection.to` side executes `whenConnected.removeIds` for the duplicate wall/door/Gap.
  The assembler deduplicates the port pair and emits exactly one shared wall/door/Gap.
- An unconnected passagePort executes `whenSealed`:
  - remove `whenSealed.removeIds`
  - add `whenSealed.addWalls` rectangles in module-local coordinates.
- `whenConnected.keepWallOn` must be `"from"` for v1. If a port pair names a duplicated
  entity on both sides, the `to` side removes it.
- The final assembly must not contain two Hulls that overlap; the assembler validates
  this after offsets are solved.
- Door/hatch side is the `from` module's door item. The door item's `linkedTo` must
  include the kept Gap's global ID.

## 4. Net ports and cross-module wiring

A `netPort` is a wiring boundary. Module-internal wiring stays inside the module; it
only stores a route from a device pin to the boundary exit point:

```json
{
  "id": "net_reactor_power",
  "pins": [
    {
      "itemId": "item_reactor_0001",
      "connection": "power_out",
      "route": [{"x": 120, "y": 120}, {"x": 120, "y": 200}],
      "exit": {"x": 0, "y": 224}
    }
  ]
}
```

When two netPorts A and B are connected, the assembler emits **one** Wire whose
waypoints are:

```
A.route + [A.exit] + via + [B.exit] + reverse(B.route)
```

- `wire.from` is the source pin of A; `wire.to` is the target pin of B.
- `via` is an optional list of assembly-space points.
- If direction is reversed, the same formula is mirrored and endpoints swapped.
- Every pin count on both endpoints must be checked against the prefab's
  `maxwires` (vanilla limit is 5 unless the catalog says otherwise). A compile that
  would exceed the limit must fail, never silently drop a wire.
- Local wires that do not leave a module remain normal two-endpoint wires; their
  waypoint route may be empty.

## 5. Roundtrip extraction rules

- Extract `.sub` files as Gzip XML.
- For a full-sub roundtrip, the extractor emits one module whose local origin is the
  lower-left of the whole sub's outer-wall bbox. Source XML top-left rects are
  converted only at the payload boundary, not while indexing.
- `ConnectionPanel` child links `<link w="..." i="..."/>` are reverse-indexed:
  - `<link w="wireId" i="fromItemId"/>` belongs to a component endpoint; the actual
    component pin name is resolved from the link's parent `Connection` name.
  - If both endpoint links are present, wire `from`/`to` are reconstructed.
- `linkedTo` attributes/lists are preserved; door items keep their Gap references.
- WayPoint ladder references are resolved to a logical item ID (`ladderItemId`) and
  re-bound through the public C# WayPoint API during build.
- Light/Relay initial state is preserved via `componentProperties`:
  - `LightComponent.IsOn`
  - `RelayComponent.IsOn`
  - `MemoryComponent.Value` when present
- Flip/scale fields are preserved for structures and items.
- A whole-sub module is validated by building it, taking a snapshot, forcing an editor
  autosave, and comparing:
  - hull count/rects/room names
  - structure count + prefab/rect/flip/scale
  - item count + prefab + rect + flip/scale
  - wire count + dual-ended endpoints
  - lamp/relay IsOn state
  - ladder waypoint connectivity and waypoint graph component count
  - no snapshot error / overLimit

## 6. C# protocol extensions (backward compatible)

Optional additions to `editor.build_batch`:

- `structures[].scale` (float, default `1.0`)
- `items[].flippedX` / `items[].flippedY` (bool)
- `items[].scale` (float, default `1.0`)
- `items[].componentProperties` (object; at least LightComponent.IsOn,
  RelayComponent.IsOn, MemoryComponent.Value)
- `waypoints[].ladderItemId` (logical item ID in this batch; resolves to the public
  WayPoint ladder reference property)
- AssemblyPlan `modules[].mirrorX` (optional): horizontally mirrors a module's
  local geometry, port anchors/normals, netPort exits and entity flip flags
  without changing local IDs.
- Module metadata `hullStyle` and `placementZone` (`bow`, `stern`, `keel`,
  `midship`). `allowMixedHullStyle` defaults to false; mixed styles are rejected
  unless explicitly allowed.
- `passagePort.externalDockOnly` ports are outboard-only and must never appear
  in `AssemblyPlan.connections`.
- Hard geometry rules: bow must be rightmost with no connected right port;
  stern modules stay in the leftmost 40%; keel is below the main hull and no
  midship may extend below the keel baseline; both ends must be closed.
- Generated entities carry a `layer` string. The compiler marks functional
  entities `AI_Core`; automatically generated outer walls are
  `AI_BasicShell`. The editor's public `MapEntity.Layer` string is the source of
  truth and is visible through `editor.get_snapshot.layers`.
- Layered regeneration uses `editor.clear_all` with
  `{"layers":["AI_Core","AI_BasicShell"]}`. Empty/omitted layers retain the
  legacy full-clear behavior. Wires attached to removed items are removed with
  their owners; all other layers are preserved untouched.
- MirrorX reflects turret/item angles with `angle -> 180 - angle` (degrees),
  toggles `flippedX`, and swaps left/right port normals. The C# executor
  re-applies the final rotation after `Item.FlipX` and synchronizes
  `Turret.BaseRotation`, so the visual barrel and firing arc agree.
- Auto-shell boxing adds body-enabled `ff_x_wall`/`ff_y_wall` strips around
  exposed hull edges on `AI_BasicShell`, leaving `externalDockOnly` openings
  cut out. It never changes hull rectangles or the existing topology checks.

Omitted fields mean the current behavior is unchanged.

## 7. Determinism and validation

- Module placement order is exactly the order of `AssemblyPlan.modules`; each module
  references a previously placed module in its connection (no floating origins).
- Passage connections are processed in plan order. The first placement is fixed at
  `(0, 0)` or its explicit `origin`; all others derive from `originB = originA + anchorA - anchorB`.
- Build payload entity order is deterministic: hulls, structures, gaps, items, wires,
  waypoints, in module/instance order.
- Validation is mandatory:
  - no overlapping Hulls
  - every connected passage has exactly one kept wall/door/Gap on the from side
  - every open passage is sealed
  - every netPort pin count checked
  - all wire endpoints are dual-ended
  - waypoint graph = 1 connected component
