# Verify the actual installer in a disposable install location, never over a user's existing install.
param([Parameter(Mandatory = $true)][string]$Installer)
$ErrorActionPreference = 'Stop'
$existing = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ReflexMesh.Workbench_is1'
if (Test-Path $existing) { throw 'ReflexMesh is already installed. Use a clean test Windows account/machine.' }
$setup = (Resolve-Path $Installer).Path
$app = Join-Path ([System.IO.Path]::GetTempPath()) ('RM installed preview ' + [guid]::NewGuid().ToString('N'))
$py = Join-Path $app 'python\python.exe'
$uninstall = Join-Path $app 'unins000.exe'
try {
    $p = Start-Process -FilePath $setup -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/NOICONS',"/DIR=`"$app`"") -PassThru -Wait
    if ($p.ExitCode -ne 0) { throw "Setup failed: $($p.ExitCode)" }
    & $py -I -m reflexmesh --help
    if ($LASTEXITCODE -ne 0) { throw 'Installed CLI failed' }
    & $py -I -m reflexmesh.workbench --smoke
    if ($LASTEXITCODE -ne 0) { throw 'Installed GUI failed' }
    & $py -I -c "from reflexmesh.workbench.core import _dpapi; assert _dpapi(_dpapi(b'dpapi-test'), True) == b'dpapi-test'"
    if ($LASTEXITCODE -ne 0) { throw 'DPAPI failed' }
    $chrome = Get-ChildItem (Join-Path $app 'browsers') -Recurse -Filter chrome.exe | Select-Object -First 1
    if (-not $chrome) { throw 'Bundled Chromium missing' }
    # Isolate test settings from the parent shell.
    $names = 'REFLEXMESH_CHROME','REFLEXMESH_CHROME_NO_SANDBOX','ANONYMIZED_TELEMETRY','BROWSER_USE_CLOUD_SYNC'
    $saved = @{}
    foreach ($name in $names) { $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
    try {
        $env:REFLEXMESH_CHROME = $chrome.FullName
        Remove-Item Env:REFLEXMESH_CHROME_NO_SANDBOX -ErrorAction SilentlyContinue
        $env:ANONYMIZED_TELEMETRY = 'false'
        $env:BROWSER_USE_CLOUD_SYNC = 'false'
        & $py -I (Join-Path $app 'acceptance\run_checks.py') --repeat 3
        if ($LASTEXITCODE -ne 0) { throw 'Installed browser acceptance failed (including skipped tests)' }
    } finally {
        foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
    }
} finally {
    # Only the installer owned by this invocation, in the random test folder.
    if (Test-Path $uninstall) {
        $p = Start-Process -FilePath $uninstall -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART') -PassThru -Wait
        if ($p.ExitCode -ne 0) { throw 'Test uninstall failed' }
        if (Test-Path $py) { throw 'Test runtime still exists' }
    }
}
Write-Host "Installed preview acceptance PASSED: $setup"
