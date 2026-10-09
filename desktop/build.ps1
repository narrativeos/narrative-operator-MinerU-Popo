# MinerU-Popo Desktop build (Windows).
#
# Steps mirror build.sh: generate requirements-desktop.txt, stage app sources into
# src-tauri/resources/app, npm install, tauri build.
#
# Usage:
#   desktop\build.ps1                     # full build
#   $env:SKIP_TAURI_BUILD=1; desktop\build.ps1   # stage resources only (for dev)
$ErrorActionPreference = "Stop"

$DesktopDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $DesktopDir
$TauriDir = Join-Path $DesktopDir "src-tauri"

Write-Host "[build] repo root: $RootDir"

# 1. requirements-desktop.txt --------------------------------------------------
$PythonBin = if ($env:PYTHON_BIN) { $env:PYTHON_BIN } elseif (Get-Command python -ErrorAction SilentlyContinue) { "python" } else { $null }
if ($PythonBin) {
    Write-Host "[build] generating requirements-desktop.txt"
    & $PythonBin -c @"
from pathlib import Path
root = Path(r'$RootDir')
src = (root / 'requirements.txt').read_text().splitlines()
skip_prefix = ('nvidia-', 'cuda', 'cupy', 'triton', 'ray==', 'gradio')
keep = [l for l in src if l.strip() and not l.strip().startswith(skip_prefix)]
header = '# Desktop dependency set: repo requirements.txt minus Linux-only CUDA runtime pins and non-API extras (ray/gradio).\n'
(root / 'requirements-desktop.txt').write_text(header + '\n'.join(keep) + '\n')
print('[build] wrote requirements-desktop.txt (%d pins)' % len(keep))
"@
    if ($LASTEXITCODE -ne 0) { throw "requirements filtering failed" }
} elseif (Test-Path (Join-Path $RootDir "requirements-desktop.txt")) {
    Write-Host "[build] using committed requirements-desktop.txt"
} else {
    throw "python not found and requirements-desktop.txt is missing"
}

# 2. Stage app sources into tauri resources -------------------------------------
Write-Host "[build] staging app sources -> src-tauri/resources/app"
$AppDst = Join-Path $TauriDir "resources\app"
if (Test-Path $AppDst) { Remove-Item -Recurse -Force $AppDst }
New-Item -ItemType Directory -Force -Path $AppDst | Out-Null
foreach ($dir in @("api", "post_processing", "data_engine")) {
    $src = Join-Path $RootDir $dir
    Get-ChildItem -Recurse -File $src |
        Where-Object { $_.FullName -notmatch '__pycache__' -and $_.Name -notmatch '^test_.*\.py$' -and $_.FullName -notmatch '\\fixtures\\' } |
        ForEach-Object {
            $rel = $_.FullName.Substring($RootDir.Length + 1)
            $dst = Join-Path $AppDst $rel
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dst) | Out-Null
            Copy-Item $_.FullName $dst
        }
}
Copy-Item (Join-Path $RootDir "requirements-desktop.txt") (Join-Path $TauriDir "resources\requirements-desktop.txt")

# 3. Icons (best-effort) ---------------------------------------------------------
if (-not (Test-Path (Join-Path $TauriDir "icons\icon.ico")) -and $PythonBin) {
    & $PythonBin (Join-Path $DesktopDir "tools\make_icons.py")
}

if ($env:SKIP_TAURI_BUILD -eq "1") {
    Write-Host "[build] SKIP_TAURI_BUILD set; resources staged. Run 'npm install; npm run tauri dev' in desktop/ for development"
    exit 0
}

# 4. Frontend + tauri build -------------------------------------------------------
Write-Host "[build] npm install (desktop)"
Set-Location $DesktopDir
npm install --no-audit --no-fund
if ($LASTEXITCODE -ne 0) { throw "npm install failed" }

Write-Host "[build] tauri build"
npx tauri build
if ($LASTEXITCODE -ne 0) { throw "tauri build failed" }

Write-Host "[build] done. Bundles under $TauriDir\target\release\bundle\"
