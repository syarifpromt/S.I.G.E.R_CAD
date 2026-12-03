param(
    [string]$AssemblyPath = (Join-Path $PSScriptRoot 'bin\Release\net48\SigerCadAddin.dll'),
    [string]$SolidWorksApiDir = ''
)

if (-not $SolidWorksApiDir) {
    $installationRoot = $env:SOLIDWORKS_DIR
    if (-not $installationRoot) {
        foreach ($release in @('2026', '2025', '2024', '2023')) {
            $setupPath = "Registry::HKEY_LOCAL_MACHINE\SOFTWARE\SolidWorks\SOLIDWORKS $release\Setup"
            $setup = Get-ItemProperty -LiteralPath $setupPath -ErrorAction SilentlyContinue
            if ($setup -and $setup.'SolidWorks Folder') {
                $installationRoot = $setup.'SolidWorks Folder'
                break
            }
        }
    }
    if (-not $installationRoot) {
        $installationRoot = Join-Path $env:ProgramFiles 'SOLIDWORKS Corp\SOLIDWORKS'
    }
    $SolidWorksApiDir = Join-Path $installationRoot 'api\redist'
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an elevated PowerShell session.'
}

$regAsm = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\RegAsm.exe'
if (-not (Test-Path -LiteralPath $regAsm)) {
    throw "RegAsm was not found: $regAsm"
}
if (-not (Test-Path -LiteralPath $AssemblyPath)) {
    throw "Add-in assembly was not found: $AssemblyPath"
}

$resolvedAssembly = (Resolve-Path -LiteralPath $AssemblyPath).Path
$outputDirectory = Split-Path -Parent $resolvedAssembly
$interopAssemblies = @(
    'SolidWorks.Interop.sldworks.dll',
    'SolidWorks.Interop.swconst.dll',
    'SolidWorks.Interop.swpublished.dll'
)

foreach ($interopAssembly in $interopAssemblies) {
    $sourcePath = Join-Path $SolidWorksApiDir $interopAssembly
    if (-not (Test-Path -LiteralPath $sourcePath)) {
        throw "SOLIDWORKS interop assembly was not found: $sourcePath"
    }

    Copy-Item -LiteralPath $sourcePath -Destination (Join-Path $outputDirectory $interopAssembly) -Force
    Write-Host "Copied SOLIDWORKS interop assembly: $interopAssembly"
}

& $regAsm /codebase $resolvedAssembly
if ($LASTEXITCODE -ne 0) {
    throw "RegAsm registration failed with exit code $LASTEXITCODE."
}

$guid = '{1A30A338-245A-4C6B-81A3-5EEAB68D5023}'
$addinsKey = Get-Item -LiteralPath "Registry::HKEY_LOCAL_MACHINE\SOFTWARE\SolidWorks\Addins\$guid" -ErrorAction Stop
$startupKey = Get-Item -LiteralPath "Registry::HKEY_CURRENT_USER\Software\SolidWorks\AddInsStartup\$guid" -ErrorAction Stop
Write-Host "Registered: $resolvedAssembly"
Write-Host "HKLM add-in enabled: $($addinsKey.GetValue(''))"
Write-Host "HKLM title: $($addinsKey.GetValue('Title'))"
Write-Host "HKLM description: $($addinsKey.GetValue('Description'))"
Write-Host "HKCU startup enabled: $($startupKey.GetValue(''))"
