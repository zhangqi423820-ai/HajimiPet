# Automated Stage 2 verification for HajimiPet-Tauri
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$liveSrc = Join-Path (Split-Path -Parent $root) "HajimiPet\frontend\src"
$uiSrc = Join-Path $root "ui\frontend\src"
$failures = 0

function Check-Pass($name, $detail = "") {
  if ($detail) { Write-Host "[PASS] $name -- $detail" -ForegroundColor Green }
  else { Write-Host "[PASS] $name" -ForegroundColor Green }
}
function Check-Fail($name, $detail) {
  Write-Host "[FAIL] $name -- $detail" -ForegroundColor Red
  $script:failures++
}

# 1. All 16 HTML windows synced & inject tauri-shim.js; index.html also injects texture-cap.js before live2dcubismcore
$liveHtmls = Get-ChildItem -Path $liveSrc -Filter "*.html" -File | Sort-Object Name
$uiHtmls = Get-ChildItem -Path $uiSrc -Filter "*.html" -File | Sort-Object Name
if ($liveHtmls.Count -ne 16) {
  Check-Fail "Live HTML window count" "expected 16, got $($liveHtmls.Count)"
} else {
  $missingHtml = @()
  $missingShim = @()
  foreach ($h in $liveHtmls) {
    $dst = Join-Path $uiSrc $h.Name
    if (-not (Test-Path $dst)) {
      $missingHtml += $h.Name
    } else {
      $raw = Get-Content -Raw -Encoding UTF8 $dst
      if ($raw -notmatch 'src="\./tauri-shim\.js"') {
        $missingShim += $h.Name
      }
    }
  }
  if ($missingHtml.Count -eq 0 -and $missingShim.Count -eq 0 -and $uiHtmls.Count -eq 16) {
    Check-Pass "All 16 HTML windows synced + tauri-shim.js injected" "16/16 present and patched"
  } else {
    Check-Fail "HTML sync / shim injection" "uiCount=$($uiHtmls.Count) missingHtml=$($missingHtml -join ',') missingShim=$($missingShim -join ',')"
  }
}

$uiIndexPath = Join-Path $uiSrc "index.html"
if (Test-Path $uiIndexPath) {
  $idxRaw = Get-Content -Raw -Encoding UTF8 $uiIndexPath
  $pShim = $idxRaw.IndexOf("tauri-shim.js")
  $pTex = $idxRaw.IndexOf("texture-cap.js")
  $pCore = $idxRaw.IndexOf("live2dcubismcore.min.js")
  if ($pShim -ge 0 -and $pTex -gt $pShim -and $pCore -gt $pTex) {
    Check-Pass "index.html script order" "tauri-shim.js < texture-cap.js < live2dcubismcore.min.js"
  } else {
    Check-Fail "index.html script order" "positions shim=$pShim texCap=$pTex core=$pCore"
  }
} else {
  Check-Fail "index.html script order" "missing $uiIndexPath"
}

# 2. All 141 hajimiAPI members from preload.js exist in tauri-shim.js
$preloadRaw = Get-Content -Raw -Encoding UTF8 (Join-Path $liveSrc "preload.js")
$shimPath = Join-Path $uiSrc "tauri-shim.js"
$shimRaw = Get-Content -Raw -Encoding UTF8 $shimPath

$apiMatch = [regex]::Match($preloadRaw, 'contextBridge\.exposeInMainWorld\("hajimiAPI",\s*\{([\s\S]*?)\r?\n\}\);')
if (-not $apiMatch.Success) {
  Check-Fail "preload.js hajimiAPI parse" "could not locate exposeInMainWorld block"
} else {
  $preloadMembers = [regex]::Matches($apiMatch.Groups[1].Value, '(?m)^\s{2}([a-zA-Z0-9_]+)\s*:') | ForEach-Object { $_.Groups[1].Value }
  $missingMembers = @()
  foreach ($m in $preloadMembers) {
    if ($shimRaw -notmatch "(?m)^\s{4}$([regex]::Escape($m))\s*:") {
      $missingMembers += $m
    }
  }
  if ($missingMembers.Count -eq 0 -and $preloadMembers.Count -eq 141) {
    Check-Pass "All 141 hajimiAPI members in tauri-shim.js" "141/141 covered"
  } else {
    Check-Fail "hajimiAPI coverage" "preload=$($preloadMembers.Count) missing=$($missingMembers.Count): $($missingMembers -join ', ')"
  }
}

