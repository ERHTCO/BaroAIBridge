using System;
using Barotrauma;
using Barotrauma.Plugins;

namespace BaroAIBridge;

public partial class Plugin
{
    private static BridgeRuntime? _runtime;
    private static BridgeNetworkServer? _networkServer;

    public partial void InitProjectSpecific()
    {
        try
        {
            _runtime = new BridgeRuntime();
            _networkServer = new BridgeNetworkServer(_runtime);
            _runtime.Start();
            _networkServer.Start();

            BridgeLog.Info(null, "BaroAIBridge bridge initialized; TCP server listening on 127.0.0.1:47621.");
        }
        catch (Exception ex)
        {
            BridgeLog.Error(null, "Failed to initialize the BaroAIBridge runtime and network server.", ex);
            DebugConsole.ThrowError("BaroAIBridge failed to initialize; see bridge.log for details.", ex);
            ShutdownBridge();
        }
    }

    public partial void OnContentLoadedProjectSpecific()
    {
        try
        {
            _runtime?.NotifyContentLoaded();
        }
        catch (Exception ex)
        {
            BridgeLog.Error(null, "Failed to notify the bridge runtime that content finished loading.", ex);
        }
    }

    public partial void DisposeProjectSpecific()
    {
        BridgeLog.Info(null, "BaroAIBridge plugin is unloading; stopping network server and runtime.");
        ShutdownBridge();
    }

    private static void ShutdownBridge()
    {
        try
        {
            _networkServer?.Stop();
        }
        catch (Exception ex)
        {
            BridgeLog.Error(null, "Error while stopping the network server.", ex);
        }

        try
        {
            _runtime?.Shutdown();
        }
        catch (Exception ex)
        {
            BridgeLog.Error(null, "Error while shutting down the bridge runtime.", ex);
        }

        _networkServer = null;
        _runtime = null;
    }
}
