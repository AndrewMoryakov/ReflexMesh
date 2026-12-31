# Verify a specific offline installer on a disposable Windows account/machine.
# The build host is not a clean machine; use -RequireCleanHost separately on a
# fresh VM without external build tools. Never test over existing user data.
param(
    [Parameter(Mandatory = $true)][string]$Installer,
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{40}$')][string]$ExpectedCommit,
    [switch]$RequireCleanHost
)
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitProcess) { throw 'Run acceptance using native 64-bit PowerShell' }
. (Join-Path $PSScriptRoot 'verify-bundle.ps1')
$probe = Join-Path $PSScriptRoot 'upgrade_probe.py'
$registryPaths = @(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ReflexMesh.Workbench_is1',
    'HKCU:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\ReflexMesh.Workbench_is1',
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ReflexMesh.Workbench_is1',
    'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\ReflexMesh.Workbench_is1'
)
function Get-RMRegistration {
    @($registryPaths | Where-Object { Test-Path -LiteralPath $_ })
}
if (@(Get-RMRegistration).Count) { throw 'ReflexMesh is already installed. Use a disposable clean test account/machine.' }
$dataRoot = Join-Path $env:LOCALAPPDATA 'ReflexMesh\data'
$dataParent = Split-Path -Parent $dataRoot
if ((Test-Path -LiteralPath $dataRoot) -or
    ((Test-Path -LiteralPath $dataParent) -and ((Get-Item -LiteralPath $dataParent -Force).Attributes -band [IO.FileAttributes]::ReparsePoint))) {
    throw 'Existing or redirected ReflexMesh data: use a disposable clean test account. Nothing was changed.'
}
$externalTools = @(foreach ($name in @('python.exe','python3.exe','py.exe','pip.exe','git.exe','ISCC.exe')) {
    if (Get-Command $name -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch '\\Microsoft\\WindowsApps\\' }) { $name }
})
if ($RequireCleanHost -and $externalTools.Count) { throw "Known external build tools on PATH: $($externalTools -join ', ')" }
$setup = (Resolve-Path -LiteralPath $Installer).Path
$receipt = "$setup.acceptance.json"
if ($RequireCleanHost) { $receipt = "$setup.clean-host.acceptance.json" }
if (Test-Path -LiteralPath $receipt) { throw 'Existing acceptance receipt: use a new candidate directory.' }
$filename = [IO.Path]::GetFileName($setup)
$short = $ExpectedCommit.Substring(0, 12)
if ($filename -cne "ReflexMesh-Setup-$short-x64.exe") { throw 'Installer name does not match expected commit' }
$digest = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant()
$recorded = (Get-Content -LiteralPath "$setup.sha256" -Raw).Trim()
if ($recorded -cne "$digest  $filename") { throw 'Installer SHA256 sidecar mismatch' }
$size = (Get-Item -LiteralPath $setup).Length
$anchor = (Get-Content -LiteralPath "$setup.manifest.sha256" -Raw).Trim()
$anchorMatch = [regex]::Match($anchor, '^([a-f0-9]{64})  manifest\.json$')
if (-not $anchorMatch.Success) { throw 'Missing or invalid build manifest SHA256 anchor' }
$manifestDigest = $anchorMatch.Groups[1].Value
$app = Join-Path ([System.IO.Path]::GetTempPath()) ('RM installed preview ' + [guid]::NewGuid().ToString('N'))
$py = Join-Path $app 'python\python.exe'
$uninstall = Join-Path $app 'unins000.exe'
$owned = $false
$syntheticData = $false
$pass = $false

