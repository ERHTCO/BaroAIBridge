<#
.SYNOPSIS
    BaroAIBridge one-click build, deploy and plugin-approval whitelist update.

.DESCRIPTION
    Pipeline:
      1. Locate the local Barotrauma 1.15.x installation (Steam registry / libraryfolders.vdf).
      2. Ensure a local build toolchain (Roslyn 4.12 compiler + .NET 8 reference pack +
         Barotrauma reference assemblies matching the installed game version) exists.
         Missing packages are downloaded from NuGet into a per-user cache
         (default: %LOCALAPPDATA%\BaroAIBridge\build-toolchain).
         An existing toolchain copied by the Phase 1 workspace
         (%TEMP%\baro_setup) is reused automatically when present, to avoid re-downloading.
      3. Compile the client plugin sources (SharedProject/SharedSource + ClientProject/ClientSource)
         into BaroAIBridgeClient.dll with the same project semantics as the template
         (net8.0, CLIENT;WINDOWS, nullable enabled, optimized, deterministic,
          AssemblyCompany=BaroAIBridge, AssemblyMetadata GameVersion=<installed game version>).
      4. Deploy the DLL into <Game>\LocalMods\BaroAIBridge\Windows\Client\ and make sure the
         content-package support files (filelist.xml / PluginInfo.xml / Content) exist.
      5. Compute the uppercase MD5 of the deployed DLL and insert/update the matching entry in
         <Game>\Data\approvedassemblies.xml so the game loads the unsigned local plugin without
         the "approve custom code" prompt.

.PARAMETER GameDir
    Barotrauma installation directory. Auto-detected when omitted.

.PARAMETER ToolchainCache
    Directory used to cache the compiler and reference assemblies.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build_and_deploy.ps1
#>

[CmdletBinding()]
param(
    [string]$GameDir = "",
    [string]$ToolchainCache = "$env:LOCALAPPDATA\BaroAIBridge\build-toolchain"
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$script:ProjectRoot = Split-Path -Parent $PSScriptRoot
$script:BuildDir = Join-Path $script:ProjectRoot '.build'
$script:LegacyToolchain = Join-Path $env:TEMP 'baro_setup'

function Write-Step([string]$Message) {
    Write-Host "[build] $Message" -ForegroundColor Cyan
}

function Write-Info([string]$Message) {
    Write-Host "        $Message" -ForegroundColor DarkGray
}

function Fail([string]$Message) {
    Write-Host "[FAIL ] $Message" -ForegroundColor Red
    exit 1
}

function Get-CanonicalPath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return $Path }
    if (-not (Test-Path -LiteralPath $Path)) { return $Path }
    try {
        $full = [System.IO.Path]::GetFullPath($Path)
        $root = [System.IO.Path]::GetPathRoot($full)
        $segments = $full.Substring($root.Length).Split([char[]]@('\', '/'), [System.StringSplitOptions]::RemoveEmptyEntries)
        if ($segments.Length -eq 0) { return $full }

        $current = $root
        for ($i = 0; $i -lt $segments.Length; $i++) {
            $isLast = ($i -eq $segments.Length - 1)
            $entries = @()
            if ($isLast -and -not (Test-Path -LiteralPath $full -PathType Container)) {
                $entries = [System.IO.Directory]::GetFiles($current)
            }
            else {
                $entries = [System.IO.Directory]::GetDirectories($current)
            }
            $match = $entries | Where-Object { [System.IO.Path]::GetFileName($_) -ieq $segments[$i] } | Select-Object -First 1
            if (-not $match) { return $full }
            $current = $match
        }
        return $current
    }
    catch { }
    return $Path
}

function Invoke-Download([string]$Uri, [string]$Destination) {
    $directory = Split-Path -Parent $Destination
    if (-not (Test-Path $directory)) {
        New-Item -ItemType Directory -Path $directory -Force | Out-Null
    }

    $lastError = $null
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Write-Info "downloading $(Split-Path -Leaf $Destination) (attempt $attempt)..."
            Invoke-WebRequest -Uri $Uri -OutFile $Destination -UseBasicParsing -TimeoutSec 300
            return
        }
        catch {
            $lastError = $_
            Start-Sleep -Seconds (2 * $attempt)
        }
    }

    Fail "download failed: $Uri`n$($lastError.Exception.Message)"
}

