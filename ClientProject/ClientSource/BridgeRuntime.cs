using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Threading;
using System.Threading.Tasks;
using Barotrauma;
using Barotrauma.Plugins;

namespace BaroAIBridge;

/// <summary>
/// Owns the network request queue and guarantees that every game-object operation
/// happens on the game's main thread (inside the <see cref="PluginOnPostUpdateDelegate"/> hook).
/// </summary>
internal sealed class BridgeRuntime
{
    private readonly ConcurrentQueue<PendingRequest> _queue = new ConcurrentQueue<PendingRequest>();
    private readonly EditorMvpExecutor _mvpExecutor = new EditorMvpExecutor();
    private readonly EditorBatchExecutor _batchExecutor = new EditorBatchExecutor();

    private ISimpleHookService? _hookService;
    private PluginOnPostUpdateDelegate? _postUpdateHandler;
    private volatile bool _running;
    private volatile bool _contentLoaded;

    public bool IsRunning => _running;

    public bool IsContentLoaded => _contentLoaded;

    /// <summary>
    /// Registers the main-loop hook. Must be called on the game's main thread.
    /// </summary>
    public void Start()
    {
        if (_running)
        {
            return;
        }

        _hookService = PluginServiceProvider.GetService<ISimpleHookService>();
        _postUpdateHandler = OnPostUpdate;
        _hookService.RegisterHook<PluginOnPostUpdateDelegate>(_postUpdateHandler);
        _running = true;

        BridgeLog.Info(null, "BridgeRuntime started; PluginOnPostUpdate hook registered.");
    }

    /// <summary>
    /// Called from the plugin's OnContentLoaded callback (main thread).
    /// </summary>
    public void NotifyContentLoaded()
    {
        _contentLoaded = true;
        BridgeLog.Info(null, "BridgeRuntime notified: content is loaded.");
    }

    /// <summary>
    /// Queues a validated command and returns a task that completes with the response.
    /// Safe to call from any thread; does not touch game objects.
    /// </summary>
    public Task<BridgeResponse> SubmitAsync(BridgeCommand command)
    {
        PendingRequest pending = new PendingRequest(command);
        if (!_running)
        {
            pending.Completion.TrySetResult(BridgeProtocol.Failure(
                command.RequestId, BridgeErrorCodes.InternalError, "插件正在卸载，无法处理请求。"));
            return pending.Completion.Task;
        }

        _queue.Enqueue(pending);
        BridgeLog.Info(command.RequestId, $"Request queued ({command.Kind}).");
        return pending.Completion.Task;
    }

    /// <summary>
    /// Stops accepting/executing requests, deregisters the hook and completes all pending requests.
    /// Must be called on the game's main thread.
    /// </summary>
    public void Shutdown()
    {
        if (!_running && _queue.IsEmpty)
        {
            return;
        }

        _running = false;

        if (_hookService != null && _postUpdateHandler != null)
        {
            try
            {
                _hookService.DeregisterHook(_postUpdateHandler);
                BridgeLog.Info(null, "BridgeRuntime stopped; PluginOnPostUpdate hook deregistered.");
            }
            catch (Exception ex)
            {
                BridgeLog.Error(null, "Failed to deregister the PluginOnPostUpdate hook.", ex);
            }
        }

        _hookService = null;
        _postUpdateHandler = null;

        while (_queue.TryDequeue(out PendingRequest? pending))
        {
            pending.TryCancel();
            pending.Completion.TrySetResult(BridgeProtocol.Failure(
                pending.Command.RequestId, BridgeErrorCodes.InternalError, "插件正在卸载，请求未执行。"));
        }
    }