# 3. Every invoke / safeInvoke / invokeWithResult command in tauri-shim.js is registered in src-tauri/src/*.rs
$rsFiles = Get-ChildItem -Path (Join-Path $root "src-tauri\src") -Filter "*.rs" -File
$rsCombined = ($rsFiles | ForEach-Object { Get-Content -Raw -Encoding UTF8 $_.FullName }) -join "`n"
$handlerMatches = [regex]::Matches($rsCombined, 'generate_handler!\[([\s\S]*?)\]')
$registeredCmds = [System.Collections.Generic.HashSet[string]]::new()
foreach ($hm in $handlerMatches) {
  $body = $hm.Groups[1].Value
  $body = [regex]::Replace($body, '//[^\r\n]*', '')
  foreach ($cm in [regex]::Matches($body, '\b([a-z][a-z0-9_]*)\b')) {
    [void]$registeredCmds.Add($cm.Groups[1].Value)
  }
}
$shimCmds = [System.Collections.Generic.HashSet[string]]::new()
foreach ($sm in [regex]::Matches($shimRaw, '(?:safeInvoke|invokeWithResult|\binvoke)\(\s*"([a-z][a-z0-9_]*)"')) {
  [void]$shimCmds.Add($sm.Groups[1].Value)
}
$unregistered = @($shimCmds | Where-Object { -not $registeredCmds.Contains($_) } | Sort-Object)
if ($unregistered.Count -eq 0 -and $shimCmds.Count -gt 0) {
  Check-Pass "Rust command registration parity" "$($shimCmds.Count) shim cmds all registered ($($registeredCmds.Count) total in generate_handler!)"
} else {
  Check-Fail "Rust command registration parity" "missing $($unregistered.Count): $($unregistered -join ', ')"
}

# 4. Single Source of Truth invariants
$mainRs = Get-Content -Raw -Encoding UTF8 (Join-Path $root "src-tauri\src\main.rs")
if ($rsCombined -match 'win32-cursor-leave' -and $rsCombined -match 'last_in_main' -and $rsCombined -match 'last_in_dock') {
  Check-Pass "Rust single-owner bounds tracking" "last_in_main / last_in_dock / win32-cursor-leave present"
} else {
  Check-Fail "Rust single-owner bounds tracking" "missing required bounds tracking identifiers"
}
if ($rsCombined -match 'main_last_toggle_at') {
  Check-Fail "Rust silent ignore-mouse drop" "found main_last_toggle_at"
} else {
  Check-Pass "Rust faithful set_ignore_mouse" "no silent drop debounce"
}
if ($shimRaw -match 'e\.isTrusted' -and $shimRaw -match 'stopImmediatePropagation' -and $shimRaw -match 'win32-cursor-leave') {
  Check-Pass "JS shim blocks native fake mouseleave" "trusted mouseleave intercepted; driven by win32-cursor-leave"
} else {
  Check-Fail "JS shim blocks native fake mouseleave" "missing trusted mouseleave guard or win32-cursor-leave listener"
}
if ($shimRaw -match 'ignoreTrueTimer') {
  Check-Fail "JS shim duplicate debounce" "found ignoreTrueTimer"
} else {
  Check-Pass "JS shim single debounce owner" "no duplicate setIgnoreMouse timer"
}

# 5. BAT hygiene
$batFiles = Get-ChildItem $root -Filter "*.bat" -File
foreach ($bat in $batFiles) {
  $bytes = [System.IO.File]::ReadAllBytes($bat.FullName)
  $hasBom = ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
  $bareLf = 0
  for ($i = 0; $i -lt $bytes.Length; $i++) {
    if ($bytes[$i] -eq 0x0A -and ($i -eq 0 -or $bytes[$i - 1] -ne 0x0D)) { $bareLf++ }
  }
  if ($hasBom -or $bareLf -gt 0) {
    Check-Fail "BAT encoding ($($bat.Name))" "hasBom=$hasBom bareLf=$bareLf"
  } else {
    Check-Pass "BAT encoding ($($bat.Name))" "CRLF clean, no BOM"
  }
  $lines = Get-Content $bat.FullName -Encoding UTF8
  $inIfBlock = $false
  $badParen = @()
  for ($ln = 0; $ln -lt $lines.Count; $ln++) {
    $t = $lines[$ln].Trim()
    if ($t -match '^if\s+.*\(\s*$') { $inIfBlock = $true; continue }
    if ($inIfBlock -and $t -match '^\)\s*(else\s*\()?\s*$') {
      if ($t -notmatch 'else\s*\(') { $inIfBlock = $false }
      continue
    }
    if ($inIfBlock -and $t -match '^echo\s' -and ($t -match '(?<!\^)\(' -or $t -match '(?<!\^)\)')) {
      $badParen += "L$($ln + 1): $t"
    }
  }
  if ($badParen.Count -gt 0) {
    Check-Fail "BAT if-block parens ($($bat.Name))" ($badParen -join "; ")
  } else {
    Check-Pass "BAT if-block parens ($($bat.Name))" "no unescaped parens in echo inside if(...)"
  }
}