function Expand-Nupkg([string]$PackageId, [string]$Version) {
    $idLower = $PackageId.ToLowerInvariant()
    $nupkg = Join-Path $ToolchainCache "nupkg\$idLower.$Version.nupkg"
    $extracted = Join-Path $ToolchainCache "packages\$idLower\$Version"

    if (-not (Test-Path $nupkg)) {
        Invoke-Download "https://api.nuget.org/v3-flatcontainer/$idLower/$Version/$idLower.$Version.nupkg" $nupkg
    }

    if (-not (Test-Path $extracted)) {
        Write-Info "extracting $PackageId $Version..."
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($nupkg, $extracted)
    }

    return $extracted
}

function Resolve-BarotraumaDir {
    if ($GameDir) {
        if (Test-Path (Join-Path $GameDir 'Barotrauma.exe')) { return (Resolve-Path $GameDir).Path }
        Fail "-GameDir does not contain Barotrauma.exe: $GameDir"
    }

    if ($env:BARO_GAME_DIR) {
        if (Test-Path (Join-Path $env:BARO_GAME_DIR 'Barotrauma.exe')) { return (Resolve-Path $env:BARO_GAME_DIR).Path }
        Fail "BARO_GAME_DIR does not contain Barotrauma.exe: $env:BARO_GAME_DIR"
    }

    $steamRoots = New-Object System.Collections.Generic.List[string]
    foreach ($registryPath in @('HKCU:\Software\Valve\Steam', 'HKLM:\SOFTWARE\WOW6432Node\Valve\Steam', 'HKLM:\SOFTWARE\Valve\Steam')) {
        try {
            if (Test-Path $registryPath) {
                $props = Get-ItemProperty -Path $registryPath
                $candidate = $null
                if ($props.PSObject.Properties.Name -contains 'SteamPath') { $candidate = $props.SteamPath }
                elseif ($props.PSObject.Properties.Name -contains 'InstallPath') { $candidate = $props.InstallPath }
                if ($candidate -and (Test-Path $candidate)) { $steamRoots.Add($candidate) | Out-Null }
            }
        }
        catch { }
    }

    $gameCandidates = New-Object System.Collections.Generic.List[string]
    foreach ($steamRoot in ($steamRoots | Select-Object -Unique)) {
        try { $gameCandidates.Add((Join-Path $steamRoot 'steamapps\common\Barotrauma')) | Out-Null } catch { }
        try {
            $vdf = Join-Path $steamRoot 'steamapps\libraryfolders.vdf'
            if (Test-Path $vdf) {
                $vdfText = Get-Content -Path $vdf -Raw
                foreach ($match in [regex]::Matches($vdfText, '"path"\s+"([^"]+)"')) {
                    $library = $match.Groups[1].Value.Replace('\\\\', '\')
                    try { $gameCandidates.Add((Join-Path $library 'steamapps\common\Barotrauma')) | Out-Null } catch { }
                }
            }
        }
        catch { }
    }

    foreach ($candidate in @(
        'C:\Program Files (x86)\Steam\steamapps\common\Barotrauma',
        'C:\Program Files\Steam\steamapps\common\Barotrauma',
        'D:\Program Files (x86)\Steam\steamapps\common\Barotrauma',
        'D:\SteamLibrary\steamapps\common\Barotrauma',
        'E:\SteamLibrary\steamapps\common\Barotrauma'
    )) {
        $gameCandidates.Add($candidate) | Out-Null
    }

    $found = @()
    foreach ($candidate in ($gameCandidates | Select-Object -Unique)) {
        try {
            if (Test-Path (Join-Path $candidate 'Barotrauma.exe')) { $found += (Get-CanonicalPath (Resolve-Path $candidate).Path) }
        }
        catch { }
    }
    $found = @($found | Select-Object -Unique)

    if ($found.Count -eq 0) {
        Fail "could not locate the Barotrauma installation; pass -GameDir <path> or set BARO_GAME_DIR."
    }

    if ($found.Count -gt 1) {
        Write-Info "multiple Barotrauma installations found:"
        $found | ForEach-Object { Write-Info "  $_" }
        Write-Info "using the first one; pass -GameDir to override."
    }

    return $found[0]
}

function Get-GameVersion([string]$BaroDir) {
    $baroDll = Join-Path $BaroDir 'Barotrauma.dll'
    if (-not (Test-Path $baroDll)) { Fail "Barotrauma.dll not found in $BaroDir" }
    $assemblyName = [System.Reflection.AssemblyName]::GetAssemblyName($baroDll)
    return $assemblyName.Version.ToString()
}

function Resolve-DotnetHost {
    $command = Get-Command dotnet -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }

    $candidates = @(
        (Join-Path $env:ProgramFiles 'dotnet\dotnet.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'dotnet\dotnet.exe'),
        "$env:LOCALAPPDATA\Microsoft\dotnet\dotnet.exe"
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) { return $candidate }
    }

    Fail ".NET host (dotnet.exe) not found. Install the .NET 8 runtime/SDK or add dotnet to PATH."
}

