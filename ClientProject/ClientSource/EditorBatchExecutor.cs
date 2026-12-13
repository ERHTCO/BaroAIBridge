using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using System.Threading;
using Barotrauma;
using Barotrauma.Items.Components;
using Microsoft.Xna.Framework;

namespace BaroAIBridge;

/// <summary>
/// Phase 2A editor commands: clear_all, build_batch and get_snapshot.
/// Only called from BridgeRuntime's main-thread PostUpdate hook.
/// All protocol coordinates are submarine-layout coordinates; the executor applies
/// Submarine.HiddenSubPosition when creating entities in the editor and passes
/// layout coordinates directly to Wire.SetNodes (wire nodes are saved in layout space).
/// </summary>
internal sealed class EditorBatchExecutor
{
    // ------------------------------------------------------------------
    // editor.clear_all
    // ------------------------------------------------------------------

    public ClearAllResult ExecuteClearAll(ClearAllCommand command)
    {
        Submarine submarine = EnsureEditorReady();
        HashSet<string>? layers = command?.Layers;
        bool layerFiltered = layers != null && layers.Count > 0;

        EntityCounts before = CountEntities(submarine);
        List<string> failures = new List<string>();

        List<Item> allItems = Item.ItemList.Where(i => i.Submarine == submarine).ToList();
        bool MatchesLayer(MapEntity entity) =>
            !layerFiltered || layers!.Contains(LayerName(entity));

        List<Item> selectedOtherItems = allItems
            .Where(i => i.GetComponent<Wire>() == null && MatchesLayer(i))
            .OrderBy(i => i.ParentInventory != null ? 0 : 1)
            .ToList();
        HashSet<Item> removedOtherSet = new HashSet<Item>(selectedOtherItems);
        List<Item> wireItems = allItems
            .Where(i =>
            {
                if (i.GetComponent<Wire>() == null)
                {
                    return false;
                }

                if (!layerFiltered || layers!.Contains(LayerName(i)))
                {
                    return true;
                }

                // Wires attached to a removed entity are removed with their owner,
                // even when the wire item itself is on a preserved layer.
                Wire? wire = i.GetComponent<Wire>();
                return wire != null && wire.Connections.Any(c => c != null && removedOtherSet.Contains(c.Item));
            })
            .ToList();
        List<WayPoint> waypoints = WayPoint.WayPointList
            .Where(w => w.Submarine == submarine && MatchesLayer(w))
            .ToList();
        List<Gap> gaps = Gap.GapList
            .Where(g => g.Submarine == submarine && MatchesLayer(g))
            .ToList();
        List<Structure> structures = MapEntity.MapEntityList
            .OfType<Structure>()
            .Where(s => s.Submarine == submarine && MatchesLayer(s))
            .ToList();
        List<Hull> hulls = Hull.HullList
            .Where(h => h.Submarine == submarine && MatchesLayer(h))
            .ToList();

        BridgeLog.Info(null,
            $"editor.clear_all: layers={(layerFiltered ? string.Join(",", layers!) : "<all>")}, " +
            $"wires={wireItems.Count}, items={selectedOtherItems.Count}, waypoints={waypoints.Count}, " +
            $"gaps={gaps.Count}, structures={structures.Count}, hulls={hulls.Count}.");

        RemoveEntities(wireItems, "wires", failures);
        RemoveEntities(selectedOtherItems, "items", failures);
        RemoveEntities(waypoints, "waypoints", failures);
        RemoveEntities(gaps, "gaps", failures);
        RemoveEntities(structures, "structures", failures);
        RemoveEntities(hulls, "hulls", failures);

        try
        {
            Item.UpdateHulls();
            Gap.UpdateHulls();
            WayPoint.UpdateHulls();
        }
        catch (Exception ex)
        {
            BridgeLog.Warn(null, "Failed to refresh hull caches after clear_all.", ex);
        }

        EntityCounts after = CountEntities(submarine);
        ClearAllResult result = new ClearAllResult
        {
            Removed = new EntityCounts
            {
                Hulls = Math.Max(0, before.Hulls - after.Hulls),
                Structures = Math.Max(0, before.Structures - after.Structures),
                Gaps = Math.Max(0, before.Gaps - after.Gaps),
                Items = Math.Max(0, before.Items - after.Items),
                Wires = Math.Max(0, before.Wires - after.Wires),
                Waypoints = Math.Max(0, before.Waypoints - after.Waypoints),
            },
            Remaining = after,
        };

        if (failures.Count > 0)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.ClearFailed,
                "清空潜艇实体时发生错误。",
                string.Join(" | ", failures.Take(20)),
                null,
                "clear_all");
        }

        if (!layerFiltered &&
            (after.Hulls != 0 || after.Structures != 0 || after.Gaps != 0 ||
             after.Items != 0 || after.Wires != 0 || after.Waypoints != 0))
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.ClearFailed,
                "清空后仍有实体残留。",
                $"remaining: hulls={after.Hulls}, structures={after.Structures}, gaps={after.Gaps}, " +
                $"items={after.Items}, wires={after.Wires}, waypoints={after.Waypoints}",
                null,
                "clear_all");
        }

        result.LayerFilter = layerFiltered ? layers!.OrderBy(x => x).ToList() : null;
        BridgeLog.Info(null, layerFiltered
            ? "editor.clear_all finished (selective layers preserved)."
            : "editor.clear_all finished.");
        RefreshEditorLayers();
        return result;
    }

    // ------------------------------------------------------------------
    // editor.build_batch
    // ------------------------------------------------------------------

    public BatchBuildResult ExecuteBuildBatch(BuildBatchCommand command)
    {
        Submarine submarine = EnsureEditorReady();
        Vector2 offset = submarine.HiddenSubPosition;

        Dictionary<string, MapEntity> entitiesById = new Dictionary<string, MapEntity>(StringComparer.Ordinal);
        List<CreatedEntity> created = new List<CreatedEntity>();
        List<WireConnectionCheck> wireChecks = new List<WireConnectionCheck>();
        EntityCounts createdCounts = new EntityCounts();

        try
        {
            // Resolve all prefabs before creating anything, so most failures
            // happen before any entity exists.
            Dictionary<string, StructurePrefab> structurePrefabs = new Dictionary<string, StructurePrefab>(StringComparer.Ordinal);
            for (int i = 0; i < command.Structures.Count; i++)
            {
                StructureSpec spec = command.Structures[i];
                if (!StructurePrefab.Prefabs.TryGet(spec.Prefab, out StructurePrefab? prefab) || prefab == null)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.PrefabNotFound,
                        $"未找到 StructurePrefab：{spec.Prefab}",
                        CandidateStructurePrefabs(),
                        null,
                        $"structures[{i}]",
                        spec.Id);
                }

                structurePrefabs[spec.Id] = prefab;
            }

            Dictionary<string, ItemPrefab> itemPrefabs = new Dictionary<string, ItemPrefab>(StringComparer.Ordinal);
            for (int i = 0; i < command.Items.Count; i++)
            {
                ItemSpec spec = command.Items[i];
                if (!ItemPrefab.Prefabs.TryGet(spec.Prefab, out ItemPrefab? prefab) || prefab == null)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.PrefabNotFound,
                        $"未找到 ItemPrefab：{spec.Prefab}",
                        CandidateItemPrefabs(spec.Prefab),
                        null,
                        $"items[{i}]",
                        spec.Id);
                }

                itemPrefabs[spec.Id] = prefab;
            }

            ItemPrefab? wirePrefab = null;
            for (int i = 0; i < command.Wires.Count; i++)
            {
                string wirePrefabId = string.IsNullOrWhiteSpace(command.Wires[i].Prefab) ? "wire" : command.Wires[i].Prefab;
                if (!ItemPrefab.Prefabs.TryGet(wirePrefabId, out ItemPrefab? prefab) || prefab == null)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.WirePrefabNotFound,
                        $"未找到 Wire ItemPrefab：{wirePrefabId}",
                        CandidateItemPrefabs(wirePrefabId),
                        null,
                        $"wires[{i}]",
                        command.Wires[i].Id);
                }

                wirePrefab ??= prefab;
            }

            // 1) Hulls
            for (int i = 0; i < command.Hulls.Count; i++)
            {
                HullSpec spec = command.Hulls[i];
                Rectangle rect = ToWorldRect(spec.Rect, offset);
                Hull hull;
                try
                {
                    hull = new Hull(rect, submarine);
                    if (!string.IsNullOrWhiteSpace(spec.RoomName))
                    {
                        hull.RoomName = spec.RoomName;
                    }
                    hull.Layer = spec.Layer;
                }
                catch (Exception ex)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InternalError,
                        $"创建 Hull 失败：{spec.Id}",
                        ex.ToString(),
                        ex,
                        $"hulls[{i}]",
                        spec.Id);
                }

                Register(created, entitiesById, spec.Id, "hulls", hull);
                createdCounts.Hulls++;
                BridgeLog.Info(null, $"build_batch: created hull '{spec.Id}' id={hull.ID} rect={rect} room={hull.RoomName ?? "-"}.");
            }

            // 2) Structures
            for (int i = 0; i < command.Structures.Count; i++)
            {
                StructureSpec spec = command.Structures[i];
                Rectangle rect = ToWorldRect(spec.Rect, offset);
                Structure structure;
                try
                {
                    structure = new Structure(rect, structurePrefabs[spec.Id], submarine)
                    {
                        Submarine = submarine,
                    };
                    if (spec.FlippedX)
                    {
                        structure.FlippedX = true;
                    }

                    if (spec.FlippedY)
                    {
                        structure.FlippedY = true;
                    }

                    // The XML rect already contains the final scaled size; apply
                    // the public Scale property for rendering/physics semantics,
                    // then restore the exact source rect.
                    structure.Scale = spec.Scale;
                    structure.Rect = rect;
                    structure.Layer = spec.Layer;
                }
                catch (Exception ex)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InternalError,
                        $"创建 Structure 失败：{spec.Id}（prefab={spec.Prefab}）",
                        ex.ToString(),
                        ex,
                        $"structures[{i}]",
                        spec.Id);
                }

                Register(created, entitiesById, spec.Id, "structures", structure);
                createdCounts.Structures++;
                BridgeLog.Info(null, $"build_batch: created structure '{spec.Id}' id={structure.ID} prefab={spec.Prefab} rect={rect}.");
            }

            // 3) Gaps (they automatically find/link the hulls on both sides)
            for (int i = 0; i < command.Gaps.Count; i++)
            {
                GapSpec spec = command.Gaps[i];
                Rectangle rect = ToWorldRect(spec.Rect, offset);
                Gap gap;
                try
                {
                    gap = new Gap(rect, spec.IsHorizontal, submarine);
                    gap.Layer = spec.Layer;
                }
                catch (Exception ex)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InternalError,
                        $"创建 Gap 失败：{spec.Id}",
                        ex.ToString(),
                        ex,
                        $"gaps[{i}]",
                        spec.Id);
                }

                Register(created, entitiesById, spec.Id, "gaps", gap);
                createdCounts.Gaps++;
                BridgeLog.Info(null, $"build_batch: created gap '{spec.Id}' id={gap.ID} rect={rect} horizontal={spec.IsHorizontal}.");
            }

            // 4) Items
            for (int i = 0; i < command.Items.Count; i++)
            {
                ItemSpec spec = command.Items[i];
                Vector2 position = ToWorldPoint(spec.Position, offset);
                Item item;
                try
                {
                    item = new Item(itemPrefabs[spec.Id], position, submarine)
                    {
                        Submarine = submarine,
                    };
                    StabilizeItemAfterCreation(item, submarine);
                    if (spec.Rotation.HasValue && float.IsFinite(spec.Rotation.Value))
                    {
                        item.Rotation = spec.Rotation.Value;
                    }
                    item.FlippedX = spec.FlippedX;
                    item.FlippedY = spec.FlippedY;
                    item.Scale = spec.Scale;
                    if (spec.Rect != null)
                    {
                        // XML source rects can be resized (e.g. long ladders) and
                        // are authoritative for exact roundtrip fidelity.
                        Rectangle exactRect = ToWorldRect(spec.Rect.Value, offset);
                        // Item.Save uses DefaultRect.Width/Height for
                        // non-resizable items, so both rect and defaultRect must
                        // agree with the source XML.
                        item.DefaultRect = exactRect;
                        item.Rect = exactRect;
                    }
                    else
                    {
                        // Keep the caller's center while allowing Scale to resize
                        // the item: Item.Scale preserves the top-left corner.
                        int scaledWidth = item.Rect.Width;
                        int scaledHeight = item.Rect.Height;
                        item.Rect = new Rectangle(
                            (int)MathF.Round(position.X - scaledWidth / 2f),
                            (int)MathF.Round(position.Y + scaledHeight / 2f),
                            scaledWidth,
                            scaledHeight);
                    }
                    // FlipX/FlipY may negate item rotation for rotatable prefabs
                    // (including turrets). Re-apply the authoritative rotation after
                    // flipping and synchronize the public Turret.BaseRotation so the
                    // turret's firing arc matches the mirrored item orientation.
                    if (spec.Rotation.HasValue && float.IsFinite(spec.Rotation.Value))
                    {
                        item.Rotation = spec.Rotation.Value;
                        foreach (Turret turret in item.GetComponents<Turret>())
                        {
                            turret.BaseRotation = spec.Rotation.Value;
                        }
                    }
                    if (spec.TurretRotationLimits is { Count: 2 } limits &&
                        float.IsFinite(limits[0]) && float.IsFinite(limits[1]))
                    {
                        foreach (Turret turret in item.GetComponents<Turret>())
                        {
                            turret.RotationLimits = new Vector2(limits[0], limits[1]);
                        }
                    }
                    item.Layer = spec.Layer;
                }
                catch (Exception ex)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InternalError,
                        $"创建 Item 失败：{spec.Id}（prefab={spec.Prefab}）",
                        ex.ToString(),
                        ex,
                        $"items[{i}]",
                        spec.Id);
                }

                Register(created, entitiesById, spec.Id, "items", item);
                createdCounts.Items++;
                ApplyComponentProperties(item, spec, $"items[{i}]");
                BridgeLog.Info(null, $"build_batch: created item '{spec.Id}' id={item.ID} prefab={spec.Prefab} pos={item.Position}.");
            }

            // 5) Explicit item links (game API has no public AddLinked method in 1.15.38.1:
            //    the public MapEntity.linkedTo list plus RemoveLinked() are the real API,
            //    and the editor itself manipulates linkedTo directly, see MapEntity.UpdateEditing).
            for (int i = 0; i < command.Items.Count; i++)
            {
                ItemSpec spec = command.Items[i];
                if (spec.LinkedTo.Count == 0)
                {
                    continue;
                }

                Item item = (Item)entitiesById[spec.Id];
                Door? door = item.GetComponent<Door>();
                foreach (string targetId in spec.LinkedTo)
                {
                    if (!entitiesById.TryGetValue(targetId, out MapEntity? target))
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.LinkFailed,
                            $"linkedTo 引用了不存在的实体 id：{targetId}",
                            null,
                            null,
                            $"items[{i}].linkedTo",
                            spec.Id);
                    }

                    if (ReferenceEquals(item, target))
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            "linkedTo 不能引用自身。",
                            null,
                            null,
                            $"items[{i}].linkedTo",
                            spec.Id);
                    }

                    if (!item.linkedTo.Contains(target))
                    {
                        item.linkedTo.Add(target);
                    }

                    if (target.Linkable && target.linkedTo != null && !target.linkedTo.Contains(item))
                    {
                        target.linkedTo.Add(item);
                    }

                    if (door != null && target is Gap linkedGap)
                    {
                        // Door.GetLinkedGap() looks for a Gap in item.linkedTo and
                        // RefreshLinkedGap() sets gap.ConnectedDoor = door (Door.cs:577-594, 944-954).
                        door.RefreshLinkedGap();
                        BridgeLog.Info(null, $"build_batch: linked door '{spec.Id}' to gap '{targetId}' ({linkedGap.ID}).");
                    }
                }
            }

            // 6) Wires (both ends closed, then explicit node path)
            for (int i = 0; i < command.Wires.Count; i++)
            {
                WireSpec spec = command.Wires[i];
                Item fromItem = GetItem(entitiesById, spec.From.ItemId, $"wires[{i}].from", spec.Id);
                Item toItem = GetItem(entitiesById, spec.To.ItemId, $"wires[{i}].to", spec.Id);
                Connection fromConnection = FindConnection(fromItem, spec.From.ConnectionName, $"wires[{i}].from", spec.Id);
                Connection toConnection = FindConnection(toItem, spec.To.ConnectionName, $"wires[{i}].to", spec.Id);

                if (ReferenceEquals(fromConnection, toConnection))
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InvalidTarget,
                        "导线的 from 与 to 不能是同一个连接端口。",
                        null,
                        null,
                        $"wires[{i}]",
                        spec.Id);
                }

                Vector2 wirePosition = spec.Nodes.Count > 0
                    ? ToWorldPoint(spec.Nodes[0], offset)
                    : fromItem.Position;

                string requestedWirePrefab = string.IsNullOrWhiteSpace(spec.Prefab) ? "wire" : spec.Prefab;
                if (!ItemPrefab.Prefabs.TryGet(requestedWirePrefab, out ItemPrefab? wireItemPrefab) ||
                    wireItemPrefab == null)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.WirePrefabNotFound,
                        $"未找到 Wire ItemPrefab：{requestedWirePrefab}",
                        CandidateItemPrefabs(requestedWirePrefab),
                        null,
                        $"wires[{i}]",
                        spec.Id);
                }

                Item wireItem;
                try
                {
                    wireItem = new Item(wireItemPrefab, wirePosition, submarine)
                    {
                        Submarine = submarine,
                    };
                    StabilizeItemAfterCreation(wireItem, submarine);
                    wireItem.Layer = spec.Layer;
                }
                catch (Exception ex)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InternalError,
                        $"创建 Wire Item 失败：{spec.Id}",
                        ex.ToString(),
                        ex,
                        $"wires[{i}]",
                        spec.Id);
                }

                created.Add(new CreatedEntity(spec.Id, "wires", wireItem));
                createdCounts.Wires++;

                Wire? wire = wireItem.GetComponent<Wire>();
                if (wire == null)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.WirePrefabNotFound,
                        "导线 Item 上没有 Wire 组件。",
                        null,
                        null,
                        $"wires[{i}]",
                        spec.Id);
                }

                if (!wire.Connect(fromConnection, 0, addNode: true, sendNetworkEvent: false))
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.WireConnectFailed,
                        $"Wire.Connect 失败（from：{spec.From.ItemId}.{spec.From.ConnectionName}）。",
                        null,
                        null,
                        $"wires[{i}].from",
                        spec.Id);
                }

                fromConnection.ConnectWire(wire);
                if (!fromConnection.Wires.Contains(wire) || !ReferenceEquals(wire.Connections[0], fromConnection))
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.WireConnectFailed,
                        "导线 from 端连接未登记到 Connection。",
                        null,
                        null,
                        $"wires[{i}].from",
                        spec.Id);
                }

                if (!wire.Connect(toConnection, 1, addNode: true, sendNetworkEvent: false))
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.WireConnectFailed,
                        $"Wire.Connect 失败（to：{spec.To.ItemId}.{spec.To.ConnectionName}）。",
                        null,
                        null,
                        $"wires[{i}].to",
                        spec.Id);
                }

                toConnection.ConnectWire(wire);
                if (!toConnection.Wires.Contains(wire) || !ReferenceEquals(wire.Connections[1], toConnection))
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.WireConnectFailed,
                        "导线 to 端连接未登记到 Connection。",
                        null,
                        null,
                        $"wires[{i}].to",
                        spec.Id);
                }

                // Wire nodes are stored in submarine-layout space (Wire.Save writes them as-is);
                // apply the requested path after both connections were created.
                if (spec.Nodes.Count >= 2)
                {
                    wire.SetNodes(spec.Nodes.Select(n => new Vector2(n.X, n.Y)));
                }

                int connectedEndCount =
                    (wire.Connections[0] != null ? 1 : 0) +
                    (wire.Connections[1] != null ? 1 : 0);
                if (connectedEndCount != 2 || !fromConnection.Wires.Contains(wire) || !toConnection.Wires.Contains(wire))
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.WireConnectFailed,
                        $"导线不是双端闭合连接（connectedEndCount={connectedEndCount}）。",
                        null,
                        null,
                        $"wires[{i}]",
                        spec.Id);
                }

                wireChecks.Add(new WireConnectionCheck
                {
                    Id = spec.Id,
                    From = $"{spec.From.ItemId}.{spec.From.ConnectionName}",
                    To = $"{spec.To.ItemId}.{spec.To.ConnectionName}",
                    Connected = true,
                    ConnectedEndCount = connectedEndCount,
                });
                BridgeLog.Info(null, $"build_batch: created wire '{spec.Id}' id={wireItem.ID} " +
                    $"{spec.From.ItemId}.{spec.From.ConnectionName} <-> {spec.To.ItemId}.{spec.To.ConnectionName}, ends={connectedEndCount}.");
            }

            // 7) Waypoints (positions are the saved x/y of the waypoint)
            for (int i = 0; i < command.Waypoints.Count; i++)
            {
                WaypointSpec spec = command.Waypoints[i];
                SpawnType spawnType = Enum.Parse<SpawnType>(spec.SpawnType, ignoreCase: true);
                Vector2 worldPosition = ToWorldPoint(spec.Position, offset);
                Rectangle rect = new Rectangle(
                    (int)MathF.Round(worldPosition.X),
                    (int)MathF.Round(worldPosition.Y),
                    (int)Submarine.GridSize.X,
                    (int)Submarine.GridSize.Y);
                WayPoint.Type waypointType = spawnType == SpawnType.Path
                    ? WayPoint.Type.WayPoint
                    : WayPoint.Type.SpawnPoint;

                WayPoint waypoint;
                try
                {
                    waypoint = new WayPoint(waypointType, rect, submarine)
                    {
                        SpawnType = spawnType,
                    };
                }
                catch (Exception ex)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InternalError,
                        $"创建 WayPoint 失败：{spec.Id}",
                        ex.ToString(),
                        ex,
                        $"waypoints[{i}]",
                        spec.Id);
                }

                waypoint.Layer = spec.Layer;
                if (!string.IsNullOrWhiteSpace(spec.DoorId))
                {
                    if (!entitiesById.TryGetValue(spec.DoorId!, out MapEntity? doorEntity) || doorEntity is not Item doorItem)
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            $"doorId 引用的实体不是 Item：{spec.DoorId}",
                            null,
                            null,
                            $"waypoints[{i}].doorId",
                            spec.Id);
                    }

                    Door? door = doorItem.GetComponent<Door>();
                    if (door == null)
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            $"doorId 指向的 Item 没有 Door 组件：{spec.DoorId}",
                            null,
                            null,
                            $"waypoints[{i}].doorId",
                            spec.Id);
                    }

                    Gap? linkedGap = doorItem.linkedTo.OfType<Gap>().FirstOrDefault();
                    if (linkedGap == null)
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            $"门 {spec.DoorId} 没有关联的 Gap，无法创建门 WayPoint。",
                            null,
                            null,
                            $"waypoints[{i}].doorId",
                            spec.Id);
                    }

                    door.RefreshLinkedGap();
                    waypoint.ConnectedGap = linkedGap;
                }

                if (!string.IsNullOrWhiteSpace(spec.LadderItemId))
                {
                    if (!entitiesById.TryGetValue(spec.LadderItemId!, out MapEntity? ladderEntity) ||
                        ladderEntity is not Item ladderItem)
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            $"ladderItemId 引用的实体不是 Item：{spec.LadderItemId}",
                            null,
                            null,
                            $"waypoints[{i}].ladderItemId",
                            spec.Id);
                    }

                    Ladder? ladder = ladderItem.GetComponent<Ladder>();
                    if (ladder == null)
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            $"ladderItemId 指向的 Item 没有 Ladder 组件：{spec.LadderItemId}",
                            null,
                            null,
                            $"waypoints[{i}].ladderItemId",
                            spec.Id);
                    }

                    waypoint.Ladders = ladder;
                }

                waypoint.FindHull();
                Register(created, entitiesById, spec.Id, "waypoints", waypoint);
                createdCounts.Waypoints++;
                BridgeLog.Info(null, $"build_batch: created waypoint '{spec.Id}' id={waypoint.ID} " +
                    $"pos=({spec.Position.X},{spec.Position.Y}) spawn={spawnType}.");
            }

            // 8) Waypoint connectivity (WayPoint.ConnectTo stores the link on both ends)
            for (int i = 0; i < command.Waypoints.Count; i++)
            {
                WaypointSpec spec = command.Waypoints[i];
                WayPoint waypoint = entitiesById[spec.Id] as WayPoint
                    ?? throw new BridgeExecutionException(
                        BridgeErrorCodes.InternalError, $"WayPoint 注册丢失：{spec.Id}", null, null, $"waypoints[{i}]", spec.Id);

                for (int c = 0; c < spec.Connections.Count; c++)
                {
                    string fromId = spec.Connections[c][0];
                    string toId = spec.Connections[c][1];
                    if (!entitiesById.TryGetValue(fromId, out MapEntity? fromEntity) || fromEntity is not WayPoint fromWaypoint)
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            $"connections 引用了不存在的 WayPoint id：{fromId}",
                            null,
                            null,
                            $"waypoints[{i}].connections[{c}]",
                            spec.Id);
                    }

                    if (!entitiesById.TryGetValue(toId, out MapEntity? toEntity) || toEntity is not WayPoint toWaypoint)
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            $"connections 引用了不存在的 WayPoint id：{toId}",
                            null,
                            null,
                            $"waypoints[{i}].connections[{c}]",
                            spec.Id);
                    }

                    if (ReferenceEquals(fromWaypoint, toWaypoint))
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.InvalidTarget,
                            "WayPoint 不能连接到自身。",
                            null,
                            null,
                            $"waypoints[{i}].connections[{c}]",
                            spec.Id);
                    }

                    fromWaypoint.ConnectTo(toWaypoint);
                    if (!fromWaypoint.linkedTo.Contains(toWaypoint) || !toWaypoint.linkedTo.Contains(fromWaypoint))
                    {
                        throw new BridgeExecutionException(
                            BridgeErrorCodes.LinkFailed,
                            $"WayPoint 双向连接失败：{fromId} <-> {toId}",
                            null,
                            null,
                            $"waypoints[{i}].connections[{c}]",
                            spec.Id);
                    }
                }
            }

            try
            {
                Item.UpdateHulls();
                Gap.UpdateHulls();
                WayPoint.UpdateHulls();
            }
            catch (Exception ex)
            {
                BridgeLog.Warn(null, "Failed to refresh hull caches after build_batch.", ex);
            }

            WaypointGraphReport graph = BuildWaypointGraph(submarine);
            float totalHullArea = Hull.HullList
                .Where(h => h.Submarine == submarine)
                .Sum(h => h.Volume);

            BatchBuildResult result = new BatchBuildResult
            {
                Created = createdCounts,
                Wires = wireChecks,
                WaypointConnectedComponents = graph.ComponentCount,
                TotalHullArea = totalHullArea,
            };
            BridgeLog.Info(null,
                $"editor.build_batch finished: hulls={createdCounts.Hulls}, structures={createdCounts.Structures}, " +
                $"gaps={createdCounts.Gaps}, items={createdCounts.Items}, wires={createdCounts.Wires}, " +
                $"waypoints={createdCounts.Waypoints}, waypointComponents={graph.ComponentCount}.");
            RefreshEditorLayers();
            return result;
        }
        catch (BridgeExecutionException ex)
        {
            bool rollbackFailed = Rollback(created);
            if (rollbackFailed)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.PartialCreateFailed,
                    "批量创建失败，且回滚未能安全删除所有已创建对象。",
                    $"original: {ex.Code} - {ex.Message}; created: {DescribeCreated(created)}",
                    ex,
                    ex.Step,
                    ex.EntityId);
            }

            throw;
        }
        catch (Exception ex)
        {
            bool rollbackFailed = Rollback(created);
            if (rollbackFailed)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.PartialCreateFailed,
                    "批量创建发生异常，且回滚未能安全删除所有已创建对象。",
                    $"created: {DescribeCreated(created)}; exception: {ex}",
                    ex,
                    "internal");
            }

            throw new BridgeExecutionException(
                BridgeErrorCodes.InternalError,
                "批量创建时发生未处理异常。",
                ex.ToString(),
                ex,
                "internal");
        }
    }

    // ------------------------------------------------------------------
    // editor.get_snapshot
    // ------------------------------------------------------------------

    public SnapshotResult ExecuteSnapshot()
    {
        Submarine submarine = EnsureEditorReady();
        try
        {
            List<Hull> hulls = Hull.HullList.Where(h => h.Submarine == submarine).ToList();
            List<Item> allItems = Item.ItemList.Where(i => i.Submarine == submarine).ToList();
            List<Item> wireItems = allItems.Where(i => i.GetComponent<Wire>() != null).ToList();
            List<Item> nonWireItems = allItems.Where(i => i.GetComponent<Wire>() == null).ToList();
            List<WayPoint> waypoints = WayPoint.WayPointList.Where(w => w.Submarine == submarine).ToList();
            List<Gap> gaps = Gap.GapList.Where(g => g.Submarine == submarine).ToList();
            List<Structure> structures = MapEntity.MapEntityList
                .OfType<Structure>()
                .Where(s => s.Submarine == submarine)
                .ToList();
            List<Item> pumps = allItems.Where(i => i.GetComponent<Pump>() != null).ToList();

            // Hulls / ballast detection
            HullsReport hullsReport = new HullsReport();
            foreach (Hull hull in hulls)
            {
                bool isBallast = IsBallastHull(hull, pumps);
                hullsReport.Items.Add(new HullReport
                {
                    Id = hull.ID,
                    RoomName = hull.RoomName ?? string.Empty,
                    Area = hull.Volume,
                    IsBallast = isBallast,
                    IsWetRoom = hull.IsWetRoom,
                });
                hullsReport.Count++;
                hullsReport.TotalArea += hull.Volume;
                if (isBallast)
                {
                    hullsReport.BallastArea += hull.Volume;
                }
            }

            hullsReport.BallastAreaRatio = hullsReport.TotalArea > 0f
                ? hullsReport.BallastArea / hullsReport.TotalArea
                : 0f;

            // Connection panels / pin usage
            List<ConnectionPanelReport> panelReports = new List<ConnectionPanelReport>();
            foreach (Item item in nonWireItems)
            {
                List<ConnectionPanel> panels = item.GetComponents<ConnectionPanel>().ToList();
                if (panels.Count == 0)
                {
                    continue;
                }

                int connections = 0;
                int usedWires = 0;
                int maxWires = 0;
                bool overLimit = false;
                foreach (ConnectionPanel panel in panels)
                {
                    foreach (Connection connection in panel.Connections)
                    {
                        connections++;
                        usedWires += connection.Wires.Count;
                        maxWires += connection.MaxWires;
                        if (connection.Wires.Count > connection.MaxWires)
                        {
                            overLimit = true;
                        }
                    }
                }

                panelReports.Add(new ConnectionPanelReport
                {
                    ItemId = item.ID,
                    Identifier = item.Prefab?.Identifier.ToString() ?? string.Empty,
                    Connections = connections,
                    UsedWires = usedWires,
                    MaxWires = maxWires,
                    OverLimit = overLimit,
                });
            }

            // Wires
            WiresReport wiresReport = new WiresReport
            {
                Total = wireItems.Count,
                DualEnded = wireItems.Count(item =>
                {
                    Wire? wire = item.GetComponent<Wire>();
                    return wire != null && wire.Connections[0] != null && wire.Connections[1] != null;
                }),
            };

            Dictionary<string, EntityCounts> layerCounts = new Dictionary<string, EntityCounts>(StringComparer.Ordinal);
            void AddLayerCount(MapEntity entity, Action<EntityCounts> increment)
            {
                string key = LayerName(entity);
                if (!layerCounts.TryGetValue(key, out EntityCounts? counts))
                {
                    counts = new EntityCounts();
                    layerCounts[key] = counts;
                }

                increment(counts);
            }

            foreach (Hull hull in hulls) AddLayerCount(hull, c => c.Hulls++);
            foreach (Structure structure in structures) AddLayerCount(structure, c => c.Structures++);
            foreach (Gap gap in gaps) AddLayerCount(gap, c => c.Gaps++);
            foreach (Item item in nonWireItems) AddLayerCount(item, c => c.Items++);
            foreach (Item item in wireItems) AddLayerCount(item, c => c.Wires++);
            foreach (WayPoint waypoint in waypoints) AddLayerCount(waypoint, c => c.Waypoints++);

            List<LayerEntityReport> layerEntities = new List<LayerEntityReport>();
            void AddLayerEntity(MapEntity entity, string kind, string? prefab = null, string? roomName = null)
            {
                Turret? turret = (entity as Item)?.GetComponent<Turret>();
                layerEntities.Add(new LayerEntityReport
                {
                    Id = entity.ID.ToString(),
                    Kind = kind,
                    Layer = LayerName(entity),
                    Prefab = prefab,
                    RoomName = roomName,
                    Rect = new RectReport
                    {
                        X = entity.Rect.X,
                        Y = entity.Rect.Y,
                        Width = entity.Rect.Width,
                        Height = entity.Rect.Height,
                    },
                    FlippedX = entity is Item || entity is Structure ? entity.FlippedX : null,
                    FlippedY = entity is Item || entity is Structure ? entity.FlippedY : null,
                    Rotation = entity is Item item ? item.Rotation : null,
                    TurretBaseRotation = turret?.BaseRotation,
                    TurretRotationLimits = turret == null
                        ? null
                        : new List<float> { turret.RotationLimits.X, turret.RotationLimits.Y },
                });
            }

            foreach (Hull hull in hulls) AddLayerEntity(hull, "hull", roomName: hull.RoomName);
            foreach (Structure structure in structures) AddLayerEntity(structure, "structure", structure.Prefab?.Identifier.ToString());
            foreach (Gap gap in gaps) AddLayerEntity(gap, "gap");
            foreach (Item item in nonWireItems) AddLayerEntity(item, "item", item.Prefab?.Identifier.ToString());
            foreach (Item item in wireItems) AddLayerEntity(item, "wire", item.Prefab?.Identifier.ToString());
            foreach (WayPoint waypoint in waypoints) AddLayerEntity(waypoint, "waypoint");

            SnapshotResult result = new SnapshotResult
            {
                Hulls = hullsReport,
                Counts = new EntityCounts
                {
                    Hulls = hulls.Count,
                    Structures = structures.Count,
                    Gaps = gaps.Count,
                    Items = nonWireItems.Count,
                    Wires = wireItems.Count,
                    Waypoints = waypoints.Count,
                },
                Layers = layerCounts,
                LayerEntities = layerEntities,
                ConnectionPanels = panelReports,
                Wires = wiresReport,
                WaypointGraph = BuildWaypointGraph(submarine),
            };
            BridgeLog.Info(null,
                $"editor.get_snapshot: hulls={result.Counts.Hulls}, structures={result.Counts.Structures}, " +
                $"gaps={result.Counts.Gaps}, items={result.Counts.Items}, wires={result.Counts.Wires}, " +
                $"waypoints={result.Counts.Waypoints}, components={result.WaypointGraph.ComponentCount}, " +
                $"dualEndedWires={result.Wires.DualEnded}.");
            return result;
        }
        catch (Exception ex)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.SnapshotFailed,
                "生成编辑器快照时发生异常。",
                ex.ToString(),
                ex,
                "get_snapshot");
        }
    }

    // ------------------------------------------------------------------
    // Shared helpers
    // ------------------------------------------------------------------

    private static Submarine EnsureEditorReady()
    {
        if (!ReferenceEquals(Thread.CurrentThread, GameMain.MainThread))
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.InternalError, "请求没有在游戏主线程执行，已拒绝执行。");
        }

        if (GameMain.Instance == null || !GameMain.Instance.HasLoaded)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.ContentNotReady, "游戏内容尚未完成加载。");
        }

        if (GameMain.SubEditorScreen == null ||
            !ReferenceEquals(Screen.Selected, GameMain.SubEditorScreen) ||
            Submarine.Unloading)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.NotInSubEditor, "当前不在潜艇编辑器中（SubEditorScreen 不是当前屏幕）。");
        }

        if (GameMain.SubEditorScreen.WiringMode)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.WrongEditorMode, "当前处于 Wiring Mode，必须先切换到 Edit Mode 才能操作。");
        }

        Submarine? submarine = Submarine.MainSub;
        if (submarine == null)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.SubmarineNotLoaded, "当前没有已加载的潜艇（Submarine.MainSub 为 null）。");
        }

        return submarine;
    }

    private static Rectangle ToWorldRect(WallRectangle rect, Vector2 offset)
    {
        return new Rectangle(
            (int)MathF.Round(rect.X + offset.X),
            (int)MathF.Round(rect.Y + offset.Y),
            Math.Max(1, (int)MathF.Round(rect.Width)),
            Math.Max(1, (int)MathF.Round(rect.Height)));
    }

    private static Vector2 ToWorldPoint(Point2 point, Vector2 offset)
    {
        return new Vector2(point.X + offset.X, point.Y + offset.Y);
    }

    private static void Register(
        List<CreatedEntity> created,
        Dictionary<string, MapEntity> entitiesById,
        string logicalId,
        string kind,
        MapEntity entity)
    {
        created.Add(new CreatedEntity(logicalId, kind, entity));
        entitiesById[logicalId] = entity;
    }

    /// <summary>
    /// Plugin-created hulls are not inserted into the editor's existing EntityGrid,
    /// so Item.FindHull() can return null. For items with a physics Body, FindHull()
    /// then writes Submarine = CurrentHull?.Submarine => null. That makes the item
    /// disappear from snapshot filters and from the saved sub. Re-assert the real
    /// submarine and resolve the hull with the unoptimized lookup (the editor itself
    /// uses the same fallback for waypoints).
    /// </summary>
    private static void StabilizeItemAfterCreation(Item item, Submarine submarine)
    {
        item.FindHull();
        item.Submarine = submarine;
        if (item.body != null)
        {
            item.body.Submarine = submarine;
        }

        Hull? hull = Hull.FindHullUnoptimized(item.WorldPosition, item.CurrentHull);
        if (hull != null)
        {
            item.CurrentHull = hull;
        }
    }

    /// <summary>
    /// Apply optional initial component properties from the build_batch item spec.
    /// LightComponent is public and set through the normal generic API; RelayComponent
    /// and MemoryComponent are internal in 1.15.38.1, so their public properties are
    /// written through reflection on the component instance returned by
    /// Item.GetComponents&lt;ItemComponent&gt;(). No private members are touched.
    /// </summary>
    private static void ApplyComponentProperties(Item item, ItemSpec spec, string step)
    {
        foreach (KeyValuePair<string, JsonElement> entry in spec.ComponentProperties)
        {
            string key = entry.Key;
            int separator = key.LastIndexOf('.');
            if (separator <= 0 || separator >= key.Length - 1)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.InvalidComponentProperty,
                    $"componentProperties 属性键格式无效：{key}",
                    "Expected '<ComponentType>.<PropertyName>'.",
                    null,
                    step,
                    spec.Id);
            }

            string typeName = key.Substring(0, separator);
            string propertyName = key.Substring(separator + 1);
            string simpleTypeName = typeName.Substring(typeName.LastIndexOf('.') + 1);

            if (string.Equals(simpleTypeName, nameof(LightComponent), StringComparison.Ordinal))
            {
                LightComponent? light = item.GetComponent<LightComponent>();
                if (light == null)
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InvalidComponentProperty,
                        $"物品 '{spec.Id}' 没有 LightComponent。",
                        null,
                        null,
                        step,
                        spec.Id);
                }

                if (!string.Equals(propertyName, nameof(LightComponent.IsOn), StringComparison.Ordinal))
                {
                    throw new BridgeExecutionException(
                        BridgeErrorCodes.InvalidComponentProperty,
                        $"LightComponent 不支持属性 '{propertyName}'。",
                        "Only LightComponent.IsOn is supported by this protocol.",
                        null,
                        step,
                        spec.Id);
                }

                light.IsOn = ReadComponentBool(entry.Value, key, spec, step);
                continue;
            }

            // RelayComponent / MemoryComponent are internal classes in 1.15.38.1;
            // their public properties must be set through reflection on the component
            // instance. This also gives a safe path for future internal components.
            ItemComponent? component = item.GetComponents<ItemComponent>()
                .FirstOrDefault(candidate => string.Equals(candidate.GetType().Name, simpleTypeName, StringComparison.Ordinal));
            if (component == null)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.InvalidComponentProperty,
                    $"物品 '{spec.Id}' 没有组件 '{simpleTypeName}'。",
                    null,
                    null,
                    step,
                    spec.Id);
            }

            PropertyInfo? property = component.GetType().GetProperty(
                propertyName,
                BindingFlags.Public | BindingFlags.Instance);
            if (property == null || !property.CanWrite)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.InvalidComponentProperty,
                    $"组件 '{simpleTypeName}' 没有可写公开属性 '{propertyName}'。",
                    null,
                    null,
                    step,
                    spec.Id);
            }

            object? converted = ConvertComponentProperty(entry.Value, property.PropertyType, key, spec, step);
            try
            {
                property.SetValue(component, converted);
            }
            catch (Exception ex)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.InvalidComponentProperty,
                    $"写入组件属性 '{key}' 失败。",
                    ex.ToString(),
                    ex,
                    step,
                    spec.Id);
            }
        }
    }

    private static bool ReadComponentBool(JsonElement value, string key, ItemSpec spec, string step)
    {
        if (value.ValueKind == JsonValueKind.True) { return true; }
        if (value.ValueKind == JsonValueKind.False) { return false; }
        if (value.ValueKind == JsonValueKind.String &&
            bool.TryParse(value.GetString(), out bool parsed))
        {
            return parsed;
        }

        throw new BridgeExecutionException(
            BridgeErrorCodes.InvalidComponentProperty,
            $"组件属性 '{key}' 需要布尔值。",
            null,
            null,
            step,
            spec.Id);
    }

    private static object? ConvertComponentProperty(
        JsonElement value,
        Type targetType,
        string key,
        ItemSpec spec,
        string step)
    {
        try
        {
            if (targetType == typeof(bool))
            {
                return ReadComponentBool(value, key, spec, step);
            }

            if (targetType == typeof(string))
            {
                return value.ValueKind == JsonValueKind.String ? value.GetString() : value.GetRawText();
            }

            if (targetType == typeof(float))
            {
                return value.ValueKind == JsonValueKind.Number
                    ? value.GetSingle()
                    : float.Parse(value.GetString() ?? value.GetRawText(), System.Globalization.CultureInfo.InvariantCulture);
            }

            if (targetType == typeof(double))
            {
                return value.ValueKind == JsonValueKind.Number
                    ? value.GetDouble()
                    : double.Parse(value.GetString() ?? value.GetRawText(), System.Globalization.CultureInfo.InvariantCulture);
            }

            if (targetType == typeof(int))
            {
                return value.ValueKind == JsonValueKind.Number
                    ? value.GetInt32()
                    : int.Parse(value.GetString() ?? value.GetRawText(), System.Globalization.CultureInfo.InvariantCulture);
            }
        }
        catch (Exception ex)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.InvalidComponentProperty,
                $"无法把 '{key}' 的值转换为 {targetType.Name}。",
                ex.ToString(),
                ex,
                step,
                spec.Id);
        }

        throw new BridgeExecutionException(
            BridgeErrorCodes.InvalidComponentProperty,
            $"不支持组件属性 '{key}' 的目标类型 {targetType.Name}。",
            null,
            null,
            step,
            spec.Id);
    }

    private static Item GetItem(Dictionary<string, MapEntity> entitiesById, string logicalId, string step, string wireId)
    {
        if (!entitiesById.TryGetValue(logicalId, out MapEntity? entity) || entity is not Item item)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.InvalidTarget,
                $"wire 引用了不存在的 Item id：{logicalId}",
                null,
                null,
                step,
                wireId);
        }

        return item;
    }

    private static Connection FindConnection(Item item, string connectionName, string step, string wireId)
    {
        List<ConnectionPanel> panels = item.GetComponents<ConnectionPanel>().ToList();
        List<string> available = new List<string>();
        foreach (ConnectionPanel panel in panels)
        {
            foreach (Connection connection in panel.Connections)
            {
                if (string.Equals(connection.Name, connectionName, StringComparison.Ordinal))
                {
                    return connection;
                }

                available.Add(connection.Name);
            }
        }

        throw new BridgeExecutionException(
            BridgeErrorCodes.ConnectionNotFound,
            $"未找到连接端口：{item.Prefab?.Identifier}.{connectionName}",
            "可用端口: " + string.Join(", ", available),
            null,
            step,
            wireId);
    }

    private static void RemoveEntities<T>(List<T> entities, string kind, List<string> failures)
        where T : Entity
    {
        int removed = 0;
        foreach (T entity in entities)
        {
            try
            {
                if (!entity.Removed)
                {
                    entity.Remove();
                    removed++;
                }
            }
            catch (Exception ex)
            {
                failures.Add($"{kind} id={entity.ID}: {ex.Message}");
                BridgeLog.Error(null, $"editor.clear_all: failed to remove {kind} id={entity.ID}.", ex);
            }
        }

        BridgeLog.Info(null, $"editor.clear_all: removed {removed}/{entities.Count} {kind}.");
    }

    private static bool Rollback(List<CreatedEntity> created)
    {
        bool failed = false;
        for (int i = created.Count - 1; i >= 0; i--)
        {
            CreatedEntity entry = created[i];
            try
            {
                if (!entry.Entity.Removed)
                {
                    entry.Entity.Remove();
                    BridgeLog.Warn(null, $"build_batch rollback: removed {entry.Kind} '{entry.LogicalId}' id={entry.Entity.ID}.");
                }
            }
            catch (Exception ex)
            {
                failed = true;
                BridgeLog.Error(null, $"build_batch rollback: failed to remove {entry.Kind} '{entry.LogicalId}'.", ex);
            }
        }

        try
        {
            Item.UpdateHulls();
            Gap.UpdateHulls();
            WayPoint.UpdateHulls();
        }
        catch (Exception ex)
        {
            BridgeLog.Warn(null, "Failed to refresh hull caches after rollback.", ex);
        }

        return failed;
    }

    private static string DescribeCreated(List<CreatedEntity> created)
    {
        return string.Join(", ", created.Select(c => $"{c.Kind}:{c.LogicalId}(id={c.Entity.ID})"));
    }

    private static EntityCounts CountEntities(Submarine submarine)
    {
        List<Item> items = Item.ItemList.Where(i => i.Submarine == submarine).ToList();
        int wires = items.Count(i => i.GetComponent<Wire>() != null);
        return new EntityCounts
        {
            Hulls = Hull.HullList.Count(h => h.Submarine == submarine),
            Structures = MapEntity.MapEntityList.OfType<Structure>().Count(s => s.Submarine == submarine),
            Gaps = Gap.GapList.Count(g => g.Submarine == submarine),
            Items = items.Count - wires,
            Wires = wires,
            Waypoints = WayPoint.WayPointList.Count(w => w.Submarine == submarine),
        };
    }

    private static string LayerName(MapEntity entity)
    {
        return string.IsNullOrWhiteSpace(entity.Layer) ? "Default" : entity.Layer.Trim();
    }

    private static void RefreshEditorLayers()
    {
        try
        {
            GameMain.SubEditorScreen?.ReconstructLayers();
        }
        catch (Exception ex)
        {
            BridgeLog.Warn(null, "Failed to refresh SubEditorScreen layer UI.", ex);
        }
    }

    private static bool IsBallastHull(Hull hull, List<Item> pumps)
    {
        string roomName = hull.RoomName ?? string.Empty;
        if (roomName.IndexOf("ballast", StringComparison.OrdinalIgnoreCase) >= 0 ||
            roomName.IndexOf("bilge", StringComparison.OrdinalIgnoreCase) >= 0)
        {
            return true;
        }

        foreach (Item pump in pumps)
        {
            if (pump.CurrentHull == hull)
            {
                return true;
            }

            try
            {
                // Plugin-created hulls are not inserted into the editor's EntityGrid,
                // so use the unoptimized lookup (the editor does the same for waypoints).
                Hull? pumpHull = Hull.FindHullUnoptimized(pump.WorldPosition, pump.CurrentHull);
                if (pumpHull == hull)
                {
                    return true;
                }
            }
            catch (Exception ex)
            {
                BridgeLog.Warn(null, $"Failed to resolve hull for pump item id={pump.ID}.", ex);
            }
        }

        return false;
    }

    private static WaypointGraphReport BuildWaypointGraph(Submarine submarine)
    {
        List<WayPoint> waypoints = WayPoint.WayPointList.Where(w => w.Submarine == submarine).ToList();
        HashSet<WayPoint> waypointSet = new HashSet<WayPoint>(waypoints);
        HashSet<WayPoint> visited = new HashSet<WayPoint>();
        WaypointGraphReport report = new WaypointGraphReport { Count = waypoints.Count };

        foreach (WayPoint waypoint in waypoints)
        {
            int degree = 0;
            foreach (MapEntity linked in waypoint.linkedTo)
            {
                if (linked is WayPoint other && waypointSet.Contains(other))
                {
                    degree++;
                }
            }

            if (degree == 0)
            {
                report.IsolatedWaypoints.Add(waypoint.ID);
            }

            if (visited.Contains(waypoint))
            {
                continue;
            }

            int componentSize = 0;
            Queue<WayPoint> queue = new Queue<WayPoint>();
            queue.Enqueue(waypoint);
            visited.Add(waypoint);
            while (queue.Count > 0)
            {
                WayPoint current = queue.Dequeue();
                componentSize++;
                foreach (MapEntity linked in current.linkedTo)
                {
                    if (linked is WayPoint neighbor &&
                        waypointSet.Contains(neighbor) &&
                        visited.Add(neighbor))
                    {
                        queue.Enqueue(neighbor);
                    }
                }
            }

            report.ComponentCount++;
            report.LargestComponent = Math.Max(report.LargestComponent, componentSize);
        }

        return report;
    }

    private static string CandidateStructurePrefabs()
    {
        return "示例: " + string.Join(", ", StructurePrefab.Prefabs
            .Select(p => p.Identifier.ToString())
            .Where(id => id.IndexOf("wall", StringComparison.OrdinalIgnoreCase) >= 0)
            .Take(12));
    }

    private static string CandidateItemPrefabs(string requested)
    {
        IEnumerable<string> candidates = ItemPrefab.Prefabs
            .Select(p => p.Identifier.ToString())
            .Where(id => id.IndexOf(requested, StringComparison.OrdinalIgnoreCase) >= 0 ||
                         requested.IndexOf(id, StringComparison.OrdinalIgnoreCase) >= 0);
        return "候选 ItemPrefab: " + string.Join(", ", candidates.Take(12));
    }

    private sealed class CreatedEntity
    {
        public CreatedEntity(string logicalId, string kind, MapEntity entity)
        {
            LogicalId = logicalId;
            Kind = kind;
            Entity = entity;
        }

        public string LogicalId { get; }

        public string Kind { get; }

        public MapEntity Entity { get; }
    }
}