function Assert-InstallerUnchanged {
    if ((Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant() -cne $digest -or
        (Get-Item -LiteralPath $setup).Length -ne $size) { throw 'Installer changed during acceptance' }
}
function Invoke-RMSetup([string]$destination) {
    Assert-InstallerUnchanged
    $p = Start-Process -FilePath $setup -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/NOICONS',"/DIR=`"$destination`"") -PassThru -Wait
    return $p.ExitCode
}
function Assert-Bundle {
    Test-ReflexMeshBundle -Bundle $app -ExpectedCommit $ExpectedCommit -ExpectedManifestSha256 $manifestDigest
}
function Assert-Rejected([scriptblock]$action, [string]$label) {
    $rejected = $false
    try { & $action | Out-Null } catch { $rejected = $true }
    if (-not $rejected) { throw "Negative integrity probe was accepted: $label" }
}
function Remove-RMTestInstallation {
    if (-not (Test-Path -LiteralPath $uninstall)) { throw 'Owned installer has no uninstall executable' }
    $p = Start-Process -FilePath $uninstall -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART') -PassThru -Wait
    if ($p.ExitCode -ne 0) { throw "Test uninstall failed: $($p.ExitCode)" }
    if ((Test-Path -LiteralPath $app) -or @(Get-RMRegistration).Count) {
        throw 'Test program directory or installation registration remains; no in-place reinstall'
    }
}
function Get-SyntheticSnapshot {
    $root = Get-Item -LiteralPath $dataRoot -Force
    if (-not $root.PSIsContainer -or ($root.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Synthetic data root changed'
    }
    # Do not follow a junction, even during a failure-path snapshot.
    $queue = [Collections.Generic.Stack[IO.DirectoryInfo]]::new()
    $queue.Push($root)
    $values = @(while ($queue.Count) {
        $dir = $queue.Pop()
        foreach ($item in Get-ChildItem -LiteralPath $dir.FullName -Force) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.LinkType) {
                throw 'Redirected synthetic data'
            }
            $rel = $item.FullName.Substring($root.FullName.Length + 1)
            if ($item.PSIsContainer) {
                $queue.Push($item)
                "dir $rel"
            } else { "file $rel $((Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash)" }
        }
    })
    return ($values | Sort-Object) -join "`n"
}

