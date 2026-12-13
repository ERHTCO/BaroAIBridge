using System;
using System.Collections.Generic;
using System.Text.Json;
using System.Text.Json.Serialization;
using Barotrauma;

namespace BaroAIBridge;

/// <summary>
/// Error codes used by the bridge protocol.
/// </summary>
internal static class BridgeErrorCodes
{
    // Protocol / transport level.
    public const string BadJson = "BAD_JSON";
    public const string BadProtocolVersion = "BAD_PROTOCOL_VERSION";
    public const string BadRequest = "BAD_REQUEST";
    public const string ServerStartFailed = "SERVER_START_FAILED";
    public const string RequestTooLarge = "REQUEST_TOO_LARGE";
    public const string RequestTimeout = "REQUEST_TIMEOUT";
    public const string ClientDisconnected = "CLIENT_DISCONNECTED";

    // Runtime / executor level.
    public const string InternalError = "INTERNAL_ERROR";
    public const string NotInSubEditor = "NOT_IN_SUBEDITOR";
    public const string WrongEditorMode = "WRONG_EDITOR_MODE";
    public const string SubmarineNotLoaded = "SUBMARINE_NOT_LOADED";
    public const string ContentNotReady = "CONTENT_NOT_READY";
    public const string WallPrefabNotFound = "WALL_PREFAB_NOT_FOUND";
    public const string JunctionBoxPrefabNotFound = "JUNCTIONBOX_PREFAB_NOT_FOUND";
    public const string WirePrefabNotFound = "WIRE_PREFAB_NOT_FOUND";
    public const string ConnectionNotFound = "CONNECTION_NOT_FOUND";
    public const string WireConnectFailed = "WIRE_CONNECT_FAILED";
    public const string PartialCreateFailed = "PARTIAL_CREATE_FAILED";

    // Phase 2A additions.
    public const string PrefabNotFound = "PREFAB_NOT_FOUND";
    public const string DuplicateId = "DUPLICATE_ID";
    public const string InvalidTarget = "INVALID_TARGET";
    public const string LinkFailed = "LINK_FAILED";
    public const string ClearFailed = "CLEAR_FAILED";
    public const string SnapshotFailed = "SNAPSHOT_FAILED";
    public const string InvalidComponentProperty = "INVALID_COMPONENT_PROPERTY";
}

/// <summary>
/// Thrown by the game executors to report a protocol error code to the caller.
/// </summary>
internal sealed class BridgeExecutionException : Exception
{
    public string Code { get; }

    public string? Detail { get; }

    /// <summary>Request step that failed, e.g. "items", "wires[2]", "gaps[0]".</summary>
    public string? Step { get; }

    /// <summary>Logical id of the entity the failure is about, when applicable.</summary>
    public string? EntityId { get; }

    public BridgeExecutionException(
        string code,
        string message,
        string? detail = null,
        Exception? innerException = null,
        string? step = null,
        string? entityId = null)
        : base(message, innerException)
    {
        Code = code;
        Detail = detail;
        Step = step;
        EntityId = entityId;
    }
}

/// <summary>Rectangle in submarine-layout coordinates (integer values are expected by the game).</summary>
internal readonly record struct WallRectangle(float X, float Y, float Width, float Height);

/// <summary>A point in submarine-layout coordinates.</summary>
internal readonly record struct Point2(float X, float Y);

// ---------------------------------------------------------------------------
// Phase 1 command
// ---------------------------------------------------------------------------

internal sealed class CreateLayoutCommand
{
    public required string RequestId { get; init; }

    public required WallRectangle WallRect { get; init; }

    public required Point2 JunctionBoxPosition { get; init; }

    public required string ConnectionName { get; init; }

    public required Point2 FreeEnd { get; init; }
}

// ---------------------------------------------------------------------------
// Phase 2A commands
// ---------------------------------------------------------------------------

internal enum BridgeCommandKind
{
    CreateLayout,
    ClearAll,
    BuildBatch,
    GetSnapshot,
}

internal sealed class BridgeCommand
{
    public required string RequestId { get; init; }

    public required BridgeCommandKind Kind { get; init; }

    public CreateLayoutCommand? CreateLayout { get; init; }

    public BuildBatchCommand? BuildBatch { get; init; }

    public ClearAllCommand? ClearAll { get; init; }
}

internal sealed class ClearAllCommand
{
    /// <summary>Null or empty means remove all entities (legacy behavior).</summary>
    public HashSet<string>? Layers { get; init; }
}

internal sealed class BuildBatchCommand
{
    public List<HullSpec> Hulls { get; } = new List<HullSpec>();

    public List<StructureSpec> Structures { get; } = new List<StructureSpec>();

    public List<GapSpec> Gaps { get; } = new List<GapSpec>();

    public List<ItemSpec> Items { get; } = new List<ItemSpec>();

    public List<WireSpec> Wires { get; } = new List<WireSpec>();

    public List<WaypointSpec> Waypoints { get; } = new List<WaypointSpec>();

    public int TotalEntityCount =>
        Hulls.Count + Structures.Count + Gaps.Count + Items.Count + Wires.Count + Waypoints.Count;
}

