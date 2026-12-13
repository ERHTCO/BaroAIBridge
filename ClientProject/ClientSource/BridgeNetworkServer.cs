using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace BaroAIBridge;

/// <summary>
/// Local TCP server (127.0.0.1:47621, JSON Lines).
/// This class only receives, parses and forwards requests: it must never touch
/// any Barotrauma game object. Game work is performed by <see cref="BridgeRuntime"/>
/// on the game's main thread.
/// </summary>
internal sealed class BridgeNetworkServer
{
    public const int Port = 47621;
    private const int RequestTimeoutSeconds = 10;
    private const int ReadTimeoutSeconds = 10;
    private static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false, throwOnInvalidBytes: true);

    private readonly BridgeRuntime _runtime;
    private TcpListener? _listener;
    private Thread? _acceptThread;
    private CancellationTokenSource? _cancellation;
    private volatile bool _running;

    public BridgeNetworkServer(BridgeRuntime runtime)
    {
        _runtime = runtime;
    }

    public bool IsRunning => _running;

    /// <summary>
    /// Binds 127.0.0.1:47621 and starts the background accept thread.
    /// Never binds 0.0.0.0.
    /// </summary>
    public void Start()
    {
        if (_running)
        {
            return;
        }

        try
        {
            _listener = new TcpListener(IPAddress.Loopback, Port);
            _listener.Start();
        }
        catch (Exception ex)
        {
            _listener = null;
            BridgeLog.Error(null, $"SERVER_START_FAILED: could not bind 127.0.0.1:{Port}.", ex);
            throw new InvalidOperationException($"SERVER_START_FAILED: could not bind 127.0.0.1:{Port}.", ex);
        }

        _cancellation = new CancellationTokenSource();
        _running = true;
        _acceptThread = new Thread(AcceptLoop)
        {
            IsBackground = true,
            Name = "BaroAIBridge.TcpListener",
        };
        _acceptThread.Start();
        BridgeLog.Info(null, $"TCP server listening on 127.0.0.1:{Port} (JSON Lines).");
    }

    /// <summary>
    /// Closes the listener and stops the background threads.
    /// </summary>
    public void Stop()
    {
        if (!_running && _listener == null)
        {
            return;
        }

        _running = false;
        try
        {
            _cancellation?.Cancel();
        }
        catch (Exception ex)
        {
            BridgeLog.Error(null, "Error while cancelling network operations.", ex);
        }

        try
        {
            _listener?.Stop();
        }
        catch (Exception ex)
        {
            BridgeLog.Error(null, "Error while stopping the TCP listener.", ex);
        }

        _listener = null;

        try
        {
            _acceptThread?.Join(TimeSpan.FromSeconds(2));
        }
        catch (Exception ex)
        {
            BridgeLog.Error(null, "Error while joining the accept thread.", ex);
        }

        _acceptThread = null;
        _cancellation?.Dispose();
        _cancellation = null;
        BridgeLog.Info(null, "TCP server stopped.");
    }

    private void AcceptLoop()
    {
        while (_running)
        {
            TcpClient? client = null;
            try
            {
                client = _listener?.AcceptTcpClient();
                if (client == null)
                {
                    break;
                }

                TcpClient acceptedClient = client;
                client = null;
                _ = Task.Run(() => HandleClientAsync(acceptedClient));
            }
            catch (SocketException ex)
            {
                client?.Dispose();
                if (!_running)
                {
                    break;
                }

                BridgeLog.Error(null, "Socket error while accepting a connection.", ex);
            }
            catch (ObjectDisposedException)
            {
                client?.Dispose();
                break;
            }
            catch (Exception ex)
            {
                client?.Dispose();
                if (!_running)
                {
                    break;
                }

                BridgeLog.Error(null, "Unexpected error in the TCP accept loop.", ex);
            }
        }
    }

    private async Task HandleClientAsync(TcpClient client)
    {
        string? requestId = null;
        CancellationToken token = _cancellation?.Token ?? CancellationToken.None;

        try
        {
            using (client)
            {
                client.NoDelay = true;
                using NetworkStream stream = client.GetStream();
                using CancellationTokenSource readCts = CancellationTokenSource.CreateLinkedTokenSource(token);
                readCts.CancelAfter(TimeSpan.FromSeconds(ReadTimeoutSeconds));

                LineReadResult readResult;
                try
                {
                    readResult = await ReadSingleLineAsync(stream, BridgeProtocol.MaxRequestBytes, readCts.Token);
                }
                catch (OperationCanceledException)
                {
                    if (token.IsCancellationRequested)
                    {
                        BridgeLog.Info(null, "Server shutting down while reading a request; closing connection.");
                        return;
                    }

                    BridgeLog.Warn(null, "REQUEST_TIMEOUT: client did not send a complete request line in time.");
                    await TrySendResponseAsync(stream, BridgeProtocol.Failure(
                        null, BridgeErrorCodes.RequestTimeout, "读取请求超时。"));
                    return;
                }

                if (readResult.Status == LineReadStatus.TooLarge)
                {
                    BridgeLog.Warn(null, $"REQUEST_TOO_LARGE: request exceeds {BridgeProtocol.MaxRequestBytes} bytes.");
                    await TrySendResponseAsync(stream, BridgeProtocol.Failure(
                        null, BridgeErrorCodes.RequestTooLarge, $"请求内容超过 {BridgeProtocol.MaxRequestBytes} 字节上限。"));
                    return;
                }

                if (readResult.Status == LineReadStatus.Disconnected || readResult.Line == null)
                {
                    BridgeLog.Warn(null, "CLIENT_DISCONNECTED: connection closed before a complete request line was received.");
                    return;
                }

                BridgeLog.Info(null, $"Request received ({readResult.ByteCount} bytes).");

                BridgeRequestParseResult parsed = BridgeProtocol.ParseRequest(readResult.Line);
                if (!parsed.Success)
                {
                    BridgeError error = parsed.Error!;
                    requestId = parsed.ErrorRequestId;
                    BridgeLog.Warn(requestId, $"Rejected request: {error.Code} - {error.Message}");
                    await TrySendResponseAsync(stream, BridgeProtocol.Failure(
                        requestId, error.Code, error.Message, error.Detail));
                    return;
                }

                BridgeCommand command = parsed.Command!;
                requestId = command.RequestId;

                Task<BridgeResponse> responseTask = _runtime.SubmitAsync(command);
                Task completed = await Task.WhenAny(
                    responseTask,
                    Task.Delay(TimeSpan.FromSeconds(RequestTimeoutSeconds), token));

                BridgeResponse response;
                if (completed != responseTask)
                {
                    if (token.IsCancellationRequested)
                    {
                        BridgeLog.Info(requestId, "Server shutting down while waiting for the main thread; closing connection.");
                        return;
                    }

                    BridgeLog.Error(requestId, $"REQUEST_TIMEOUT: main thread did not finish within {RequestTimeoutSeconds} s.");
                    response = BridgeProtocol.Failure(requestId, BridgeErrorCodes.RequestTimeout, "等待游戏主线程处理超时。");
                }
                else
                {
                    response = await responseTask;
                }

                BridgeLog.Info(requestId, response.Ok
                    ? "Sending success response."
                    : $"Sending failure response: {response.Error?.Code}");
                await TrySendResponseAsync(stream, response);
            }
        }
        catch (IOException ex)
        {
            BridgeLog.Warn(requestId, "CLIENT_DISCONNECTED: I/O error while handling the client.", ex);
        }
        catch (SocketException ex)
        {
            BridgeLog.Warn(requestId, "CLIENT_DISCONNECTED: socket error while handling the client.", ex);
        }
        catch (ObjectDisposedException ex)
        {
            BridgeLog.Warn(requestId, "Connection closed while handling the client.", ex);
        }
        catch (Exception ex)
        {
            BridgeLog.Error(requestId, "Unexpected error in the TCP client handler.", ex);
            try
            {
                using (client)
                {
                    await TrySendResponseAsync(
                        client.GetStream(),
                        BridgeProtocol.Failure(requestId, BridgeErrorCodes.InternalError, "处理请求时发生内部错误。", ex.Message));
                }
            }
            catch (Exception sendEx)
            {
                BridgeLog.Warn(requestId, "CLIENT_DISCONNECTED: could not send the internal error response.", sendEx);
            }
        }
    }

    private static async Task TrySendResponseAsync(NetworkStream stream, BridgeResponse response)
    {
        try
        {
            string json = BridgeProtocol.SerializeResponse(response);
            byte[] bytes = Utf8NoBom.GetBytes(json + "\n");
            await stream.WriteAsync(bytes, 0, bytes.Length);
            await stream.FlushAsync();
        }
        catch (IOException ex)
        {
            BridgeLog.Warn(response.RequestId, "CLIENT_DISCONNECTED: failed to send the response.", ex);
        }
        catch (SocketException ex)
        {
            BridgeLog.Warn(response.RequestId, "CLIENT_DISCONNECTED: socket error while sending the response.", ex);
        }
        catch (ObjectDisposedException ex)
        {
            BridgeLog.Warn(response.RequestId, "Connection was closed before the response could be sent.", ex);
        }
        catch (Exception ex)
        {
            BridgeLog.Error(response.RequestId, "Unexpected error while sending the response.", ex);
        }
    }

    /// <summary>
    /// Reads exactly one JSON line (terminated by '\n') from the stream.
    /// Enforces the maximum request size while reading.
    /// </summary>
    private static async Task<LineReadResult> ReadSingleLineAsync(NetworkStream stream, int maxBytes, CancellationToken token)
    {
        byte[] buffer = new byte[4096];
        using MemoryStream accumulated = new MemoryStream();

        while (true)
        {
            int bytesRead = await stream.ReadAsync(buffer, 0, buffer.Length, token);
            if (bytesRead <= 0)
            {
                return new LineReadResult(LineReadStatus.Disconnected, null, (int)accumulated.Length);
            }

            int newlineIndex = Array.IndexOf(buffer, (byte)'\n', 0, bytesRead);
            int bytesToAppend = newlineIndex >= 0 ? newlineIndex : bytesRead;
            accumulated.Write(buffer, 0, bytesToAppend);

            if (accumulated.Length > maxBytes)
            {
                return new LineReadResult(LineReadStatus.TooLarge, null, (int)accumulated.Length);
            }

            if (newlineIndex >= 0)
            {
                string line = Utf8NoBom.GetString(accumulated.GetBuffer(), 0, (int)accumulated.Length);
                return new LineReadResult(LineReadStatus.Line, line.TrimEnd('\r'), (int)accumulated.Length);
            }
        }
    }

    private enum LineReadStatus
    {
        Line,
        Disconnected,
        TooLarge,
    }

    private readonly struct LineReadResult
    {
        public LineReadResult(LineReadStatus status, string? line, int byteCount)
        {
            Status = status;
            Line = line;
            ByteCount = byteCount;
        }

        public LineReadStatus Status { get; }

        public string? Line { get; }

        public int ByteCount { get; }
    }
}
