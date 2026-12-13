using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using Barotrauma;
using Barotrauma.Items.Components;
using Microsoft.Xna.Framework;

namespace BaroAIBridge;

/// <summary>
/// The only class that performs game-object operations for the Phase 1 MVP.
/// It must only be called from the game's main thread (BridgeRuntime's PostUpdate hook).
/// Creates exactly: one Structure (wall), one "junctionbox" Item and one "wire" Item,
/// then connects a single wire end to the junction box "power" connection.
/// </summary>
internal sealed class EditorMvpExecutor
{
    private const string JunctionBoxIdentifier = "junctionbox";
    private const string WireIdentifier = "wire";
    private const string ConnectionNameDefault = "power";

    // Vanilla resizable wall prefabs (StructurePrefabs.xml). All of them have Body=true,
    // which makes StructurePrefab add the "wall" tag at runtime (StructurePrefab.cs:377).
    private static readonly string[] PreferredWallIdentifiers =
    {
        "ff_x_wall",
        "ff_y_wall",
        "ff_x_wall_cables",
        "inwalll90cables",
        "y_wallwpipes",
    };

    public MvpCreateLayoutResult Execute(CreateLayoutCommand command)
    {
        // ------------------------------------------------------------------
        // Preconditions
        // ------------------------------------------------------------------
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
                BridgeErrorCodes.WrongEditorMode, "当前处于 Wiring Mode，必须先切换到 Edit Mode 才能创建对象。");
        }

        Submarine? submarine = Submarine.MainSub;
        if (submarine == null)
        {
            throw new BridgeExecutionException(
                BridgeErrorCodes.SubmarineNotLoaded, "当前没有已加载的潜艇（Submarine.MainSub 为 null）。");
        }

        StructurePrefab wallPrefab = ResolveWallPrefab();
        ItemPrefab junctionBoxPrefab = ResolveJunctionBoxPrefab();
        ItemPrefab wirePrefab = ResolveWirePrefab();

        // The request coordinates are submarine-layout (save file) coordinates.
        // In the Submarine Editor every entity is moved by Submarine.HiddenSubPosition
        // (Submarine ctor) and Structure.Save/Item.Save subtract it again on save,
        // so the editor-world rectangle/position is layout + HiddenSubPosition.
        // Wire nodes, on the other hand, are stored in layout space (Wire.Save writes
        // the node list as-is), so the free end node is used without the offset.
        Vector2 editorOffset = submarine.HiddenSubPosition;
        Rectangle wallRect = new Rectangle(
            (int)MathF.Round(command.WallRect.X + editorOffset.X),
            (int)MathF.Round(command.WallRect.Y + editorOffset.Y),
            Math.Max(1, (int)MathF.Round(command.WallRect.Width)),
            Math.Max(1, (int)MathF.Round(command.WallRect.Height)));
        Vector2 junctionBoxPosition = new Vector2(
            command.JunctionBoxPosition.X + editorOffset.X,
            command.JunctionBoxPosition.Y + editorOffset.Y);
        Vector2 freeEndNode = new Vector2(command.FreeEnd.X, command.FreeEnd.Y);

        Structure? wall = null;
        Item? junctionBox = null;
        Item? wireItem = null;
        List<string> createdObjects = new List<string>(3);

        try
        {
            // --------------------------------------------------------------
            // 1) Wall structure
            // --------------------------------------------------------------
            wall = new Structure(wallRect, wallPrefab, submarine)
            {
                Submarine = submarine,
            };
            createdObjects.Add($"Structure(identifier={wallPrefab.Identifier}, id={wall.ID}, rect={wallRect})");
            BridgeLog.Info(command.RequestId, $"Created wall: id={wall.ID}, prefab={wallPrefab.Identifier}, rect={wallRect}.");

            // --------------------------------------------------------------
            // 2) Junction box item
            // --------------------------------------------------------------
            junctionBox = new Item(junctionBoxPrefab, junctionBoxPosition, submarine)
            {
                Submarine = submarine,
            };
            junctionBox.FindHull();
            junctionBox.Submarine = submarine;
            createdObjects.Add($"Item(identifier={junctionBoxPrefab.Identifier}, id={junctionBox.ID}, position={junctionBox.Position})");
            BridgeLog.Info(command.RequestId,
                $"Created junction box: id={junctionBox.ID}, prefab={junctionBoxPrefab.Identifier}, position={junctionBox.Position}.");

            // --------------------------------------------------------------
            // 3) Wire item + Wire component
            // --------------------------------------------------------------
            wireItem = new Item(wirePrefab, junctionBoxPosition, submarine)
            {
                Submarine = submarine,
            };
            wireItem.FindHull();
            wireItem.Submarine = submarine;
            createdObjects.Add($"Item(identifier={wirePrefab.Identifier}, id={wireItem.ID}, position={wireItem.Position})");
            BridgeLog.Info(command.RequestId, $"Created wire item: id={wireItem.ID}, prefab={wirePrefab.Identifier}.");

            Wire? wire = wireItem.GetComponent<Wire>();
            if (wire == null)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.WirePrefabNotFound, "导线 Item 上没有 Wire 组件。");
            }

            // --------------------------------------------------------------
            // 4) Find the connection panel port
            // --------------------------------------------------------------
            ConnectionPanel? connectionPanel = junctionBox.GetComponent<ConnectionPanel>();
            if (connectionPanel == null)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.ConnectionNotFound, "接线盒没有 ConnectionPanel 组件。");
            }

            string connectionName = command.ConnectionName;
            Connection? connection = connectionPanel.Connections
                .FirstOrDefault(c => string.Equals(c.Name, connectionName, StringComparison.Ordinal));
            if (connection == null)
            {
                string available = string.Join(", ", connectionPanel.Connections.Select(c => c.Name));
                throw new BridgeExecutionException(
                    BridgeErrorCodes.ConnectionNotFound,
                    $"未找到指定接线端口：{connectionName}",
                    "可用连接端口名称列表: " + available);
            }

            // --------------------------------------------------------------
            // 5) Connect the first wire end only (second end must stay free)
            // --------------------------------------------------------------
            if (!wire.Connect(connection, 0, addNode: true, sendNetworkEvent: false))
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.WireConnectFailed, $"Wire.Connect 调用失败（连接端口：{connectionName}）。");
            }

            if (!ReferenceEquals(wire.Connections[0], connection))
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.WireConnectFailed, "Wire.Connect 之后导线第一个端点未指向目标 Connection。");
            }

            connection.ConnectWire(wire);
            if (!connection.Wires.Contains(wire))
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.WireConnectFailed, "Connection.ConnectWire 之后连接未登记该导线。");
            }

            // --------------------------------------------------------------
            // 6) Set the wire path: connected end -> requested free end
            // --------------------------------------------------------------
            List<Vector2> nodes = wire.GetNodes();
            Vector2 connectedNode = nodes.Count > 0
                ? nodes[0]
                : new Vector2(command.JunctionBoxPosition.X, command.JunctionBoxPosition.Y);
            wire.SetNodes(new[] { connectedNode, freeEndNode });

            // --------------------------------------------------------------
            // 7) Post-creation verification
            // --------------------------------------------------------------
            if (wall.Removed || junctionBox.Removed || wireItem.Removed)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.InternalError, "创建验证失败：对象已被标记为移除。");
            }

            if (!ReferenceEquals(wire.Connections[0], connection) || wire.Connections[1] != null)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.WireConnectFailed,
                    "导线端点状态不正确：第一端应连接到 power，第二端应保持未连接。");
            }

            List<Vector2> finalNodes = wire.GetNodes();
            if (finalNodes.Count < 2)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.WireConnectFailed, "导线路径节点少于 2 个。");
            }

            if (wire.Length <= 0f)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.WireConnectFailed, "导线路径长度无效（Length <= 0）。");
            }

            int registeredCount = connection.Wires.Count(w => ReferenceEquals(w, wire));
            if (registeredCount != 1)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.WireConnectFailed, $"连接端口登记的导线数量异常（{registeredCount}）。");
            }

            BridgeLog.Info(command.RequestId,
                $"Wire verified: connection={connection.Name}, wireId={wireItem.ID}, nodes={finalNodes.Count}, length={wire.Length:F1}, otherEnd=free.");

            return new MvpCreateLayoutResult
            {
                WallCreated = !wall.Removed,
                JunctionBoxCreated = !junctionBox.Removed,
                WireCreated = !wireItem.Removed,
                ConnectedEndCount = 1,
                WireConnection = new WireConnectionResult
                {
                    ItemIdentifier = junctionBoxPrefab.Identifier.ToString(),
                    ConnectionName = connection.Name,
                    Connected = true,
                    OtherEnd = "free",
                },
            };
        }
        catch (BridgeExecutionException)
        {
            bool rollbackFailed = Rollback(command.RequestId, createdObjects, wireItem, junctionBox, wall);
            if (rollbackFailed)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.PartialCreateFailed,
                    "创建过程中失败，并且无法安全回滚所有已创建对象。",
                    "已创建对象: " + string.Join(" | ", createdObjects));
            }

            throw;
        }
        catch (Exception ex)
        {
            bool rollbackFailed = Rollback(command.RequestId, createdObjects, wireItem, junctionBox, wall);
            if (rollbackFailed)
            {
                throw new BridgeExecutionException(
                    BridgeErrorCodes.PartialCreateFailed,
                    "创建过程中发生异常，并且无法安全回滚所有已创建对象。",
                    "已创建对象: " + string.Join(" | ", createdObjects),
                    ex);
            }

            throw new BridgeExecutionException(
                BridgeErrorCodes.InternalError, "执行布局创建时发生未处理异常。", ex.ToString(), ex);
        }
    }

    /// <summary>
    /// Removes already-created objects in reverse order using the public Entity.Remove() API.
    /// Returns true when at least one object could not be removed safely.
    /// </summary>
    private static bool Rollback(string requestId, List<string> createdObjects, Item? wireItem, Item? junctionBox, Structure? wall)
    {
        bool failed = false;
        failed |= !TryRemove(wireItem, requestId, createdObjects);
        failed |= !TryRemove(junctionBox, requestId, createdObjects);
        failed |= !TryRemove(wall, requestId, createdObjects);
        return failed;
    }

    private static bool TryRemove(Barotrauma.Entity? entity, string requestId, List<string> createdObjects)
    {
        if (entity == null)
        {
            return true;
        }

        try
        {
            if (!entity.Removed)
            {
                entity.Remove();
                BridgeLog.Warn(requestId, $"Rolled back object ID={entity.ID} ({entity.GetType().Name}).");
            }

            return true;
        }
        catch (Exception ex)
        {
            BridgeLog.Error(requestId, $"Failed to roll back object ID={entity.ID} ({entity.GetType().Name}).", ex);
            return false;
        }
    }

    private static StructurePrefab ResolveWallPrefab()
    {
        foreach (string identifier in PreferredWallIdentifiers)
        {
            if (StructurePrefab.Prefabs.TryGet(identifier, out StructurePrefab? preferred) &&
                preferred != null &&
                HasWallTag(preferred))
            {
                return preferred;
            }
        }

        List<StructurePrefab> candidates = StructurePrefab.Prefabs
            .Where(p => HasWallTag(p) && !p.Platform && !p.HideInMenus && !p.HideInEditors &&
                        (p.ResizeHorizontal || p.ResizeVertical))
            .ToList();

        // Prefer prefabs that are explicitly named like walls over other body structures
        // (shells, platforms, ruin pieces all receive the implicit "wall" tag as well).
        StructurePrefab? namedWall = candidates
            .Where(p => p.Identifier.ToString().IndexOf("wall", StringComparison.OrdinalIgnoreCase) >= 0)
            .OrderBy(p => p.Identifier.ToString(), StringComparer.Ordinal)
            .FirstOrDefault();
        if (namedWall != null)
        {
            BridgeLog.Warn(null, $"Preferred wall prefabs not found; using wall-tagged prefab '{namedWall.Identifier}'.");
            return namedWall;
        }

        StructurePrefab? fallback = candidates
            .OrderBy(p => p.Identifier.ToString(), StringComparer.Ordinal)
            .FirstOrDefault();
        if (fallback != null)
        {
            BridgeLog.Warn(null, $"No wall-named prefab found; using first wall-tagged resizable prefab '{fallback.Identifier}'.");
            return fallback;
        }

        string available = string.Join(", ", StructurePrefab.Prefabs
            .Where(HasWallTag)
            .Take(20)
            .Select(p => p.Identifier.ToString()));
        throw new BridgeExecutionException(
            BridgeErrorCodes.WallPrefabNotFound,
            "未找到带墙体 Tag 的有效 StructurePrefab。",
            "带 wall Tag 的候选项: " + available);
    }

    private static bool HasWallTag(StructurePrefab prefab)
    {
        return prefab.Tags.Any(t => t == "wall");
    }

    private static ItemPrefab ResolveJunctionBoxPrefab()
    {
        if (ItemPrefab.Prefabs.TryGet(JunctionBoxIdentifier, out ItemPrefab? prefab) && prefab != null)
        {
            return prefab;
        }

        string available = string.Join(", ", ItemPrefab.Prefabs
            .Where(p => p.Identifier.ToString().IndexOf("junction", StringComparison.OrdinalIgnoreCase) >= 0)
            .Take(20)
            .Select(p => p.Identifier.ToString()));
        throw new BridgeExecutionException(
            BridgeErrorCodes.JunctionBoxPrefabNotFound,
            "未找到 identifier 为 \"junctionbox\" 的原版 ItemPrefab。",
            "候选 ItemPrefab: " + available);
    }

    private static ItemPrefab ResolveWirePrefab()
    {
        if (ItemPrefab.Prefabs.TryGet(WireIdentifier, out ItemPrefab? prefab) && prefab != null)
        {
            bool hasWireComponentElement = prefab.ConfigElement.Elements()
                .Any(e => e.Name.LocalName.Equals("wire", StringComparison.OrdinalIgnoreCase));
            if (hasWireComponentElement)
            {
                return prefab;
            }

            throw new BridgeExecutionException(
                BridgeErrorCodes.WirePrefabNotFound,
                "identifier 为 \"wire\" 的 ItemPrefab 不包含 Wire 组件配置。");
        }

        string available = string.Join(", ", ItemPrefab.Prefabs
            .Where(p => p.Tags.Any(t => t == "wire" || t == "electricalwire"))
            .Take(20)
            .Select(p => p.Identifier.ToString()));
        throw new BridgeExecutionException(
            BridgeErrorCodes.WirePrefabNotFound,
            "未找到可用的原版 Wire ItemPrefab。",
            "候选 ItemPrefab: " + available);
    }
}
