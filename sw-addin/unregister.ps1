param(
    [string]$AssemblyPath = (Join-Path $PSScriptRoot 'bin\Release\net48\SigerCadAddin.dll')
)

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
& $regAsm /unregister $resolvedAssembly
if ($LASTEXITCODE -ne 0) {
    throw "RegAsm unregistration failed with exit code $LASTEXITCODE."
}

$guid = '{1A30A338-245A-4C6B-81A3-5EEAB68D5023}'
$addinsPath = "Registry::HKEY_LOCAL_MACHINE\SOFTWARE\SolidWorks\Addins\$guid"
$startupPath = "Registry::HKEY_CURRENT_USER\Software\SolidWorks\AddInsStartup\$guid"
Write-Host "HKLM add-in key removed: $(-not (Test-Path -LiteralPath $addinsPath))"
Write-Host "HKCU startup key removed: $(-not (Test-Path -LiteralPath $startupPath))"