    /// <summary>
    /// Main game loop callback. Executes at most one request per frame.
    /// </summary>
    private void OnPostUpdate(float deltaTime)
    {
        if (!_running)
        {
            return;
        }

        try
        {
            if (!_queue.TryDequeue(out PendingRequest? pending))
            {
                return;
            }

            Stopwatch stopwatch = Stopwatch.StartNew();
            string requestId = pending.Command.RequestId;
            BridgeResponse response;

            try
            {
                if (pending.IsCancelled)
                {
                    BridgeLog.Warn(requestId, "Request was cancelled before execution (client timed out).");
                    response = BridgeProtocol.Failure(requestId, BridgeErrorCodes.RequestTimeout, "请求已超时，未执行。");
                }
                else if (!_contentLoaded)
                {
                    BridgeLog.Warn(requestId, "Rejected request: content is not loaded yet.");
                    response = BridgeProtocol.Failure(requestId, BridgeErrorCodes.ContentNotReady, "游戏内容尚未加载完成。");
                }
                else
                {
                    BridgeLog.Info(requestId, $"Executing command '{pending.Command.Kind}' on the main thread.");
                    object result = ExecuteCommand(pending.Command);
                    response = BridgeProtocol.Success(requestId, result);
                    BridgeLog.Info(requestId, "Request executed successfully.");
                }
            }
            catch (BridgeExecutionException ex)
            {
                BridgeLog.Error(requestId,
                    $"Request failed: {ex.Code} - {ex.Message} (step={ex.Step ?? "-"}, entityId={ex.EntityId ?? "-"})", ex);
                response = BridgeProtocol.Failure(requestId, ex.Code, ex.Message, ex.Detail, ex.Step, ex.EntityId);
            }
            catch (Exception ex)
            {
                BridgeLog.Error(requestId, "Unhandled exception while executing the request.", ex);
                response = BridgeProtocol.Failure(
                    requestId,
                    BridgeErrorCodes.InternalError,
                    "执行请求时发生未处理异常。",
                    ex.ToString());
            }
            finally
            {
                stopwatch.Stop();
                BridgeLog.Info(requestId, $"Main-thread execution finished in {stopwatch.ElapsedMilliseconds} ms.");
            }

            pending.Completion.TrySetResult(response);
        }
        catch (Exception ex)
        {
            // Nothing may escape into the game's update loop.
            BridgeLog.Error(null, "Exception escaped the PostUpdate request handler.", ex);
        }
    }

    private object ExecuteCommand(BridgeCommand command)
    {
        switch (command.Kind)
        {
            case BridgeCommandKind.CreateLayout:
                if (command.CreateLayout == null)
                {
                    throw new BridgeExecutionException(BridgeErrorCodes.InternalError, "CreateLayout 命令缺少参数。");
                }

                return _mvpExecutor.Execute(command.CreateLayout);

            case BridgeCommandKind.ClearAll:
                return _batchExecutor.ExecuteClearAll(command.ClearAll ?? new ClearAllCommand());

            case BridgeCommandKind.BuildBatch:
                if (command.BuildBatch == null)
                {
                    throw new BridgeExecutionException(BridgeErrorCodes.InternalError, "BuildBatch 命令缺少参数。");
                }

                return _batchExecutor.ExecuteBuildBatch(command.BuildBatch);

            case BridgeCommandKind.GetSnapshot:
                return _batchExecutor.ExecuteSnapshot();

            default:
                throw new BridgeExecutionException(
                    BridgeErrorCodes.InternalError, $"未知命令类型：{command.Kind}。");
        }
    }

    private sealed class PendingRequest
    {
        private int _cancelled;

        public PendingRequest(BridgeCommand command)
        {
            Command = command;
            Completion = new TaskCompletionSource<BridgeResponse>(TaskCreationOptions.RunContinuationsAsynchronously);
        }

        public BridgeCommand Command { get; }

        public TaskCompletionSource<BridgeResponse> Completion { get; }

        public bool IsCancelled => Volatile.Read(ref _cancelled) != 0;

        public void TryCancel() => Interlocked.Exchange(ref _cancelled, 1);
    }
}
