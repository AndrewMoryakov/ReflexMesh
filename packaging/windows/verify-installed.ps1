# Verify the actual installer in a disposable install location, never over a user's existing install.
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{40}$')][string]$ExpectedCommit
)
$ErrorActionPreference = 'Stop'
$existing = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ReflexMesh.Workbench_is1'
if (Test-Path $existing) { throw 'ReflexMesh is already installed. Use a clean test Windows account/machine.' }
$setup = (Resolve-Path -LiteralPath $Installer).Path
$receipt = "$setup.acceptance.json"
if (Test-Path -LiteralPath $receipt) { throw 'Existing acceptance receipt: use a new candidate directory.' }
$filename = [IO.Path]::GetFileName($setup)
$short = $ExpectedCommit.Substring(0, 12)
if ($filename -cne "ReflexMesh-Setup-$short-x64.exe") { throw 'Installer name does not match expected commit' }
$digest = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant()
$recorded = (Get-Content -LiteralPath "$setup.sha256" -Raw).Trim()
if ($recorded -cne "$digest  $filename") { throw 'Installer SHA256 sidecar mismatch' }
$size = (Get-Item -LiteralPath $setup).Length
$app = Join-Path ([System.IO.Path]::GetTempPath()) ('RM installed preview ' + [guid]::NewGuid().ToString('N'))
$py = Join-Path $app 'python\python.exe'
$uninstall = Join-Path $app 'unins000.exe'
try {
    $p = Start-Process -FilePath $setup -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/NOICONS',"/DIR=`"$app`"") -PassThru -Wait
    if ($p.ExitCode -ne 0) { throw "Setup failed: $($p.ExitCode)" }
    if (-not (Test-Path -LiteralPath $uninstall)) { throw 'Test uninstall executable missing' }
    $manifest = Get-Content -LiteralPath (Join-Path $app 'manifest.json') -Raw | ConvertFrom-Json
    if ($manifest.source_commit -cne $ExpectedCommit -or $manifest.platform -cne 'windows-x64' -or $manifest.bundled_browser -ne $true) {
        throw 'Installed manifest does not identify the expected full-browser candidate'
    }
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
        if (Test-Path $existing) { throw 'Test installation registration still exists' }
    }
}
# Only publish after every check and uninstall succeeded. A candidate changed
# during acceptance is not the candidate we checked.
if ((Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant() -cne $digest -or
    (Get-Item -LiteralPath $setup).Length -ne $size) { throw 'Installer changed during acceptance' }
$result = [ordered]@{
    schema = 'reflexmesh-installed-acceptance/1'
    status = 'passed'
    source_commit = $ExpectedCommit
    installer = $filename
    sha256 = $digest
    size_bytes = $size
    completed_utc = [DateTime]::UtcNow.ToString('o')
    platform = 'windows-x64'
    os_version = [Environment]::OSVersion.Version.ToString()
    python = $manifest.python
    browser_use_commit = $manifest.browser_use_commit
    systemone_harness_commit = $manifest.systemone_harness_commit
    checks = @('install', 'installed_cli', 'installed_gui_smoke', 'dpapi', 'installed_browser_suite_no_skips', 'uninstall')
    attachment_repetitions = 3
}
$tmpReceipt = "$receipt.$([guid]::NewGuid().ToString('N')).tmp"
try {
    [IO.File]::WriteAllText($tmpReceipt, ($result | ConvertTo-Json -Depth 4), [Text.UTF8Encoding]::new($false))
    [IO.File]::Move($tmpReceipt, $receipt)
} finally {
    if (Test-Path -LiteralPath $tmpReceipt) { Remove-Item -LiteralPath $tmpReceipt -Force }
}
Write-Host "Installed preview acceptance PASSED: $setup"
Write-Host "Acceptance receipt: $receipt"