# 6. Privacy boundary across all src-tauri/src/*.rs (excluding comment lines)
$rsCode = (($rsCombined -split "`n") | Where-Object { $_ -notmatch '^\s*//' }) -join "`n"
$forbidden = @("apiKey", "customHeaders", "companion_memory\.db", "workspace_memory", "ayu\.json")
$privHits = @($forbidden | Where-Object { $rsCode -match $_ })
if ($privHits.Count -gt 0) {
  Check-Fail "Privacy boundary (src-tauri/src/*.rs)" "found forbidden token(s): $($privHits -join ', ')"
} else {
  Check-Pass "Privacy boundary (src-tauri/src/*.rs)" "zero sensitive field/db references"
}

# 7. Release binary freshness against all src-tauri/src/*.rs, tauri-shim.js, and texture-cap.js
$exe = Join-Path $root "src-tauri\target\release\hajimi-pet-tauri.exe"
if (Test-Path $exe) {
  $exeTime = (Get-Item $exe).LastWriteTime
  $exeMB = [math]::Round((Get-Item $exe).Length / 1MB, 2)
  $watchItems = @($rsFiles) + @(Get-Item $shimPath)
  $texCapPath = Join-Path $uiSrc "texture-cap.js"
  if (Test-Path $texCapPath) { $watchItems += Get-Item $texCapPath }
  $newer = @($watchItems | Where-Object { $_.LastWriteTime -gt $exeTime })
  if ($newer.Count -gt 0) {
    Check-Fail "Release binary freshness" "exe ($exeMB MB) older than: $($newer.Name -join ', ')"
  } else {
    Check-Pass "Release binary freshness" "$exeMB MB, up to date with all .rs / tauri-shim.js / texture-cap.js"
  }
} else {
  Check-Fail "Release binary freshness" "missing $exe"
}

# 8. Live HajimiPet isolation (no tauri-shim / texture-cap leak into any live HTML)
$leaks = @()
foreach ($h in $liveHtmls) {
  if (Select-String -Path $h.FullName -Pattern "tauri-shim|texture-cap" -Quiet) {
    $leaks += $h.Name
  }
}
if ($leaks.Count -gt 0) {
  Check-Fail "Source isolation" "shim/texcap leaked into live HajimiPet: $($leaks -join ', ')"
} else {
  Check-Pass "Source isolation" "all 16 live HajimiPet HTML files untouched"
}

# 9. Win32 frameless guard: forbid tao set_ignore_cursor_events / set_always_on_top / .show() / .hide() outside win32_ops #[cfg(not(windows))] fallback
$rsNonOps = ($rsFiles | Where-Object { $_.Name -ne "win32_ops.rs" } | ForEach-Object { Get-Content $_.FullName -Raw -Encoding UTF8 }) -join "`n"
$rsNonOpsCode = (($rsNonOps -split "`n") | Where-Object { $_ -notmatch '^\s*//' }) -join "`n"
$taoFrameCalls = @()
if ($rsCode -match '\.set_ignore_cursor_events\(') { $taoFrameCalls += ".set_ignore_cursor_events(" }
if ($rsCode -match '\.set_always_on_top\(') { $taoFrameCalls += ".set_always_on_top(" }
if ($rsNonOpsCode -match '\.(show|hide)\(') { $taoFrameCalls += ".show()/.hide()" }
if ($taoFrameCalls.Count -gt 0) {
  Check-Fail "Win32 frameless guard" "found tao calls that restore WS_CAPTION: $($taoFrameCalls -join ', ') -- use win32_ops::set_click_through / set_topmost / show_frameless / hide_frameless"
} elseif ($rsCode -notmatch 'strip_native_frame\(') {
  Check-Fail "Win32 frameless guard" "missing strip_native_frame() calls"
} else {
  Check-Pass "Win32 frameless guard" "pure Win32 style/show/hide helpers only; zero tao WS_CAPTION regressions"
}

Write-Host ""
if ($failures -gt 0) {
  Write-Host "Result: $failures check(s) FAILED." -ForegroundColor Red
  exit 1
} else {
  Write-Host "Result: All checks PASSED." -ForegroundColor Green
  exit 0
}