Write-Step "resolving Barotrauma installation..."
$baroDir = Resolve-BarotraumaDir
$gameVersion = Get-GameVersion $baroDir
Write-Info "game directory : $baroDir"
Write-Info "game version   : $gameVersion"

Write-Step "preparing build toolchain (cache: $ToolchainCache)..."
if (-not (Test-Path $ToolchainCache)) { New-Item -ItemType Directory -Path $ToolchainCache -Force | Out-Null }

$roslynRoot = Join-Path $ToolchainCache 'packages\microsoft.net.compilers.toolset\4.12.0'
$cscPath = Join-Path $roslynRoot 'tasks\netcore\bincore\csc.dll'
if (-not (Test-Path $cscPath)) {
    $legacyRoslynRoot = Join-Path $script:LegacyToolchain 'roslyn412'
    if (Test-Path (Join-Path $legacyRoslynRoot 'tasks\netcore\bincore\csc.dll')) {
        Write-Info "reusing Roslyn 4.12 from $script:LegacyToolchain"
        New-Item -ItemType Directory -Path $roslynRoot -Force | Out-Null
        Copy-Item (Join-Path $legacyRoslynRoot '*') $roslynRoot -Recurse -Force
    }
    else {
        Expand-Nupkg 'Microsoft.Net.Compilers.Toolset' '4.12.0' | Out-Null
    }
}

if (-not (Test-Path $cscPath)) { Fail "Roslyn csc.dll not found under $roslynRoot" }

$netRefRoot = Join-Path $ToolchainCache 'packages\microsoft.netcore.app.ref\8.0.11'
$netRefDir = Join-Path $netRefRoot 'ref\net8.0'
if (-not (Test-Path (Join-Path $netRefDir 'System.Runtime.dll'))) {
    $legacyNetRefRoot = Join-Path $script:LegacyToolchain 'netcore-ref'
    if (Test-Path (Join-Path $legacyNetRefRoot 'ref\net8.0\System.Runtime.dll')) {
        New-Item -ItemType Directory -Path $netRefRoot -Force | Out-Null
        Copy-Item (Join-Path $legacyNetRefRoot '*') $netRefRoot -Recurse -Force
    }
    else {
        Expand-Nupkg 'Microsoft.NETCore.App.Ref' '8.0.11' | Out-Null
    }
}

if (-not (Test-Path (Join-Path $netRefDir 'System.Runtime.dll'))) {
    Fail ".NET 8 reference assemblies not found under $netRefRoot"
}

$baroRefRoot = Join-Path $ToolchainCache "packages\barotrauma.referenceassemblies.vanilla\$gameVersion"
$baroRefDir = Join-Path $baroRefRoot 'assemblies\Windows'
if (-not (Test-Path (Join-Path $baroRefDir 'Barotrauma.dll'))) {
    $legacyBaroRefRoot = Join-Path $script:LegacyToolchain 'baro-ref'
    if (Test-Path (Join-Path $legacyBaroRefRoot 'assemblies\Windows\Barotrauma.dll')) {
        New-Item -ItemType Directory -Path $baroRefRoot -Force | Out-Null
        Copy-Item (Join-Path $legacyBaroRefRoot '*') $baroRefRoot -Recurse -Force
    }
    else {
        Expand-Nupkg 'Barotrauma.ReferenceAssemblies.Vanilla' $gameVersion | Out-Null
    }
}

if (-not (Test-Path (Join-Path $baroRefDir 'Barotrauma.dll'))) {
    Fail "Barotrauma $gameVersion reference assemblies not found under $baroRefRoot"
}

$baroLibRoot = Join-Path $ToolchainCache "packages\barotrauma.referenceassemblies.libraries\$gameVersion"
$baroLibDir = Join-Path $baroLibRoot 'assemblies'
if (-not (Test-Path (Join-Path $baroLibDir 'MonoGame.Framework.Windows.NetStandard.dll'))) {
    $legacyLibRoot = Join-Path $script:LegacyToolchain 'baro-libs'
    if (Test-Path (Join-Path $legacyLibRoot 'assemblies\MonoGame.Framework.Windows.NetStandard.dll')) {
        New-Item -ItemType Directory -Path $baroLibRoot -Force | Out-Null
        Copy-Item (Join-Path $legacyLibRoot '*') $baroLibRoot -Recurse -Force
    }
    else {
        Expand-Nupkg 'Barotrauma.ReferenceAssemblies.Libraries' $gameVersion | Out-Null
    }
}

