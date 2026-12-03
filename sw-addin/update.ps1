param(
    [ValidateSet('Debug', 'Release')]
    [string]$Configuration = 'Release'
)

$ErrorActionPreference = 'Stop'
if (Get-Process -Name SLDWORKS -ErrorAction SilentlyContinue) {
    throw 'Simpan pekerjaan lalu tutup SOLIDWORKS sebelum memperbarui DLL add-in. Tidak ada proses yang dihentikan.'
}
$project = Join-Path $PSScriptRoot 'SigerCadAddin.csproj'
& dotnet build $project -c $Configuration
if ($LASTEXITCODE -ne 0) {
    throw "Build add-in gagal (exit $LASTEXITCODE)."
}
Write-Host 'Add-in berhasil diperbarui. Buka kembali SOLIDWORKS untuk memuat perbaikan.'