internal sealed class HullSpec
{
    public required string Id { get; init; }

    public required WallRectangle Rect { get; init; }

    public string? RoomName { get; init; }

    public string Layer { get; init; } = "AI_Core";
}

internal sealed class StructureSpec
{
    public required string Id { get; init; }

    public required string Prefab { get; init; }

    public required WallRectangle Rect { get; init; }

    public bool FlippedX { get; init; }

    public bool FlippedY { get; init; }

    public float Scale { get; init; } = 1.0f;

    public string Layer { get; init; } = "AI_Core";
}

internal sealed class GapSpec
{
    public required string Id { get; init; }

    public required WallRectangle Rect { get; init; }

    public bool IsHorizontal { get; init; }

    public string Layer { get; init; } = "AI_Core";
}

internal sealed class ItemSpec
{
    public required string Id { get; init; }

    public required string Prefab { get; init; }

    public required Point2 Position { get; init; }

    public float? Rotation { get; init; }

    public WallRectangle? Rect { get; init; }

    public bool FlippedX { get; init; }

    public bool FlippedY { get; init; }

    public float Scale { get; init; } = 1.0f;

    public List<string> LinkedTo { get; } = new List<string>();

    public Dictionary<string, JsonElement> ComponentProperties { get; } = new Dictionary<string, JsonElement>(StringComparer.Ordinal);

    public List<float>? TurretRotationLimits { get; init; }

    public string Layer { get; init; } = "AI_Core";
}

internal sealed class WireEndpointSpec
{
    public required string ItemId { get; init; }

    public required string ConnectionName { get; init; }
}

internal sealed class WireSpec
{
    public required string Id { get; init; }

    public required string Prefab { get; init; }

    public required WireEndpointSpec From { get; init; }

    public required WireEndpointSpec To { get; init; }

    public List<Point2> Nodes { get; } = new List<Point2>();

    public string Layer { get; init; } = "AI_Core";
}

internal sealed class WaypointSpec
{
    public required string Id { get; init; }

    public required Point2 Position { get; init; }

    public required string SpawnType { get; init; }

    public string? DoorId { get; init; }

    public string? LadderItemId { get; init; }

    public List<List<string>> Connections { get; } = new List<List<string>>();

    public string Layer { get; init; } = "AI_Core";
}

// ---------------------------------------------------------------------------
// Parse result / responses
// ---------------------------------------------------------------------------

internal sealed class BridgeRequestParseResult
{
    public BridgeCommand? Command { get; init; }

    public BridgeError? Error { get; init; }

    public string? ErrorRequestId { get; init; }

    public bool Success => Command != null;
}

internal sealed class BridgeResponse
{
    public int ProtocolVersion { get; set; } = BridgeProtocol.ProtocolVersion;

    public string? RequestId { get; set; }

    public bool Ok { get; set; }

    /// <summary>Serialized using its runtime type (strongly typed result DTO).</summary>
    public object? Result { get; set; }

    public BridgeError? Error { get; set; }
}

internal sealed class BridgeError
{
    public string Code { get; set; } = string.Empty;

    public string Message { get; set; } = string.Empty;

    public string? Detail { get; set; }

    public string? Step { get; set; }

    public string? EntityId { get; set; }
}

internal sealed class MvpCreateLayoutResult
{
    public bool WallCreated { get; set; }

    public bool JunctionBoxCreated { get; set; }

    public bool WireCreated { get; set; }

    /// <summary>Phase 1: exactly one end of the wire is connected.</summary>
    public int ConnectedEndCount { get; set; } = 1;

    public WireConnectionResult? WireConnection { get; set; }
}

internal sealed class WireConnectionResult
{
    public string ItemIdentifier { get; set; } = "junctionbox";

    public string ConnectionName { get; set; } = "power";

    public bool Connected { get; set; }

    public string OtherEnd { get; set; } = "free";
}

// ---------------------------------------------------------------------------
// Phase 2A result DTOs
// ---------------------------------------------------------------------------

internal sealed class EntityCounts
{
    public int Hulls { get; set; }

    public int Structures { get; set; }

    public int Gaps { get; set; }

    public int Items { get; set; }

    public int Wires { get; set; }

    public int Waypoints { get; set; }
}

internal sealed class ClearAllResult
{
    public EntityCounts Removed { get; set; } = new EntityCounts();

    public EntityCounts Remaining { get; set; } = new EntityCounts();

    public List<string>? LayerFilter { get; set; }
}

internal sealed class WireConnectionCheck
{
    public string Id { get; set; } = string.Empty;

    public string From { get; set; } = string.Empty;

    public string To { get; set; } = string.Empty;

    public bool Connected { get; set; }

    public int ConnectedEndCount { get; set; }
}

internal sealed class BatchBuildResult
{
    public EntityCounts Created { get; set; } = new EntityCounts();

    public List<WireConnectionCheck> Wires { get; set; } = new List<WireConnectionCheck>();

    public int WaypointConnectedComponents { get; set; }

    public float TotalHullArea { get; set; }
}

internal sealed class HullReport
{
    public ushort Id { get; set; }