try {
    # Reinstall may not overlay an arbitrary folder, even without registration.
    $blocked = "$app-nonempty"
    [void](New-Item -ItemType Directory -Path $blocked)
    $sentinel = Join-Path $blocked 'do-not-overwrite.txt'
    [IO.File]::WriteAllText($sentinel, 'not owned by the installer')
    $code = Invoke-RMSetup $blocked
    if ($code -eq 0 -or @(Get-RMRegistration).Count -or
        (Get-Content -LiteralPath $sentinel -Raw) -cne 'not owned by the installer' -or
        @(Get-ChildItem -LiteralPath $blocked -Force).Count -ne 1) {
        throw 'Setup did not safely refuse a nonempty destination'
    }
    Remove-Item -LiteralPath $sentinel
    Remove-Item -LiteralPath $blocked
    if ((Invoke-RMSetup $dataRoot) -eq 0 -or (Test-Path -LiteralPath $dataRoot) -or @(Get-RMRegistration).Count) {
        throw 'Setup did not safely refuse the protected data destination'
    }

    # A linked but empty destination is also unsafe, not an available folder.
    $junction = "$app-junction"
    $target = "$app-junction-target"
    [void](New-Item -ItemType Directory -Path $target)
    [void](New-Item -ItemType Junction -Path $junction -Target $target)
    try {
        if ((Invoke-RMSetup $junction) -eq 0 -or @(Get-RMRegistration).Count -or
            @(Get-ChildItem -LiteralPath $target -Force).Count) { throw 'Setup accepted a junction destination' }
    } finally {
        # Delete only the junction itself; never recurse into its target.
        [IO.Directory]::Delete($junction)
    }
    Remove-Item -LiteralPath $target

    if ((Invoke-RMSetup $app) -ne 0) { throw 'First setup failed' }
    $owned = $true
    $initial = Assert-Bundle
    # Deliberate local tamper probes. Restore only files owned by this test.
    $extra = Join-Path $app 'unexpected-acceptance-file.txt'
    [IO.File]::WriteAllText($extra, 'synthetic extra file')
    try { Assert-Rejected { Assert-Bundle } 'extra file' }
    finally { Remove-Item -LiteralPath $extra }
    $notice = Join-Path $app 'NOTICE.txt'
    $original = [IO.File]::ReadAllBytes($notice)
    try {
        $changed = [byte[]]$original.Clone()
        $changed[0] = $changed[0] -bxor 1
        [IO.File]::WriteAllBytes($notice, $changed)
        Assert-Rejected { Assert-Bundle } 'same-size modified file'
    } finally { [IO.File]::WriteAllBytes($notice, $original) }
    $null = Assert-Bundle
    $chrome = Get-ChildItem (Join-Path $app 'browsers') -Recurse -Filter chrome.exe | Select-Object -First 1
    if (-not $chrome) { throw 'Bundled Chromium missing' }

    & $py -I -B $probe --data $dataRoot --chrome $chrome.FullName --seed
    if ($LASTEXITCODE -ne 0) { throw 'Synthetic data/DPAPI/ledger seed failed' }
    $syntheticData = $true
    $snapshot = Get-SyntheticSnapshot
    $registered = @(Get-RMRegistration)
    if ($registered.Count -ne 1) { throw 'Unexpected installation registration' }
    # Existing registration must block any second install, including another
    # clean destination, not just merging into the previous folder.
    $alternate = "$app-alternate"
    if ((Invoke-RMSetup $app) -eq 0 -or (Invoke-RMSetup $alternate) -eq 0 -or (Test-Path -LiteralPath $alternate) -or
        (@(Get-RMRegistration) -join '|') -cne ($registered -join '|') -or
        (Get-SyntheticSnapshot) -cne $snapshot) { throw 'Registered installation was not protected' }
    $null = Assert-Bundle
    Remove-RMTestInstallation
    $owned = $false
    if ((Get-SyntheticSnapshot) -cne $snapshot) { throw 'Uninstall changed user-data fixture' }

    # Supported update protocol: uninstall old program, retain data, install
    # into the now-empty location. Same-candidate round trip is not a proof of
    # future-version schema migrations or rollback across arbitrary releases.
    if ((Invoke-RMSetup $app) -ne 0) { throw 'Fresh replacement setup failed' }
    $owned = $true
    $reinstalled = Assert-Bundle
    & $py -I -B $probe --data $dataRoot --chrome $chrome.FullName
    if ($LASTEXITCODE -ne 0 -or (Get-SyntheticSnapshot) -cne $snapshot) {
        throw 'Reinstall did not preserve settings, encrypted key, ledger and files'
    }
    & $py -I -B -m reflexmesh --help
    if ($LASTEXITCODE -ne 0) { throw 'Installed CLI failed' }
    & $py -I -B -m reflexmesh.workbench --smoke
    if ($LASTEXITCODE -ne 0) { throw 'Installed GUI failed' }
    & $py -I -B -c "from reflexmesh.workbench.core import _dpapi; assert _dpapi(_dpapi(b'dpapi-test'), True) == b'dpapi-test'"
    if ($LASTEXITCODE -ne 0) { throw 'DPAPI failed' }
    $names = 'REFLEXMESH_CHROME','REFLEXMESH_CHROME_NO_SANDBOX','ANONYMIZED_TELEMETRY','BROWSER_USE_CLOUD_SYNC'
    $saved = @{}
    foreach ($name in $names) { $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
    try {
        $env:REFLEXMESH_CHROME = $chrome.FullName
        Remove-Item Env:REFLEXMESH_CHROME_NO_SANDBOX -ErrorAction SilentlyContinue
        $env:ANONYMIZED_TELEMETRY = 'false'
        $env:BROWSER_USE_CLOUD_SYNC = 'false'
        & $py -I -B (Join-Path $app 'acceptance\run_checks.py') --repeat 3
        if ($LASTEXITCODE -ne 0) { throw 'Installed browser acceptance failed (including skipped tests)' }
    } finally {
        foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
    }
    # Independently verify before re-executing candidate code, then cross-check.
    $null = Assert-Bundle
    & $py -I -B -m reflexmesh.workbench.bundle_integrity $app --expected-commit $ExpectedCommit --expected-manifest-sha256 $manifestDigest --installed
    if ($LASTEXITCODE -ne 0) { throw 'Installed integrity verifier failed' }
    $final = Assert-Bundle
    $manifest = Get-Content -LiteralPath (Join-Path $app 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    Remove-RMTestInstallation
    $owned = $false
    if ((Get-SyntheticSnapshot) -cne $snapshot) { throw 'Final uninstall changed user-data fixture' }
    Assert-InstallerUnchanged
    $pass = $true
} finally {
    if ($owned -and (Test-Path -LiteralPath $uninstall)) { Remove-RMTestInstallation }
    # Never delete actual user data. The seed exclusively created this root on
    # a disposable account. Leave it for inspection on failures or changes.
    if ($pass -and $syntheticData -and (Get-SyntheticSnapshot) -ceq $snapshot) {
        Remove-Item -LiteralPath $dataRoot -Recurse
    }
}
$result = [ordered]@{
    schema = 'reflexmesh-installed-acceptance/2'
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
    manifest_sha256 = $final.manifest_sha256
    inventory_sha256 = $final.inventory_sha256
    inventory_files = $final.inventory_files
    inventory_bytes = $final.inventory_bytes
    clean_host_requirement = [bool]$RequireCleanHost
    external_build_tools_on_path = $externalTools
    checks = @('refuse_nonempty_destination','refuse_data_destination','refuse_junction_destination','install','independent_payload_inventory','reject_extra_and_modified_payload',
               'refuse_registered_install','uninstall_preserves_data','clean_reinstall_preserves_dpapi_ledger_files',
               'installed_cli','installed_gui_smoke','dpapi','installed_browser_suite_no_skips',
               'post_runtime_payload_inventory','uninstall')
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
