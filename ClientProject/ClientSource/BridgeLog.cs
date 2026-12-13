using System;
using System.IO;
using System.Text;

namespace BaroAIBridge;

/// <summary>
/// Unified file logger for the BaroAIBridge bridge.
/// Writes UTF-8 lines to %LOCALAPPDATA%\BarotraumaAI\logs\bridge.log.
/// Logging must never throw: a logging failure may not take down the game.
/// </summary>
internal static class BridgeLog
{
    private static readonly object SyncRoot = new object();
    private static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false);

    public static string LogDirectory { get; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "BarotraumaAI",
        "logs");

    public static string LogFilePath { get; } = Path.Combine(LogDirectory, "bridge.log");

    /// <summary>
    /// Writes one log entry. Never throws.
    /// </summary>
    /// <param name="level">Log level, e.g. INFO / WARN / ERROR.</param>
    /// <param name="requestId">Request correlation id, or null.</param>
    /// <param name="message">Human readable message.</param>
    /// <param name="exception">Optional exception; its full ToString() (with stack trace) is logged.</param>
    public static void Write(string level, string? requestId, string message, Exception? exception = null)
    {
        try
        {
            StringBuilder line = new StringBuilder(256);
            line.Append(DateTime.UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'"));
            line.Append(" [").Append(string.IsNullOrWhiteSpace(level) ? "INFO" : level).Append(']');
            line.Append(" requestId=").Append(string.IsNullOrWhiteSpace(requestId) ? "-" : requestId);
            line.Append(' ').Append(message ?? string.Empty);
            line.AppendLine();

            if (exception != null)
            {
                line.AppendLine(exception.ToString());
            }

            lock (SyncRoot)
            {
                Directory.CreateDirectory(LogDirectory);
                File.AppendAllText(LogFilePath, line.ToString(), Utf8NoBom);
            }
        }
        catch
        {
            // Logging itself must never crash the game or a network thread.
        }
    }

    public static void Info(string? requestId, string message) => Write("INFO", requestId, message);

    public static void Warn(string? requestId, string message, Exception? exception = null) => Write("WARN", requestId, message, exception);

    public static void Error(string? requestId, string message, Exception? exception = null) => Write("ERROR", requestId, message, exception);
}