    public string RoomName { get; set; } = string.Empty;

    public float Area { get; set; }

    public bool IsBallast { get; set; }

    public bool IsWetRoom { get; set; }
}

internal sealed class HullsReport
{
    public int Count { get; set; }

    public float TotalArea { get; set; }

    public float BallastArea { get; set; }

    public float BallastAreaRatio { get; set; }

    public List<HullReport> Items { get; set; } = new List<HullReport>();
}

internal sealed class ConnectionPanelReport
{
    public ushort ItemId { get; set; }

    public string Identifier { get; set; } = string.Empty;

    public int Connections { get; set; }

    public int UsedWires { get; set; }

    public int MaxWires { get; set; }

    public bool OverLimit { get; set; }
}

internal sealed class WiresReport
{
    public int Total { get; set; }

    public int DualEnded { get; set; }
}

internal sealed class WaypointGraphReport
{
    public int Count { get; set; }

    public int ComponentCount { get; set; }

    public int LargestComponent { get; set; }

    public List<ushort> IsolatedWaypoints { get; set; } = new List<ushort>();
}

internal sealed class SnapshotResult
{
    public HullsReport Hulls { get; set; } = new HullsReport();

    public EntityCounts Counts { get; set; } = new EntityCounts();

    public Dictionary<string, EntityCounts> Layers { get; set; } = new Dictionary<string, EntityCounts>(StringComparer.Ordinal);

    public List<LayerEntityReport> LayerEntities { get; set; } = new List<LayerEntityReport>();

    public List<ConnectionPanelReport> ConnectionPanels { get; set; } = new List<ConnectionPanelReport>();

    public WiresReport Wires { get; set; } = new WiresReport();

    public WaypointGraphReport WaypointGraph { get; set; } = new WaypointGraphReport();
}

internal sealed class RectReport
{
    public int X { get; set; }

    public int Y { get; set; }

    public int Width { get; set; }

    public int Height { get; set; }
}

internal sealed class LayerEntityReport
{
    public string Id { get; set; } = string.Empty;

    public string Kind { get; set; } = string.Empty;

    public string Layer { get; set; } = string.Empty;

    public string? Prefab { get; set; }

    public string? RoomName { get; set; }

    public RectReport? Rect { get; set; }

    public bool? FlippedX { get; set; }

    public bool? FlippedY { get; set; }

    public float? Rotation { get; set; }

    public float? TurretBaseRotation { get; set; }

    public List<float>? TurretRotationLimits { get; set; }
}

