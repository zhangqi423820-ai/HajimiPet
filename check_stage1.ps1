# Automated pre-delivery checks for HajimiPet-Tauri (run after every code/script change)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$failures = 0

function Check-Pass($name, $detail = "") {
  if ($detail) { Write-Host "[PASS] $name -- $detail" -ForegroundColor Green }
  else { Write-Host "[PASS] $name" -ForegroundColor Green }
}
function Check-Fail($name, $detail) {
  Write-Host "[FAIL] $name -- $detail" -ForegroundColor Red
  $script:failures++
}

# 1. BAT hygiene: CRLF, no UTF-8 BOM, zero unescaped parens inside if (...) echo lines
$batFiles = Get-ChildItem $root -Filter "*.bat" -File
foreach ($bat in $batFiles) {
  $bytes = [System.IO.File]::ReadAllBytes($bat.FullName)
  $hasBom = ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
  $bareLf = 0
  for ($i = 0; $i -lt $bytes.Length; $i++) {
    if ($bytes[$i] -eq 0x0A -and ($i -eq 0 -or $bytes[$i - 1] -ne 0x0D)) { $bareLf++ }
  }
  if ($hasBom -or $bareLf -gt 0) {
    Check-Fail "BAT encoding ($($bat.Name))" "hasBom=$hasBom bareLf=$bareLf (must be False / 0)"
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

# 2. Single Source of Truth for click-through & mouseleave
$mainRs = Get-Content (Join-Path $root "src-tauri\src\main.rs") -Raw -Encoding UTF8
$shimJs = Get-Content (Join-Path $root "ui\frontend\src\tauri-shim.js") -Raw -Encoding UTF8

if ($mainRs -match 'win32-cursor-leave' -and $mainRs -match 'last_in_main' -and $mainRs -match 'last_in_dock') {
  Check-Pass "Rust single-owner bounds tracking" "last_in_main / last_in_dock / win32-cursor-leave present"
} else {
  Check-Fail "Rust single-owner bounds tracking" "missing last_in_main, last_in_dock, or win32-cursor-leave"
}

if ($mainRs -match 'main_last_toggle_at') {
  Check-Fail "Rust silent ignore-mouse drop" "found main_last_toggle_at debounce drop which desyncs JS/Rust"
} else {
  Check-Pass "Rust faithful set_ignore_mouse" "no silent drop debounce"
}

if ($shimJs -match 'e\.isTrusted' -and $shimJs -match 'stopImmediatePropagation' -and $shimJs -match 'win32-cursor-leave') {
  Check-Pass "JS shim blocks native fake mouseleave" "trusted mouseleave intercepted; driven by win32-cursor-leave"
} else {
  Check-Fail "JS shim blocks native fake mouseleave" "missing trusted mouseleave guard or win32-cursor-leave listener"
}

if ($shimJs -match 'ignoreTrueTimer') {
  Check-Fail "JS shim duplicate debounce" "found ignoreTrueTimer competing with renderer.js 90ms timer"
} else {
  Check-Pass "JS shim single debounce owner" "no duplicate setIgnoreMouse timer"
}

# 3. Privacy & isolation boundary (strip // comments so explanatory docs don't false-positive)
$mainRsCode = ($mainRs -split "`n" | Where-Object { $_ -notmatch '^\s*//' }) -join "`n"
$forbidden = @("apiKey", "customHeaders", "companion_memory\.db", "workspace_memory", "ayu\.json")
$privHits = @()
foreach ($pat in $forbidden) {
  if ($mainRsCode -match $pat) { $privHits += $pat }
}
if ($privHits.Count -gt 0) {
  Check-Fail "Privacy boundary (main.rs)" "found forbidden token(s): $($privHits -join ', ')"
} else {
  Check-Pass "Privacy boundary (main.rs)" "zero sensitive field/db references"
}

# 4. Compiled artifact freshness
$exe = Join-Path $root "src-tauri\target\release\hajimi-pet-tauri.exe"
if (Test-Path $exe) {
  $exeItem = Get-Item $exe
  $rsTime = (Get-Item (Join-Path $root "src-tauri\src\main.rs")).LastWriteTime
  $shimTime = (Get-Item (Join-Path $root "ui\frontend\src\tauri-shim.js")).LastWriteTime
  $exeMB = [math]::Round($exeItem.Length / 1MB, 2)
  if ($exeItem.LastWriteTime -lt $rsTime -or $exeItem.LastWriteTime -lt $shimTime) {
    Check-Fail "Release binary freshness" "hajimi-pet-tauri.exe ($exeMB MB) is older than main.rs or tauri-shim.js -- rebuild required"
  } else {
    Check-Pass "Release binary freshness" "$exeMB MB, up to date with main.rs & tauri-shim.js"
  }
} else {
  Check-Fail "Release binary freshness" "missing $exe"
}

# 5. Live HajimiPet original index.html / dock.html untouched (no tauri-shim leak)
$liveRoot = Join-Path (Split-Path -Parent $root) "HajimiPet"
$origIndex = Join-Path $liveRoot "frontend\src\index.html"
$origDock = Join-Path $liveRoot "frontend\src\dock.html"
if ((Select-String -Path $origIndex, $origDock -Pattern "tauri-shim" -Quiet)) {
  Check-Fail "Source isolation" "tauri-shim leaked into live HajimiPet directory!"
} else {
  Check-Pass "Source isolation" "live HajimiPet index.html & dock.html untouched"
}

Write-Host ""
if ($failures -gt 0) {
  Write-Host "Result: $failures check(s) FAILED." -ForegroundColor Red
  exit 1
} else {
  Write-Host "Result: All checks PASSED." -ForegroundColor Green
  exit 0
}
