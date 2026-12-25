# Sync verbatim non-sensitive UI & assets from live HajimiPet (READ-ONLY source)
$ErrorActionPreference = "Stop"
$dstRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$srcRoot = Join-Path (Split-Path -Parent $dstRoot) "HajimiPet"

$uiSrc = Join-Path $dstRoot "ui\frontend\src"
$coreDst = Join-Path $dstRoot "ui\assets\core"
$fontsDst = Join-Path $dstRoot "ui\assets\fonts"
$iconsDst = Join-Path $dstRoot "ui\assets\icons"
$shadersDst = Join-Path $dstRoot "ui\assets\shaders"
$tauriIcons = Join-Path $dstRoot "src-tauri\icons"

New-Item -ItemType Directory -Force -Path $uiSrc, $coreDst, $fontsDst, $iconsDst, $shadersDst, $tauriIcons | Out-Null

# Copy verbatim frontend modules (never touch tauri-shim.js or texture-cap.js)
$verbatimFiles = @(
  "style.css",
  "renderer.js",
  "font-loader.js",
  "avatar-profile.js",
  "avatar-director.js",
  "live2d-cubism5.bundle.js"
)
foreach ($f in $verbatimFiles) {
  Copy-Item -Force (Join-Path $srcRoot "frontend\src\$f") (Join-Path $uiSrc $f)
}

# Copy all 16 HTML windows and inject tauri-shim.js before the first <script tag.
# In index.html ONLY, also inject texture-cap.js immediately after tauri-shim.js and before live2dcubismcore.min.js.
$htmlFiles = Get-ChildItem -Path (Join-Path $srcRoot "frontend\src") -Filter "*.html" -File | Sort-Object Name
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$shimTag = '<script src="./tauri-shim.js"></script>'
$texCapTag = '<script src="./texture-cap.js"></script>'

foreach ($item in $htmlFiles) {
  $html = $item.Name
  $raw = Get-Content -Raw -Encoding UTF8 $item.FullName
  $patched = $raw

  if ($html -eq "index.html") {
    # Remove any prior injected tags so re-running sync_ui.ps1 stays idempotent
    $inject = "$shimTag`r`n  $texCapTag"
    if ($patched -notmatch 'tauri-shim\.js') {
      $idx = $patched.IndexOf("<script")
      if ($idx -ge 0) {
        $patched = $patched.Substring(0, $idx) + "$inject`r`n  " + $patched.Substring($idx)
      } else {
        $patched = $patched + "`r`n$inject`r`n"
      }
    } elseif ($patched -notmatch 'texture-cap\.js') {
      $patched = $patched -replace ([regex]::Escape($shimTag)), "$shimTag`r`n  $texCapTag"
    }
  } else {
    if ($patched -notmatch 'tauri-shim\.js') {
      $idx = $patched.IndexOf("<script")
      if ($idx -ge 0) {
        $patched = $patched.Substring(0, $idx) + "$shimTag`r`n  " + $patched.Substring($idx)
      } else {
        $patched = $patched + "`r`n$shimTag`r`n"
      }
    }
  }

  [System.IO.File]::WriteAllText((Join-Path $uiSrc $html), $patched, $utf8NoBom)
}

# Copy offline core, font, tray icons, and Live2D shaders
Copy-Item -Force (Join-Path $srcRoot "assets\core\live2dcubismcore.min.js") (Join-Path $coreDst "live2dcubismcore.min.js")
Copy-Item -Force (Join-Path $srcRoot "assets\fonts\Yozai-Medium.ttf") (Join-Path $fontsDst "Yozai-Medium.ttf")
Copy-Item -Force (Join-Path $srcRoot "assets\icons\tray.ico") (Join-Path $iconsDst "tray.ico")
Copy-Item -Force (Join-Path $srcRoot "assets\icons\tray.png") (Join-Path $iconsDst "tray.png")
Copy-Item -Force (Join-Path $srcRoot "assets\icons\tray.ico") (Join-Path $tauriIcons "icon.ico")
Copy-Item -Force (Join-Path $srcRoot "assets\icons\tray.png") (Join-Path $tauriIcons "icon.png")

$shadersSrc = Join-Path $srcRoot "assets\shaders"
if (Test-Path $shadersSrc) {
  Copy-Item -Force (Join-Path $shadersSrc "*") $shadersDst
}

Write-Host "[sync_ui] 完成：已从 HajimiPet 只读同步 $($htmlFiles.Count) 个 HTML 窗口、6 个前端脚本/样式与全部离线资源（原项目未做任何修改）。"