/// <summary>
/// JSON protocol: parses/validates requests and serializes responses.
/// This class never touches game objects.
/// </summary>
internal static class BridgeProtocol
{
    public const int ProtocolVersion = 1;
    public const string CommandCreateLayout = "mvp.create_layout";
    public const string CommandClearAll = "editor.clear_all";
    public const string CommandBuildBatch = "editor.build_batch";
    public const string CommandGetSnapshot = "editor.get_snapshot";
    // Phase 4 whole-official-submarine roundtrips need a larger batch payload
    // than the original MVP limit. Normal generated-sub payloads stay far below
    // this; the limit only guards unbounded input.
    public const int MaxRequestBytes = 512 * 1024;

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        WriteIndented = false,
    };

    public static BridgeRequestParseResult ParseRequest(string json)
    {
        if (string.IsNullOrWhiteSpace(json))
        {
            return Error(null, BridgeErrorCodes.BadJson, "请求内容为空。");
        }

        RequestEnvelopeDto? envelope;
        try
        {
            envelope = JsonSerializer.Deserialize<RequestEnvelopeDto>(json, JsonOptions);
        }
        catch (JsonException ex)
        {
            BridgeLog.Warn(null, "Failed to parse request JSON: " + ex.Message);
            return Error(TryExtractRequestId(json), BridgeErrorCodes.BadJson, "请求不是合法的 JSON。", ex.Message);
        }

        if (envelope == null)
        {
            return Error(TryExtractRequestId(json), BridgeErrorCodes.BadJson, "请求不是合法的 JSON 对象。");
        }

        string? requestId = string.IsNullOrWhiteSpace(envelope.RequestId) ? null : envelope.RequestId;
        if (requestId == null)
        {
            return Error(null, BridgeErrorCodes.BadRequest, "缺少必需的 requestId 字段。");
        }

        if (envelope.ProtocolVersion == null)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "缺少必需的 protocolVersion 字段。");
        }

        if (envelope.ProtocolVersion.Value != ProtocolVersion)
        {
            return Error(requestId, BridgeErrorCodes.BadProtocolVersion,
                $"不支持的协议版本：{envelope.ProtocolVersion.Value}，当前只支持 {ProtocolVersion}。");
        }

        string command = envelope.Command ?? string.Empty;
        switch (command)
        {
            case CommandCreateLayout:
                return ParseCreateLayout(envelope.Payload, requestId);

            case CommandClearAll:
                return ParseClearAll(envelope.Payload, requestId);

            case CommandGetSnapshot:
                if (!PayloadIsMissingOrObject(envelope.Payload, out BridgeError? snapshotError))
                {
                    return Error(requestId, snapshotError!.Code, snapshotError.Message, snapshotError.Detail);
                }

                return new BridgeRequestParseResult
                {
                    Command = new BridgeCommand { RequestId = requestId, Kind = BridgeCommandKind.GetSnapshot },
                };

            case CommandBuildBatch:
                return ParseBuildBatch(envelope.Payload, requestId);

            default:
                string commandText = string.IsNullOrWhiteSpace(command) ? "(空)" : command;
                return Error(requestId, BridgeErrorCodes.BadRequest,
                    $"不支持的命令：{commandText}，支持：{CommandCreateLayout} / {CommandClearAll} / {CommandBuildBatch} / {CommandGetSnapshot}。");
        }
    }

    private static BridgeRequestParseResult ParseCreateLayout(JsonElement payload, string requestId)
    {
        if (payload.ValueKind == JsonValueKind.Undefined || payload.ValueKind == JsonValueKind.Null)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "缺少必需的 payload 字段。");
        }

        MvpCreateLayoutPayloadDto? dto;
        try
        {
            dto = payload.Deserialize<MvpCreateLayoutPayloadDto>(JsonOptions);
        }
        catch (JsonException ex)
        {
            return Error(requestId, BridgeErrorCodes.BadJson, "payload 不是合法的 JSON 对象。", ex.Message);
        }

        if (dto == null)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "缺少必需的 payload 字段。");
        }

        WallRectDto? wallRect = dto.WallRect;
        if (wallRect == null)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "缺少必需的 payload.wallRect 字段。");
        }

        if (!TryGetFinite(wallRect.X, out float wallX) ||
            !TryGetFinite(wallRect.Y, out float wallY) ||
            !TryGetFinite(wallRect.Width, out float wallWidth) ||
            !TryGetFinite(wallRect.Height, out float wallHeight))
        {
            return Error(requestId, BridgeErrorCodes.BadRequest,
                "payload.wallRect 必须包含四个有效的数值字段：x、y、width、height。");
        }

        if (wallWidth <= 0 || wallHeight <= 0)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "payload.wallRect 的 width 和 height 必须大于 0。");
        }

        PointDto? junctionBoxPosition = dto.JunctionBoxPosition;
        if (junctionBoxPosition == null ||
            !TryGetFinite(junctionBoxPosition.X, out float junctionBoxX) ||
            !TryGetFinite(junctionBoxPosition.Y, out float junctionBoxY))
        {
            return Error(requestId, BridgeErrorCodes.BadRequest,
                "payload.junctionBoxPosition 必须包含两个有效的数值字段：x、y。");
        }

        WireDto? wire = dto.Wire;
        if (wire == null)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "缺少必需的 payload.wire 字段。");
        }

        if (string.IsNullOrWhiteSpace(wire.ConnectionName))
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "payload.wire.connectionName 不能为空。");
        }

        PointDto? freeEnd = wire.FreeEnd;
        if (freeEnd == null ||
            !TryGetFinite(freeEnd.X, out float freeEndX) ||
            !TryGetFinite(freeEnd.Y, out float freeEndY))
        {
            return Error(requestId, BridgeErrorCodes.BadRequest,
                "payload.wire.freeEnd 必须包含两个有效的数值字段：x、y。");
        }

        return new BridgeRequestParseResult
        {
            Command = new BridgeCommand
            {
                RequestId = requestId,
                Kind = BridgeCommandKind.CreateLayout,
                CreateLayout = new CreateLayoutCommand
                {
                    RequestId = requestId,
                    WallRect = new WallRectangle(wallX, wallY, wallWidth, wallHeight),
                    JunctionBoxPosition = new Point2(junctionBoxX, junctionBoxY),
                    ConnectionName = wire.ConnectionName,
                    FreeEnd = new Point2(freeEndX, freeEndY),
                },
            },
        };
    }

    private static BridgeRequestParseResult ParseBuildBatch(JsonElement payload, string requestId)
    {
        if (payload.ValueKind == JsonValueKind.Undefined || payload.ValueKind == JsonValueKind.Null)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "缺少必需的 payload 字段。");
        }

        BatchPayloadDto? dto;
        try
        {
            dto = payload.Deserialize<BatchPayloadDto>(JsonOptions);
        }
        catch (JsonException ex)
        {
            return Error(requestId, BridgeErrorCodes.BadJson, "payload 不是合法的 JSON 对象。", ex.Message);
        }

        if (dto == null)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "payload 不是合法的 JSON 对象。");
        }

        BuildBatchCommand command = new BuildBatchCommand();
        HashSet<string> ids = new HashSet<string>(StringComparer.Ordinal);
        string? fieldError = null;

        if (dto.Hulls != null)
        {
            for (int i = 0; i < dto.Hulls.Count; i++)
            {
                HullDto? hull = dto.Hulls[i];
                if (hull == null) { fieldError = $"payload.hulls[{i}] 为空。"; break; }
                if (!TryRequireId(hull.Id, $"payload.hulls[{i}].id", ids, out string? id, out fieldError)) { break; }
                if (!TryRequireRect(hull.Rect, $"payload.hulls[{i}].rect", out WallRectangle rect, out fieldError)) { break; }
                command.Hulls.Add(new HullSpec
                {
                    Id = id!,
                    Rect = rect,
                    RoomName = string.IsNullOrWhiteSpace(hull.RoomName) ? null : hull.RoomName,
                    Layer = NormalizeLayer(hull.Layer),
                });
            }
        }

        if (fieldError == null && dto.Structures != null)
        {
            for (int i = 0; i < dto.Structures.Count; i++)
            {
                StructureDto? structure = dto.Structures[i];
                if (structure == null) { fieldError = $"payload.structures[{i}] 为空。"; break; }
                if (!TryRequireId(structure.Id, $"payload.structures[{i}].id", ids, out string? id, out fieldError)) { break; }
                if (string.IsNullOrWhiteSpace(structure.Prefab))
                {
                    fieldError = $"payload.structures[{i}].prefab 不能为空。";
                    break;
                }

                if (!TryRequireRect(structure.Rect, $"payload.structures[{i}].rect", out WallRectangle rect, out fieldError)) { break; }
                float structureScale = structure.Scale.GetValueOrDefault(1.0f);
                if (!float.IsFinite(structureScale) || structureScale <= 0f)
                {
                    fieldError = $"payload.structures[{i}].scale 必须是正数。";
                    break;
                }
                command.Structures.Add(new StructureSpec
                {
                    Id = id!,
                    Prefab = structure.Prefab,
                    Rect = rect,
                    FlippedX = structure.FlippedX.GetValueOrDefault(),
                    FlippedY = structure.FlippedY.GetValueOrDefault(),
                    Scale = structureScale,
                    Layer = NormalizeLayer(structure.Layer),
                });
            }
        }

        if (fieldError == null && dto.Gaps != null)
        {
            for (int i = 0; i < dto.Gaps.Count; i++)
            {
                GapDto? gap = dto.Gaps[i];
                if (gap == null) { fieldError = $"payload.gaps[{i}] 为空。"; break; }
                if (!TryRequireId(gap.Id, $"payload.gaps[{i}].id", ids, out string? id, out fieldError)) { break; }
                if (gap.IsHorizontal == null)
                {
                    fieldError = $"payload.gaps[{i}].isHorizontal 缺失。";
                    break;
                }

                if (!TryRequireRect(gap.Rect, $"payload.gaps[{i}].rect", out WallRectangle rect, out fieldError)) { break; }
                command.Gaps.Add(new GapSpec
                {
                    Id = id!,
                    Rect = rect,
                    IsHorizontal = gap.IsHorizontal.Value,
                    Layer = NormalizeLayer(gap.Layer),
                });
            }
        }

        if (fieldError == null && dto.Items != null)
        {
            for (int i = 0; i < dto.Items.Count; i++)
            {
                ItemDto? item = dto.Items[i];
                if (item == null) { fieldError = $"payload.items[{i}] 为空。"; break; }
                if (!TryRequireId(item.Id, $"payload.items[{i}].id", ids, out string? id, out fieldError)) { break; }
                if (string.IsNullOrWhiteSpace(item.Prefab))
                {
                    fieldError = $"payload.items[{i}].prefab 不能为空。";
                    break;
                }

                if (!TryRequirePoint(item.Position, $"payload.items[{i}].position", out Point2 position, out fieldError)) { break; }
                float itemScale = item.Scale.GetValueOrDefault(1.0f);
                if (!float.IsFinite(itemScale) || itemScale <= 0f)
                {
                    fieldError = $"payload.items[{i}].scale 必须是正数。";
                    break;
                }
                WallRectangle? itemRect = null;
                if (item.Rect != null)
                {
                    if (!TryRequireRect(item.Rect, $"payload.items[{i}].rect", out WallRectangle parsedItemRect, out fieldError))
                    {
                        break;
                    }
                    itemRect = parsedItemRect;
                }
                ItemSpec spec = new ItemSpec
                {
                    Id = id!,
                    Prefab = item.Prefab,
                    Position = position,
                    Rotation = item.Rotation,
                    Rect = itemRect,
                    FlippedX = item.FlippedX.GetValueOrDefault(),
                    FlippedY = item.FlippedY.GetValueOrDefault(),
                    Scale = itemScale,
                    Layer = NormalizeLayer(item.Layer),
                    TurretRotationLimits = item.TurretRotationLimits,
                };
                if (item.ComponentProperties != null)
                {
                    foreach (KeyValuePair<string, JsonElement> property in item.ComponentProperties)
                    {
                        string key = property.Key;
                        if (string.IsNullOrWhiteSpace(key) || key.LastIndexOf('.') <= 0 ||
                            key.LastIndexOf('.') >= key.Length - 1)
                        {
                            fieldError = $"payload.items[{i}].componentProperties 包含非法属性键：{key}";
                            break;
                        }

                        if (property.Value.ValueKind == JsonValueKind.Undefined ||
                            property.Value.ValueKind == JsonValueKind.Null)
                        {
                            fieldError = $"payload.items[{i}].componentProperties.{key} 不能为空。";
                            break;
                        }

                        spec.ComponentProperties[key] = property.Value.Clone();
                    }

                    if (fieldError != null) { break; }
                }
                if (item.LinkedTo != null)
                {
                    foreach (string? linkedId in item.LinkedTo)
                    {
                        if (string.IsNullOrWhiteSpace(linkedId))
                        {
                            fieldError = $"payload.items[{i}].linkedTo 包含空 id。";
                            break;
                        }

                        spec.LinkedTo.Add(linkedId!);
                    }

                    if (fieldError != null) { break; }
                }

                command.Items.Add(spec);
            }
        }

        if (fieldError == null && dto.Wires != null)
        {
            for (int i = 0; i < dto.Wires.Count; i++)
            {
                WireSpecDto? wire = dto.Wires[i];
                if (wire == null) { fieldError = $"payload.wires[{i}] 为空。"; break; }
                if (!TryRequireId(wire.Id, $"payload.wires[{i}].id", ids, out string? id, out fieldError)) { break; }
                if (!TryRequireEndpoint(wire.From, $"payload.wires[{i}].from", out WireEndpointSpec from, out fieldError)) { break; }
                if (!TryRequireEndpoint(wire.To, $"payload.wires[{i}].to", out WireEndpointSpec to, out fieldError)) { break; }
                if (wire.Nodes != null && wire.Nodes.Count < 2)
                {
                    fieldError = $"payload.wires[{i}].nodes 至少需要 2 个局部坐标点。";
                    break;
                }

                WireSpec spec = new WireSpec
                {
                    Id = id!,
                    Prefab = string.IsNullOrWhiteSpace(wire.Prefab) ? "wire" : wire.Prefab,
                    From = from,
                    To = to,
                    Layer = NormalizeLayer(wire.Layer),
                };
                if (wire.Nodes != null)
                {
                    for (int n = 0; n < wire.Nodes.Count; n++)
                    {
                        if (!TryRequirePoint(wire.Nodes[n], $"payload.wires[{i}].nodes[{n}]", out Point2 node, out fieldError)) { break; }
                        spec.Nodes.Add(node);
                    }

                    if (fieldError != null) { break; }
                }

                command.Wires.Add(spec);
            }
        }

        if (fieldError == null && dto.Waypoints != null)
        {
            for (int i = 0; i < dto.Waypoints.Count; i++)
            {
                WaypointDto? waypoint = dto.Waypoints[i];
                if (waypoint == null) { fieldError = $"payload.waypoints[{i}] 为空。"; break; }
                if (!TryRequireId(waypoint.Id, $"payload.waypoints[{i}].id", ids, out string? id, out fieldError)) { break; }
                if (!TryRequirePoint(waypoint.Position, $"payload.waypoints[{i}].position", out Point2 position, out fieldError)) { break; }

                string spawnType = string.IsNullOrWhiteSpace(waypoint.SpawnType) ? "Path" : waypoint.SpawnType!;
                if (!Enum.TryParse<SpawnType>(spawnType, ignoreCase: true, out _))
                {
                    fieldError = $"payload.waypoints[{i}].spawnType 非法：{spawnType}。";
                    break;
                }

                WaypointSpec spec = new WaypointSpec
                {
                    Id = id!,
                    Position = position,
                    SpawnType = spawnType,
                    DoorId = string.IsNullOrWhiteSpace(waypoint.DoorId) ? null : waypoint.DoorId,
                    LadderItemId = string.IsNullOrWhiteSpace(waypoint.LadderItemId) ? null : waypoint.LadderItemId,
                    Layer = NormalizeLayer(waypoint.Layer),
                };
                if (waypoint.Connections != null)
                {
                    for (int c = 0; c < waypoint.Connections.Count; c++)
                    {
                        List<string>? pair = waypoint.Connections[c];
                        if (pair == null || pair.Count != 2 ||
                            string.IsNullOrWhiteSpace(pair[0]) || string.IsNullOrWhiteSpace(pair[1]))
                        {
                            fieldError = $"payload.waypoints[{i}].connections[{c}] 必须是非空的两元素字符串数组。";
                            break;
                        }

                        spec.Connections.Add(new List<string> { pair[0], pair[1] });
                    }

                    if (fieldError != null) { break; }
                }

                command.Waypoints.Add(spec);
            }
        }

        if (fieldError != null)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, fieldError);
        }

        if (command.TotalEntityCount == 0)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest, "payload 中没有任何要创建的实体。");
        }

        return new BridgeRequestParseResult
        {
            Command = new BridgeCommand
            {
                RequestId = requestId,
                Kind = BridgeCommandKind.BuildBatch,
                BuildBatch = command,
            },
        };
    }

    private static BridgeRequestParseResult ParseClearAll(JsonElement payload, string requestId)
    {
        if (payload.ValueKind == JsonValueKind.Undefined || payload.ValueKind == JsonValueKind.Null)
        {
            return new BridgeRequestParseResult
            {
                Command = new BridgeCommand
                {
                    RequestId = requestId,
                    Kind = BridgeCommandKind.ClearAll,
                    ClearAll = new ClearAllCommand(),
                },
            };
        }

        if (payload.ValueKind != JsonValueKind.Object)
        {
            return Error(requestId, BridgeErrorCodes.BadRequest,
                "editor.clear_all payload 必须是 JSON 对象（或省略）。");
        }

        ClearAllPayloadDto? dto;
        try
        {
            dto = payload.Deserialize<ClearAllPayloadDto>(JsonOptions);
        }
        catch (JsonException ex)
        {
            return Error(requestId, BridgeErrorCodes.BadJson,
                "editor.clear_all payload 不是合法 JSON 对象。", ex.Message);
        }

        HashSet<string>? layers = null;
        if (dto?.Layers != null && dto.Layers.Count > 0)
        {
            layers = new HashSet<string>(StringComparer.Ordinal);
            for (int i = 0; i < dto.Layers.Count; i++)
            {
                string? raw = dto.Layers[i];
                if (string.IsNullOrWhiteSpace(raw))
                {
                    return Error(requestId, BridgeErrorCodes.BadRequest,
                        $"payload.layers[{i}] 不能为空。");
                }

                layers.Add(raw.Trim());
            }
        }

        return new BridgeRequestParseResult
        {
            Command = new BridgeCommand
            {
                RequestId = requestId,
                Kind = BridgeCommandKind.ClearAll,
                ClearAll = new ClearAllCommand { Layers = layers },
            },
        };
    }

    private static string NormalizeLayer(string? value)
    {
        return string.IsNullOrWhiteSpace(value) ? "AI_Core" : value.Trim();
    }

    private static bool PayloadIsMissingOrObject(JsonElement payload, out BridgeError? error)
    {
        error = null;
        if (payload.ValueKind == JsonValueKind.Undefined ||
            payload.ValueKind == JsonValueKind.Null ||
            payload.ValueKind == JsonValueKind.Object)
        {
            return true;
        }

        error = new BridgeError
        {
            Code = BridgeErrorCodes.BadRequest,
            Message = "该命令的 payload 必须是 JSON 对象（或省略）。",
        };
        return false;
    }

    private static bool TryRequireId(
        string? value,
        string path,
        HashSet<string> ids,
        out string? id,
        out string? error)
    {
        id = null;
        error = null;
        if (string.IsNullOrWhiteSpace(value))
        {
            error = $"{path} 缺失或为空。";
            return false;
        }

        if (!ids.Add(value!))
        {
            error = $"{path} 重复：{value}";
            return false;
        }

        id = value;
        return true;
    }

    private static bool TryRequireRect(RectDto? dto, string path, out WallRectangle rect, out string? error)
    {
        rect = default;
        error = null;
        if (dto == null ||
            !TryGetFinite(dto.X, out float x) ||
            !TryGetFinite(dto.Y, out float y) ||
            !TryGetFinite(dto.Width, out float width) ||
            !TryGetFinite(dto.Height, out float height))
        {
            error = $"{path} 必须包含四个有效数值字段：x、y、width、height。";
            return false;
        }

        if (width <= 0 || height <= 0)
        {
            error = $"{path} 的 width 和 height 必须大于 0。";
            return false;
        }

        rect = new WallRectangle(x, y, width, height);
        return true;
    }

    private static bool TryRequirePoint(PointDto? dto, string path, out Point2 point, out string? error)
    {
        point = default;
        error = null;
        if (dto == null ||
            !TryGetFinite(dto.X, out float x) ||
            !TryGetFinite(dto.Y, out float y))
        {
            error = $"{path} 必须包含两个有效数值字段：x、y。";
            return false;
        }

        point = new Point2(x, y);
        return true;
    }

    private static bool TryRequireEndpoint(
        WireEndpointDto? dto,
        string path,
        out WireEndpointSpec endpoint,
        out string? error)
    {
        endpoint = null!;
        error = null;
        if (dto == null || string.IsNullOrWhiteSpace(dto.ItemId) || string.IsNullOrWhiteSpace(dto.ConnectionName))
        {
            error = $"{path} 必须包含非空的 itemId 和 connectionName。";
            return false;
        }

        endpoint = new WireEndpointSpec
        {
            ItemId = dto.ItemId,
            ConnectionName = dto.ConnectionName,
        };
        return true;
    }

    private static bool TryGetFinite(float? value, out float result)
    {
        if (value.HasValue && float.IsFinite(value.Value))
        {
            result = value.Value;
            return true;
        }

        result = 0f;
        return false;
    }

    private static string? TryExtractRequestId(string json)
    {
        try
        {
            using JsonDocument document = JsonDocument.Parse(json);
            if (document.RootElement.ValueKind != JsonValueKind.Object)
            {
                return null;
            }

            if (document.RootElement.TryGetProperty("requestId", out JsonElement requestId) &&
                requestId.ValueKind == JsonValueKind.String)
            {
                return requestId.GetString();
            }

            if (document.RootElement.TryGetProperty("RequestId", out JsonElement pascalRequestId) &&
                pascalRequestId.ValueKind == JsonValueKind.String)
            {
                return pascalRequestId.GetString();
            }
        }
        catch (JsonException)
        {
            // Not valid JSON at all: no requestId can be preserved.
        }

        return null;
    }

    public static string SerializeResponse(BridgeResponse response)
    {
        return JsonSerializer.Serialize(response, JsonOptions);
    }

    public static BridgeResponse Success(string requestId, object result)
    {
        return new BridgeResponse
        {
            ProtocolVersion = ProtocolVersion,
            RequestId = requestId,
            Ok = true,
            Result = result,
        };
    }

    public static BridgeResponse Failure(
        string? requestId,
        string code,
        string message,
        string? detail = null,
        string? step = null,
        string? entityId = null)
    {
        return new BridgeResponse
        {
            ProtocolVersion = ProtocolVersion,
            RequestId = requestId,
            Ok = false,
            Error = new BridgeError
            {
                Code = code,
                Message = message,
                Detail = detail,
                Step = step,
                EntityId = entityId,
            },
        };
    }

    private static BridgeRequestParseResult Error(
        string? requestId,
        string code,
        string message,
        string? detail = null,
        string? step = null,
        string? entityId = null)
    {
        return new BridgeRequestParseResult
        {
            Error = new BridgeError
            {
                Code = code,
                Message = message,
                Detail = detail,
                Step = step,
                EntityId = entityId,
            },
            ErrorRequestId = requestId,
        };
    }

    // -----------------------------------------------------------------------
    // Raw request DTOs (only used by the protocol layer)
    // -----------------------------------------------------------------------

    private sealed class RequestEnvelopeDto
    {
        public int? ProtocolVersion { get; set; }

        public string? RequestId { get; set; }

        public string? Command { get; set; }

        public JsonElement Payload { get; set; }
    }

    private sealed class MvpCreateLayoutPayloadDto
    {
        public WallRectDto? WallRect { get; set; }

        public PointDto? JunctionBoxPosition { get; set; }

        public WireDto? Wire { get; set; }
    }

    private sealed class WallRectDto
    {
        public float? X { get; set; }

        public float? Y { get; set; }

        public float? Width { get; set; }

        public float? Height { get; set; }
    }

    private sealed class PointDto
    {
        public float? X { get; set; }

        public float? Y { get; set; }
    }

    private sealed class WireDto
    {
        public string? ConnectionName { get; set; }

        public PointDto? FreeEnd { get; set; }
    }

    private sealed class BatchPayloadDto
    {
        public List<HullDto>? Hulls { get; set; }

        public List<StructureDto>? Structures { get; set; }

        public List<GapDto>? Gaps { get; set; }

        public List<ItemDto>? Items { get; set; }

        public List<WireSpecDto>? Wires { get; set; }

        public List<WaypointDto>? Waypoints { get; set; }
    }

    private sealed class ClearAllPayloadDto
    {
        public List<string?>? Layers { get; set; }
    }

    private sealed class HullDto
    {
        public string? Id { get; set; }

        public RectDto? Rect { get; set; }

        public string? RoomName { get; set; }

        public string? Layer { get; set; }
    }

    private sealed class RectDto
    {
        public float? X { get; set; }

        public float? Y { get; set; }

        public float? Width { get; set; }

        public float? Height { get; set; }
    }

    private sealed class StructureDto
    {
        public string? Id { get; set; }

        public string? Prefab { get; set; }

        public RectDto? Rect { get; set; }

        public bool? FlippedX { get; set; }

        public bool? FlippedY { get; set; }

        public float? Scale { get; set; }

        public string? Layer { get; set; }
    }

    private sealed class GapDto
    {
        public string? Id { get; set; }

        public RectDto? Rect { get; set; }

        public bool? IsHorizontal { get; set; }

        public string? Layer { get; set; }
    }

    private sealed class ItemDto
    {
        public string? Id { get; set; }

        public string? Prefab { get; set; }

        public PointDto? Position { get; set; }

        public float? Rotation { get; set; }

        public RectDto? Rect { get; set; }

        public bool? FlippedX { get; set; }

        public bool? FlippedY { get; set; }

        public float? Scale { get; set; }

        public List<string?>? LinkedTo { get; set; }

        public Dictionary<string, JsonElement>? ComponentProperties { get; set; }

        public List<float>? TurretRotationLimits { get; set; }

        public string? Layer { get; set; }
    }

    private sealed class WireEndpointDto
    {
        public string? ItemId { get; set; }

        public string? ConnectionName { get; set; }
    }

    private sealed class WireSpecDto
    {
        public string? Id { get; set; }

        public string? Prefab { get; set; }

        public WireEndpointDto? From { get; set; }

        public WireEndpointDto? To { get; set; }

        public List<PointDto>? Nodes { get; set; }

        public string? Layer { get; set; }
    }

    private sealed class WaypointDto
    {
        public string? Id { get; set; }

        public PointDto? Position { get; set; }

        public string? SpawnType { get; set; }

        public string? DoorId { get; set; }

        public string? LadderItemId { get; set; }

        public List<List<string>?>? Connections { get; set; }

        public string? Layer { get; set; }
    }
}
