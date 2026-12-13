using Barotrauma;
using Barotrauma.Plugins;
using Microsoft.Xna.Framework;

namespace BaroAIBridge;

public partial class Plugin : IBarotraumaPlugin
{
    public static readonly IDebugConsole DebugConsole = PluginServiceProvider.GetService<IDebugConsole>();

    public void Init()
    {
        DebugConsole.NewMessage("BaroAIBridge plugin loaded", Color.Lime);

        InitProjectSpecific();
    }

    public partial void InitProjectSpecific();

    public void OnContentLoaded()
    {
        DebugConsole.NewMessage("BaroAIBridge content loaded", Color.Lime);

        OnContentLoadedProjectSpecific();
    }

    public partial void OnContentLoadedProjectSpecific();

    public void Dispose()
    {
        DebugConsole.NewMessage("BaroAIBridge plugin unloaded", Color.Red);

        DisposeProjectSpecific();
    }

    public partial void DisposeProjectSpecific();
}
