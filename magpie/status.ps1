# Read only bridge counters. Never load the journal, Alpha settings, or device and pairing files.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function Read-BridgeRecord([string]$Path, [bool]$Sealed) {
    if (![IO.File]::Exists($Path)) {return $null}
    $file = [IO.FileInfo]::new($Path)
    $limit = if ($Sealed -and $file.Name -in 'maintenance.dpapi','ruri-inbox.dpapi') {8MB} else {1MB}
    if ($file.Length -gt $limit -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'file'}
    $stream = $file.Open('Open','Read',([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
    try {
        if ($stream.Length -gt $limit) {throw 'size'}
        $reader = [IO.BinaryReader]::new($stream)
        $raw = $reader.ReadBytes([int]$stream.Length)
    } finally { $stream.Dispose() }
    if ($Sealed) {
        $raw = [Security.Cryptography.ProtectedData]::Unprotect($raw, $null, 'CurrentUser')
    }
    $data = [Text.Encoding]::UTF8.GetString($raw).TrimStart([char]0xfeff) | ConvertFrom-Json
    if (!$Sealed) {return $data}
    if ($data.kind -cne $file.Name) {throw 'kind'}
    return $data.value
}

function Get-ReadTime($Item) {
    if ($null -eq $Item) {return $null}
    return @{at=$Item.at; ok=$Item.ok; incomplete=$Item.incomplete; hasMore=$Item.hasMore; pending=$Item.pending}
}

try {
    $run = [Microsoft.Win32.Registry]::GetValue('HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run','MuseAlphaReadOnlyV3',$null)
    if (!$run) { '{"state":"absent"}'; exit 0 }
    if ($run -notmatch '^"([A-Za-z]:\\[^"]+)\\outputs\\data\\Muse-Alpha-V13-Release\\app-V\d+-local\\Liuli\.exe" --tray$') {throw 'layout'}
    $root = $Matches[1]
    $private = Join-Path $root 'outputs\data\Muse-Alpha-V13-Release\private'
    $tray = Read-BridgeRecord (Join-Path $root 'temp\Muse-Alpha-V3\status.json') $false
    Add-Type -AssemblyName System.Security
    $health = Read-BridgeRecord (Join-Path $private 'health.dpapi') $true
    $snapshot = @{
        state='ok'
        paused=([IO.File]::Exists((Join-Path $private 'disabled')) -or $tray.paused -eq $true -or $health.paused -eq $true)
        tray=@{at=$tray.updated; live=($tray.release -ceq '14' -and $tray.stream -ceq 'LIVE' -and $tray.reviewSource -ceq 'scheduled' -and $tray.delivery -ceq 'event+fallback')}
        alerts=Get-ReadTime $tray.digestReads.alerts
        daily=Get-ReadTime $tray.digestReads.daily
        review=@{}
    }
    foreach ($field in 'time','alpha','muse','scheduled_ready','analysis_only','immediate','route_unavailable','magpie_online','waiting','grouping','privacy_retry','gaps','send_unknown','wake_pending','privacy_processed','privacy_errors','incomplete') {
        $val = $health.$field
        if ($val -is [bool] -or $val -is [int] -or $val -is [long]) {$snapshot.review[$field] = $val}
    }
    $snapshot.review.running = $health.stage -ceq 'online'
    try {
        $care = Read-BridgeRecord (Join-Path $private 'maintenance.dpapi') $true
        $manual = !$care.inbox
        if ($manual) { $care = Read-BridgeRecord (Join-Path $private 'ruri-inbox.dpapi') $true }
        if ($care.inbox) {
            $inbox=$care.inbox
            $counts=@{pending=0; reported=0; existing=0; internal=0; continued=0; unknown=0}
            $now=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
            if ($inbox.returns) {
                foreach ($property in $inbox.returns.psobject.Properties) {
                    $row=$property.Value
                    if ($row.continued -is [bool] -and $row.continued) { $counts.continued++; continue }
                    $key=[string]$row.state
                    if (!$counts.ContainsKey($key) -or ($key -eq 'pending' -and $now - $row.at -ge 600)) {$key='unknown'}
                    $counts[$key]++
                }
            }
            $snapshot.care=@{manual=$manual; at=$inbox.checked; answered=$inbox.answered; received=$inbox.received;
                uncertain=$inbox.uncertain; error=[bool]$inbox.error; counts=$counts;
                enabled=($care.enabled -eq $true -and ![IO.File]::Exists((Join-Path $private 'maintenance.off')))}
            try {
                $last = Read-BridgeRecord (Join-Path $private 'discussion-status.dpapi') $true
                if ($last.status -ceq 'subscribed' -and ($last.at -is [long] -or $last.at -is [int])) {
                    $snapshot.care.lastSubscription=$last.at
                }
            } catch { $snapshot.care.error=$true }
        }
    } catch { $snapshot.care=@{error=$true} }
    $snapshot | ConvertTo-Json -Compress -Depth 5
} catch { '{"state":"unavailable"}' }
