# Developer-only helper. End users install the resulting EXE, not this script.
# -InstallBuildTools permits installing missing build-host tools through winget.
param([switch]$InstallBuildTools, [switch]$SkipInstalledAcceptance)
$ErrorActionPreference = 'Stop'
if (-not $SkipInstalledAcceptance -and (Test-Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ReflexMesh.Workbench_is1')) {
    throw 'ReflexMesh is already installed. Use a clean test Windows account/machine.'
}
if (-not $SkipInstalledAcceptance -and (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA 'ReflexMesh\data'))) {
    throw 'Existing ReflexMesh data: use a disposable clean test Windows account/machine.'
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $repo
function Find-Python {
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        $path = & py -3.13 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $path -and (Test-Path $path)) { return $path }
    }
    foreach ($path in @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe", "$env:ProgramFiles\Python313\python.exe")) {
        if (Test-Path $path) { return $path }
    }
    $path = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($path -and $path.Source) {
        & $path.Source -c "import sys; assert sys.version_info[:2] == (3,13)" 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return $path.Source }
    }
}
function Find-Inno {
    foreach ($base in @(${env:ProgramFiles(x86)}, $env:ProgramFiles, "$env:LOCALAPPDATA\Programs", $env:LOCALAPPDATA)) {
        if ($base) {
            $candidate = Join-Path $base 'Inno Setup 6\ISCC.exe'
            if (Test-Path $candidate) { return $candidate }
        }
    }
    $candidate = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($candidate) { return $candidate.Source }
}
function Require-Tool([string]$id, [string]$label) {
    if (-not $InstallBuildTools) { throw "$label is missing on the build host. Rerun with -InstallBuildTools or install it yourself." }
    if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) { throw "winget unavailable; install $label from its official source." }
    & winget install --exact --id $id --architecture x64
    if ($LASTEXITCODE -ne 0) { throw "winget failed: $label" }
}
$python = Find-Python
if (-not $python) {
    Require-Tool 'Python.Python.3.13' 'CPython 3.13 x64'
    $python = Find-Python
}
$compiler = Find-Inno
if (-not $compiler) {
    Require-Tool 'JRSoftware.InnoSetup' 'Inno Setup 6'
    $compiler = Find-Inno
}
if (-not $python -or -not $compiler) { throw 'Build tools were not found in this shell. Reopen PowerShell and retry.' }
$commit = (& git rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $commit -notmatch '^[a-f0-9]{40}$') { throw 'Cannot resolve build commit' }
$short = $commit.Substring(0, 12)
$output = Join-Path $repo ('dist\windows-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
& $python (Join-Path $PSScriptRoot 'build.py') --iscc $compiler --output-dir $output
if ($LASTEXITCODE -ne 0) { throw 'Windows build failed' }
$installer = Join-Path $output "ReflexMesh-Setup-$short-x64.exe"
if (-not (Test-Path $installer)) { throw 'Installer not found' }
if (-not $SkipInstalledAcceptance) {
    & (Join-Path $PSScriptRoot 'verify-installed.ps1') -Installer $installer -ExpectedCommit $commit
    Write-Host "Acceptance: $installer.acceptance.json"
} else {
    Write-Warning 'Installed acceptance skipped. Do not treat this installer as verified.'
}
Write-Host "Setup: $installer"
Write-Host "SHA256: $installer.sha256"
Write-Host "Manifest anchor: $installer.manifest.sha256"
