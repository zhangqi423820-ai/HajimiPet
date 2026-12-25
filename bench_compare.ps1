param(
    [ValidateSet('Scan', 'LaunchTauri', 'All')]
    [string]$Mode = 'Scan',
    [int]$WarmupSeconds = 10,
    [string]$TauriExe = (Join-Path $PSScriptRoot 'src-tauri\target\release\hajimi-pet-tauri.exe'),
    [string]$ElectronRoot = (Join-Path (Split-Path -Parent $PSScriptRoot) 'HajimiPet'),
    [string]$TauriRoot = $PSScriptRoot,
    [switch]$IncludeAssets,
    [switch]$Json
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-BytesMB {
    param([double]$Bytes)
    return [math]::Round($Bytes / 1MB, 2)
}

function Get-SubprocessType {
    param([string]$CmdLine, [bool]$IsHost)
    if ($IsHost) { return 'host' }
    if (-not $CmdLine) { return 'unknown' }
    if ($CmdLine -match '--type=([a-zA-Z0-9\-_]+)') {
        $t = $Matches[1]
        if ($t -eq 'utility' -and $CmdLine -match '--utility-sub-type=([a-zA-Z0-9\._]+)') {
            return "utility ($($Matches[1]))"
        }
        return $t
    }
    return 'browser'
}

function Get-SubprocessBucket {
    param([string]$TypeLabel)
    if ($TypeLabel -eq 'host') { return 'host' }
    if ($TypeLabel -eq 'browser') { return 'browser' }
    if ($TypeLabel -eq 'gpu-process') { return 'gpu-process' }
    if ($TypeLabel -eq 'renderer') { return 'renderer' }
    if ($TypeLabel -like 'utility*') { return 'utility' }
    if ($TypeLabel -like 'crashpad*') { return 'crashpad' }
    return 'other'
}

function Get-ProcessTreeReport {
    param(
        [string]$Label,
        [array]$RootProcs,
        [array]$AllProcs
    )
    if (-not $RootProcs -or $RootProcs.Count -eq 0) {
        return [PSCustomObject]@{
            Label          = $Label
            Running        = $false
            ProcessCount   = 0
            HostWorkingMB  = 0
            HostPrivateMB  = 0
            ChildCount     = 0
            ChildWorkingMB = 0
            ChildPrivateMB = 0
            TotalWorkingMB = 0
            TotalPrivateMB = 0
            ByBucket       = @()
            Processes      = @()
        }
    }

    $byParent = @{}
    foreach ($p in $AllProcs) {
        $ppid = [int]$p.ParentProcessId
        if (-not $byParent.ContainsKey($ppid)) {
            $byParent[$ppid] = New-Object System.Collections.Generic.List[object]
        }
        $byParent[$ppid].Add($p)
    }

    $visited = @{}
    $queue = New-Object System.Collections.Generic.Queue[int]
    $rootSet = @{}
    foreach ($r in $RootProcs) {
        $pidInt = [int]$r.ProcessId
        if (-not $visited.ContainsKey($pidInt)) {
            $visited[$pidInt] = $r
            $rootSet[$pidInt] = $true
            $queue.Enqueue($pidInt)
        }
    }

    while ($queue.Count -gt 0) {
        $cur = $queue.Dequeue()
        if ($byParent.ContainsKey($cur)) {
            foreach ($child in $byParent[$cur]) {
                $cpid = [int]$child.ProcessId
                if (-not $visited.ContainsKey($cpid)) {
                    $visited[$cpid] = $child
                    $queue.Enqueue($cpid)
                }
            }
        }
    }

    $rows = New-Object System.Collections.Generic.List[object]
    foreach ($entry in $visited.Values) {
        $pidInt = [int]$entry.ProcessId
        $isHost = $rootSet.ContainsKey($pidInt)
        $cmd = [string]$entry.CommandLine
        $typeLabel = Get-SubprocessType -CmdLine $cmd -IsHost $isHost
        $bucket = Get-SubprocessBucket -TypeLabel $typeLabel
        $wsMB = Get-BytesMB ([double]$entry.WorkingSetSize)
        $privMB = Get-BytesMB ([double]$entry.PrivatePageCount)
        $rows.Add([PSCustomObject]@{
            PID       = $pidInt
            PPID      = [int]$entry.ParentProcessId
            Name      = [string]$entry.Name
            Bucket    = $bucket
            Type      = $typeLabel
            WorkingMB = $wsMB
            PrivateMB = $privMB
        })
    }

    $orderedRows = @($rows | Sort-Object @{E = { switch ($_.Bucket) { 'host' { 0 } 'browser' { 1 } 'gpu-process' { 2 } 'renderer' { 3 } 'utility' { 4 } 'crashpad' { 5 } default { 6 } } }}, PID)

    $hostRows = @($orderedRows | Where-Object { $_.Bucket -eq 'host' })
    $childRows = @($orderedRows | Where-Object { $_.Bucket -ne 'host' })

    $hostWs = [math]::Round((($hostRows | Measure-Object WorkingMB -Sum).Sum), 2)
    $hostPriv = [math]::Round((($hostRows | Measure-Object PrivateMB -Sum).Sum), 2)
    $childWs = [math]::Round((($childRows | Measure-Object WorkingMB -Sum).Sum), 2)
    $childPriv = [math]::Round((($childRows | Measure-Object PrivateMB -Sum).Sum), 2)
    $totalWs = [math]::Round($hostWs + $childWs, 2)
    $totalPriv = [math]::Round($hostPriv + $childPriv, 2)

    $bucketSummary = @($orderedRows | Group-Object Bucket | ForEach-Object {
        [PSCustomObject]@{
            Bucket    = $_.Name
            Count     = $_.Count
            WorkingMB = [math]::Round((($_.Group | Measure-Object WorkingMB -Sum).Sum), 2)
            PrivateMB = [math]::Round((($_.Group | Measure-Object PrivateMB -Sum).Sum), 2)
        }
    } | Sort-Object @{E = { switch ($_.Bucket) { 'host' { 0 } 'browser' { 1 } 'gpu-process' { 2 } 'renderer' { 3 } 'utility' { 4 } 'crashpad' { 5 } default { 6 } } }})

    return [PSCustomObject]@{
        Label          = $Label
        Running        = $true
        ProcessCount   = $orderedRows.Count
        HostWorkingMB  = $hostWs
        HostPrivateMB  = $hostPriv
        ChildCount     = $childRows.Count
        ChildWorkingMB = $childWs
        ChildPrivateMB = $childPriv
        TotalWorkingMB = $totalWs
        TotalPrivateMB = $totalPriv
        ByBucket       = $bucketSummary
        Processes      = $orderedRows
    }
}

function Write-TreeReportText {
    param([PSCustomObject]$Report)
    Write-Output "=== $($Report.Label) ==="
    if (-not $Report.Running) {
        Write-Output "  Status: not running"
        return
    }
    Write-Output ("  Total tree: {0} processes | WorkingSet={1:N2} MB | Private={2:N2} MB" -f $Report.ProcessCount, $Report.TotalWorkingMB, $Report.TotalPrivateMB)
    Write-Output ("  Host only : WorkingSet={0:N2} MB | Private={1:N2} MB" -f $Report.HostWorkingMB, $Report.HostPrivateMB)
    Write-Output ("  Children  : {0} processes | WorkingSet={1:N2} MB | Private={2:N2} MB" -f $Report.ChildCount, $Report.ChildWorkingMB, $Report.ChildPrivateMB)
    Write-Output "  --- Breakdown by --type= ---"
    foreach ($b in $Report.ByBucket) {
        Write-Output ("    {0,-12} count={1,-2} WorkingSet={2,8:N2} MB | Private={3,8:N2} MB" -f $b.Bucket, $b.Count, $b.WorkingMB, $b.PrivateMB)
    }
    Write-Output "  --- Individual processes ---"
    foreach ($p in $Report.Processes) {
        Write-Output ("    PID={0,-6} PPID={1,-6} {2,-20} WS={3,8:N2} MB  Priv={4,8:N2} MB  {5}" -f $p.PID, $p.PPID, $p.Name, $p.WorkingMB, $p.PrivateMB, $p.Type)
    }
}

function Get-AssetSummary {
    param([string]$TauriDir, [string]$ElecDir)
    $exePath = Join-Path $TauriDir 'src-tauri\target\release\hajimi-pet-tauri.exe'
    $tauriExeMB = if (Test-Path -LiteralPath $exePath) { Get-BytesMB (Get-Item -LiteralPath $exePath).Length } else { 0 }

    $uiDir = Join-Path $TauriDir 'ui'
    $uiBytes = 0L
    if (Test-Path -LiteralPath $uiDir) {
        $sum = (Get-ChildItem -LiteralPath $uiDir -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
        if ($sum) { $uiBytes = [int64]$sum }
    }

    $elecDistDir = Join-Path $ElecDir 'frontend\node_modules\electron\dist'
    $elecDistBytes = 0L
    if (Test-Path -LiteralPath $elecDistDir) {
        $sum = (Get-ChildItem -LiteralPath $elecDistDir -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
        if ($sum) { $elecDistBytes = [int64]$sum }
    }

    $skinsDir = Join-Path $ElecDir 'packs\skins'
    $skinRows = @()
    if (Test-Path -LiteralPath $skinsDir) {
        $skinRows = @(Get-ChildItem -LiteralPath $skinsDir -Directory -Force -ErrorAction SilentlyContinue | ForEach-Object {
            $sum = (Get-ChildItem -LiteralPath $_.FullName -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
            $cnt = (Get-ChildItem -LiteralPath $_.FullName -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object).Count
            [PSCustomObject]@{
                Skin  = $_.Name
                Files = $cnt
                MB    = Get-BytesMB ([double]($(if ($sum) { $sum } else { 0 })))
            }
        } | Sort-Object MB -Descending)
    }

    return [PSCustomObject]@{
        TauriExeMB      = $tauriExeMB
        TauriUiMB       = Get-BytesMB $uiBytes
        ElectronDistMB  = Get-BytesMB $elecDistBytes
        Skins           = $skinRows
    }
}

function Get-MetricsSummary {
    param([string]$TauriDir)
    $logPath = Join-Path $TauriDir 'logs\stage1_metrics.log'
    if (-not (Test-Path -LiteralPath $logPath)) { return $null }
    $lines = Get-Content -LiteralPath $logPath -Encoding UTF8 -ErrorAction SilentlyContinue
    $boots = @()
    $firstFrames = @()
    $fpsVals = @()
    $rssVals = @()
    foreach ($line in $lines) {
        if ($line -match '\[BOOT\] startup_ms=(\d+) rust_rss=([\d\.]+)MB') {
            $boots += [int]$Matches[1]
            $rssVals += [double]$Matches[2]
        }
        if ($line -match '\[FIRST_FRAME\].*dom_to_raf_ms=([\-\d\.]+)') {
            $firstFrames += [double]$Matches[1]
        }
        if ($line -match '\[FPS\] rust_rss=([\d\.]+)MB avg_fps=([\d\.]+)') {
            $rssVals += [double]$Matches[1]
            $fpsVals += [double]$Matches[2]
        }
    }
    $fpsSteady = @($fpsVals | Where-Object { $_ -ge 85.0 })
    return [PSCustomObject]@{
        BootCount       = $boots.Count
        StartupMinMs    = if ($boots.Count) { ($boots | Measure-Object -Minimum).Minimum } else { $null }
        StartupMaxMs    = if ($boots.Count) { ($boots | Measure-Object -Maximum).Maximum } else { $null }
        StartupAvgMs    = if ($boots.Count) { [math]::Round(($boots | Measure-Object -Average).Average, 1) } else { $null }
        FpsSampleCount  = $fpsVals.Count
        FpsMin          = if ($fpsVals.Count) { ($fpsVals | Measure-Object -Minimum).Minimum } else { $null }
        FpsMax          = if ($fpsVals.Count) { ($fpsVals | Measure-Object -Maximum).Maximum } else { $null }
        FpsAvg          = if ($fpsVals.Count) { [math]::Round(($fpsVals | Measure-Object -Average).Average, 1) } else { $null }
        RustRssMinMB    = if ($rssVals.Count) { ($rssVals | Measure-Object -Minimum).Minimum } else { $null }
        RustRssMaxMB    = if ($rssVals.Count) { ($rssVals | Measure-Object -Maximum).Maximum } else { $null }
    }
}

function Stop-TauriProcessTree {
    param([int]$HostPid)
    Stop-Process -Name 'hajimi-pet-tauri' -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 800
    # Ensure no orphan WebView2 child from this host remains
    $remaining = @(Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe'" -ErrorAction SilentlyContinue | Where-Object {
        $_.ParentProcessId -eq $HostPid -or ($_.CommandLine -match 'HajimiPet-Tauri')
    })
    foreach ($p in $remaining) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 500
}

$output = [ordered]@{
    Timestamp = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    Mode      = $Mode
}

if ($Mode -eq 'LaunchTauri') {
    if (-not (Test-Path -LiteralPath $TauriExe)) {
        throw "Tauri executable not found: $TauriExe"
    }
    $existing = @(Get-Process -Name 'hajimi-pet-tauri' -ErrorAction SilentlyContinue)
    if ($existing.Count -gt 0) {
        throw "hajimi-pet-tauri.exe is already running (PID: $($existing.Id -join ',')). Stop it first or use -Mode Scan."
    }
    $building = @(Get-Process -Name 'cargo', 'rustc' -ErrorAction SilentlyContinue)
    if ($building.Count -gt 0) {
        throw "cargo/rustc is currently running; refusing to launch Tauri exe during build."
    }

    $workDir = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $TauriExe)))
    if (-not (Test-Path -LiteralPath $workDir)) { $workDir = $TauriRoot }

    $proc = $null
    try {
        $proc = Start-Process -FilePath $TauriExe -WorkingDirectory $workDir -PassThru
        Start-Sleep -Seconds $WarmupSeconds
        $allProcs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
        $hostRows = @($allProcs | Where-Object { $_.ProcessId -eq $proc.Id -or $_.Name -eq 'hajimi-pet-tauri.exe' })
        $tauriReport = Get-ProcessTreeReport -Label "HajimiPet-Tauri (live ${WarmupSeconds}s snapshot)" -RootProcs $hostRows -AllProcs $allProcs
        $output.Tauri = $tauriReport
    } finally {
        if ($null -ne $proc) {
            Stop-TauriProcessTree -HostPid $proc.Id
        } else {
            Stop-Process -Name 'hajimi-pet-tauri' -Force -ErrorAction SilentlyContinue
        }
    }

    # Verify clean exit
    $stray = @(Get-Process -Name 'hajimi-pet-tauri' -ErrorAction SilentlyContinue)
    $output.CleanStop = ($stray.Count -eq 0)
} else {
    $allProcs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
    $tauriHosts = @($allProcs | Where-Object { $_.Name -eq 'hajimi-pet-tauri.exe' })
    $elecHosts = @($allProcs | Where-Object {
        $_.Name -eq 'electron.exe' -and
        $_.CommandLine -match 'HajimiPet' -and
        $_.CommandLine -notmatch '--type='
    })
    $output.Tauri = Get-ProcessTreeReport -Label 'HajimiPet-Tauri (running)' -RootProcs $tauriHosts -AllProcs $allProcs
    $output.Electron = Get-ProcessTreeReport -Label 'HajimiPet Electron (running)' -RootProcs $elecHosts -AllProcs $allProcs
}

