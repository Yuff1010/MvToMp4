param(
    [string]$Python = "python"
)

$buildName = "MvToMp4_build"

& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name $buildName `
    --collect-all yt_dlp `
    gui.py

if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$releaseDir = Join-Path $PSScriptRoot "release"
New-Item -ItemType Directory -Force -Path $releaseDir | Out-Null
$distExe = Join-Path $PSScriptRoot "dist\\$buildName.exe"
$releaseExe = Join-Path $releaseDir "MvToMp4.exe"

try {
    Copy-Item -Path $distExe -Destination $releaseExe -Force -ErrorAction Stop
    Write-Host "Build complete: release\\MvToMp4.exe"
}
catch {
    $fallbackName = "MvToMp4-{0}.exe" -f (Get-Date -Format "yyyyMMdd-HHmmss")
    $fallbackExe = Join-Path $releaseDir $fallbackName
    Copy-Item -Path $distExe -Destination $fallbackExe -Force
    Write-Warning "release\\MvToMp4.exe 当前被占用，已改为输出: release\\$fallbackName"
}