if (-not (Test-Path (Join-Path $baroLibDir 'MonoGame.Framework.Windows.NetStandard.dll'))) {
    Fail "Barotrauma library reference assemblies not found under $baroLibRoot"
}

$immutableRoot = Join-Path $ToolchainCache 'packages\system.collections.immutable\9.0.0'
$immutableDll = Join-Path $immutableRoot 'lib\net8.0\System.Collections.Immutable.dll'
if (-not (Test-Path $immutableDll)) {
    $legacyImmutableRoot = Join-Path $script:LegacyToolchain 'immutable9'
    if (Test-Path (Join-Path $legacyImmutableRoot 'lib\net8.0\System.Collections.Immutable.dll')) {
        New-Item -ItemType Directory -Path $immutableRoot -Force | Out-Null
        Copy-Item (Join-Path $legacyImmutableRoot '*') $immutableRoot -Recurse -Force
    }
    else {
        Expand-Nupkg 'System.Collections.Immutable' '9.0.0' | Out-Null
    }
}

if (-not (Test-Path $immutableDll)) {
    Fail "System.Collections.Immutable 9.0.0 not found under $immutableRoot"
}

$dotnet = Resolve-DotnetHost
Write-Info "dotnet host    : $dotnet"
Write-Info "Roslyn compiler: $cscPath"

Write-Step "compiling BaroAIBridgeClient.dll..."
if (-not (Test-Path $script:BuildDir)) { New-Item -ItemType Directory -Path $script:BuildDir -Force | Out-Null }

$assemblyInfoPath = Join-Path $script:BuildDir 'GeneratedAssemblyInfo.cs'
$assemblyInfo = @"
using System.Reflection;

[assembly: AssemblyCompany("BaroAIBridge")]
[assembly: AssemblyProduct("BaroAIBridgeClient")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]
[assembly: AssemblyInformationalVersion("1.0.0")]
[assembly: AssemblyMetadata("RepositoryUrl", "")]
[assembly: AssemblyMetadata("GameVersion", "$gameVersion")]
"@
[System.IO.File]::WriteAllText($assemblyInfoPath, $assemblyInfo, (New-Object System.Text.UTF8Encoding($false)))

$sources = New-Object System.Collections.Generic.List[string]
Get-ChildItem (Join-Path $script:ProjectRoot 'SharedProject\SharedSource') -Filter '*.cs' | ForEach-Object { $sources.Add($_.FullName) | Out-Null }
Get-ChildItem (Join-Path $script:ProjectRoot 'ClientProject\ClientSource') -Filter '*.cs' | ForEach-Object { $sources.Add($_.FullName) | Out-Null }
$sources.Add($assemblyInfoPath) | Out-Null

$refs = New-Object System.Collections.Generic.List[string]
Get-ChildItem $netRefDir -Filter '*.dll' | Where-Object { $_.Name -ne 'System.Collections.Immutable.dll' } | ForEach-Object { $refs.Add("-r:$($_.FullName)") | Out-Null }
$refs.Add("-r:$immutableDll") | Out-Null
foreach ($dllName in @('Barotrauma.dll', 'BarotraumaCore.dll')) {
    $refs.Add("-r:$(Join-Path $baroRefDir $dllName)") | Out-Null
}
foreach ($dllName in @('MonoGame.Framework.Windows.NetStandard.dll', 'Farseer.NetStandard.dll', 'XNATypes.dll', 'SharpFont.NetStandard.dll')) {
    $refs.Add("-r:$(Join-Path $baroLibDir $dllName)") | Out-Null
}

$outputDll = Join-Path $script:BuildDir 'BaroAIBridgeClient.dll'
if (Test-Path $outputDll) { Remove-Item $outputDll -Force }

$compilerArguments = @(
    '-nologo',
    '-t:library',
    '-langversion:latest',
    '-nullable:enable',
    '-define:CLIENT;WINDOWS',
    '-optimize+',
    '-deterministic',
    "-out:$outputDll"
) + $refs + $sources

& $dotnet $cscPath @compilerArguments
if ($LASTEXITCODE -ne 0) {
    Fail "C# compilation failed (csc exit code $LASTEXITCODE)."
}
if (-not (Test-Path $outputDll)) {
    Fail "compiler did not produce $outputDll"
}
Write-Info "compiled: $outputDll ($((Get-Item $outputDll).Length) bytes)"

