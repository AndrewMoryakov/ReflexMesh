# Trusted acceptance-host verifier. Do not execute code from the candidate
# until its complete installed payload has been compared with the build anchor.
function Read-RMAnchoredMetadata {
    param([string]$Path, [string]$Expected, [long]$MaxBytes)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Length -gt $MaxBytes -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.LinkType) {
        throw 'Unsafe or oversized bundle metadata'
    }
    # Hash and parse the same bytes (no hash/read split).
    $raw = [IO.File]::ReadAllBytes($item.FullName)
    if ($raw.Length -gt $MaxBytes) { throw 'Oversized bundle metadata' }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = [BitConverter]::ToString($sha.ComputeHash($raw)).Replace('-', '').ToLowerInvariant() }
    finally { $sha.Dispose() }
    if ($digest -cne $Expected) { throw 'Bundle metadata digest mismatch' }
    $json = [Text.UTF8Encoding]::new($false, $true).GetString($raw)
    return ($json | ConvertFrom-Json)
}

function Test-ReflexMeshBundle {
    param(
        [Parameter(Mandatory = $true)][string]$Bundle,
        [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{40}$')][string]$ExpectedCommit,
        [Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{64}$')][string]$ExpectedManifestSha256
    )
    $ErrorActionPreference = 'Stop'
    $root = Get-Item -LiteralPath $Bundle -Force
    if (-not $root.PSIsContainer -or ($root.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Bundle is not a regular directory'
    }
    # Walk without following links. Use the actual discovered relative paths,
    # never resolve an inventory-supplied path into the host filesystem.
    $files = [Collections.Generic.Dictionary[string,IO.FileInfo]]::new([StringComparer]::Ordinal)
    $dirs = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    $queue = [Collections.Generic.Stack[IO.DirectoryInfo]]::new()
    $queue.Push($root)
    while ($queue.Count) {
        $dir = $queue.Pop()
        foreach ($item in Get-ChildItem -LiteralPath $dir.FullName -Force) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.LinkType) { throw 'Linked/reparse entry in payload' }
            $rel = $item.FullName.Substring($root.FullName.TrimEnd('\').Length + 1).Replace('\','/')
            if (-not $seen.Add($rel)) { throw 'Case-colliding payload names' }
            if ($item.PSIsContainer) {
                [void]$dirs.Add($rel)
                $queue.Push($item)
            } else {
                $files.Add($rel, $item)
            }
        }
    }
    foreach ($name in @('manifest.json', 'inventory.json', 'unins000.exe', 'unins000.dat')) {
        if (-not $files.ContainsKey($name)) { throw "Required installed metadata missing: $name" }
    }
    $manifestPath = $files['manifest.json'].FullName
    $manifestHash = $ExpectedManifestSha256
    $manifest = Read-RMAnchoredMetadata -Path $manifestPath -Expected $manifestHash -MaxBytes 4194304
    if ($manifest.schema -cne 'reflexmesh-bundle-manifest/2' -or
        $manifest.source_commit -cne $ExpectedCommit -or $manifest.platform -cne 'windows-x64' -or
        $manifest.bundled_browser -ne $true) { throw 'Wrong installed manifest identity' }
    $inventoryPath = $files['inventory.json'].FullName
    $inventoryHash = $manifest.inventory_sha256
    if ($inventoryHash -cnotmatch '^[a-f0-9]{64}$') { throw 'Invalid inventory digest' }
    $inventory = Read-RMAnchoredMetadata -Path $inventoryPath -Expected $inventoryHash -MaxBytes 67108864
    if ($inventory.schema -cne 'reflexmesh-bundle-inventory/1') { throw 'Unexpected inventory schema' }
    foreach ($name in @('manifest.json', 'inventory.json', 'unins000.exe', 'unins000.dat', 'unins000.msg')) {
        [void]$files.Remove($name)
    }
    if ($files.Count -ne @($inventory.files).Count -or $dirs.Count -ne @($inventory.directories).Count -or
        $files.Count -ne $manifest.inventory_files) { throw 'Missing or unexpected installed payload entries' }
    foreach ($name in $inventory.directories) {
        if (-not $dirs.Remove([string]$name)) { throw 'Missing, duplicate or wrong-case directory in payload' }
    }
    $bytes = 0L
    foreach ($entry in $inventory.files) {
        if (-not $files.ContainsKey([string]$entry.path)) { throw 'Missing, duplicate or wrong-case file in payload' }
        $file = $files[[string]$entry.path]
        if ($entry.size -ne $file.Length -or $entry.sha256 -cne
            (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()) {
            throw "Payload integrity check failed: $($entry.path)"
        }
        $bytes += $file.Length
        [void]$files.Remove([string]$entry.path)
    }
    if ($files.Count -or $dirs.Count -or $bytes -ne $manifest.inventory_bytes) {
        throw 'Inventory coverage or size mismatch'
    }
    if ((Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $manifestHash -or
        (Get-FileHash -LiteralPath $inventoryPath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $inventoryHash) {
        throw 'Bundle metadata changed while verifying payload'
    }
    return [ordered]@{
        manifest_sha256 = $manifestHash
        inventory_sha256 = $inventoryHash
        inventory_files = $manifest.inventory_files
        inventory_bytes = $bytes
    }
}