if ($IncludeAssets -or $Mode -eq 'All') {
    $output.Assets = Get-AssetSummary -TauriDir $TauriRoot -ElecDir $ElectronRoot
    $output.MetricsLog = Get-MetricsSummary -TauriDir $TauriRoot
}

if ($Json) {
    $output | ConvertTo-Json -Depth 6
} else {
    Write-Output "Snapshot: $($output.Timestamp) | Mode: $($output.Mode)"
    if ($output.Contains('Tauri')) {
        Write-TreeReportText -Report $output.Tauri
    }
    if ($output.Contains('Electron')) {
        Write-TreeReportText -Report $output.Electron
    }
    if ($output.Contains('CleanStop')) {
        Write-Output ("  Clean stop verified: {0}" -f $output.CleanStop)
    }
    if ($output.Contains('Assets') -and $null -ne $output.Assets) {
        Write-Output "=== Disk Asset / Runtime Comparison ==="
        Write-Output ("  Electron runtime dist : {0:N2} MB" -f $output.Assets.ElectronDistMB)
        Write-Output ("  Tauri release exe     : {0:N2} MB (includes ui/ raw {1:N2} MB)" -f $output.Assets.TauriExeMB, $output.Assets.TauriUiMB)
        foreach ($s in $output.Assets.Skins) {
            Write-Output ("  Skin {0,-28} files={1,-4} disk={2,7:N2} MB" -f $s.Skin, $s.Files, $s.MB)
        }
    }
    if ($output.Contains('MetricsLog') -and $null -ne $output.MetricsLog) {
        $m = $output.MetricsLog
        Write-Output "=== stage1_metrics.log Summary ==="
        Write-Output ("  Boots={0} startup_ms min={1} max={2} avg={3}" -f $m.BootCount, $m.StartupMinMs, $m.StartupMaxMs, $m.StartupAvgMs)
        Write-Output ("  FPS samples={0} min={1} max={2} avg={3}" -f $m.FpsSampleCount, $m.FpsMin, $m.FpsMax, $m.FpsAvg)
        Write-Output ("  Rust host RSS min={0} MB max={1} MB" -f $m.RustRssMinMB, $m.RustRssMaxMB)
    }
}