Write-Step "deploying to LocalMods..."
$modDir = Join-Path $baroDir 'LocalMods\BaroAIBridge'
$clientDir = Join-Path $modDir 'Windows\Client'
$contentDir = Join-Path $modDir 'Content'
New-Item -ItemType Directory -Path $clientDir -Force | Out-Null
New-Item -ItemType Directory -Path $contentDir -Force | Out-Null
try {
    Copy-Item $outputDll (Join-Path $clientDir 'BaroAIBridgeClient.dll') -Force
}
catch {
    Fail "could not deploy the plugin DLL.`nIf Barotrauma is running, close the game and retry (the loaded plugin DLL is locked).`n$($_.Exception.Message)"
}

$fileListPath = Join-Path $modDir 'filelist.xml'
if (-not (Test-Path $fileListPath)) {
    $fileList = @'
<?xml version="1.0" encoding="UTF-8" ?>
<ContentPackage name="BaroAIBridge">
  <PluginInfo file="%ModDir%/PluginInfo.xml" />
</ContentPackage>
'@
    [System.IO.File]::WriteAllText($fileListPath, $fileList, (New-Object System.Text.UTF8Encoding($false)))
}

$pluginInfoPath = Join-Path $modDir 'PluginInfo.xml'
if (-not (Test-Path $pluginInfoPath)) {
    $pluginInfo = @'
<?xml version="1.0" encoding="UTF-8" ?>
<PluginInfos notsyncedinmultiplayer="false" >
  <MainAssemblyInfo assemblypath="%ModDir%/Windows/Client/BaroAIBridgeClient.dll" platforms="Windows" targets="Client" />
</PluginInfos>
'@
    [System.IO.File]::WriteAllText($pluginInfoPath, $pluginInfo, (New-Object System.Text.UTF8Encoding($false)))
}

$contentReadme = Join-Path $contentDir 'readme.txt'
if (-not (Test-Path $contentReadme)) {
    $templateReadme = Join-Path $script:ProjectRoot 'ContentPackageBuilder\Content\readme.txt'
    if (Test-Path $templateReadme) { Copy-Item $templateReadme $contentReadme -Force }
}

$deployedDll = Join-Path $clientDir 'BaroAIBridgeClient.dll'
$deployedBytes = [System.IO.File]::ReadAllBytes($deployedDll)
$md5 = (Get-FileHash -Path $deployedDll -Algorithm MD5).Hash.ToUpperInvariant()
Write-Info "deployed: $deployedDll"
Write-Info "MD5     : $md5"

Write-Step "updating plugin approval whitelist..."
$approvalPath = Join-Path $baroDir 'Data\approvedassemblies.xml'
$fullPath = (Get-CanonicalPath ([System.IO.Path]::GetFullPath($deployedDll))).Replace('\', '/')

$doc = New-Object System.Xml.XmlDocument
if (Test-Path $approvalPath) {
    try { $doc.Load($approvalPath) }
    catch { Fail "existing approval file is not valid XML: $approvalPath`n$($_.Exception.Message)" }
}
if ($null -eq $doc.DocumentElement) {
    $root = $doc.CreateElement('ApprovedAssemblies')
    $doc.AppendChild($root) | Out-Null
}
elseif ($doc.DocumentElement.Name -ne 'ApprovedAssemblies') {
    Fail "unexpected approval file root element '$($doc.DocumentElement.Name)' in $approvalPath"
}

$entries = @($doc.DocumentElement.SelectNodes('ApprovedAssembly'))
$updated = $false
foreach ($entry in $entries) {
    if ([string]::Equals($entry.GetAttribute('filePath'), $fullPath, [System.StringComparison]::OrdinalIgnoreCase)) {
        $entry.SetAttribute('filePath', $fullPath)
        $entry.SetAttribute('hash', $md5)
        $updated = $true
        break
    }
}
if (-not $updated) {
    $entry = $doc.CreateElement('ApprovedAssembly')
    $entry.SetAttribute('filePath', $fullPath)
    $entry.SetAttribute('hash', $md5)
    $doc.DocumentElement.AppendChild($entry) | Out-Null
}

$settings = New-Object System.Xml.XmlWriterSettings
$settings.Indent = $true
$settings.Encoding = New-Object System.Text.UTF8Encoding($false)
$writer = [System.Xml.XmlWriter]::Create($approvalPath, $settings)
try {
    $doc.Save($writer)
}
finally {
    $writer.Dispose()
}
Write-Info "approval: $approvalPath"

Write-Step "done."
Write-Host ""
Write-Host "  Barotrauma version : $gameVersion"
Write-Host "  Game directory     : $baroDir"
Write-Host "  Built assembly     : $outputDll"
Write-Host "  Deployed assembly  : $deployedDll"
Write-Host "  MD5 (uppercase)    : $md5"
Write-Host "  Approval file      : $approvalPath"
Write-Host ""
