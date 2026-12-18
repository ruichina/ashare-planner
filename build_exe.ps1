# Build standalone single-file ASharePlanner.exe (PyInstaller onefile, WINDOWED = no black console).
# Usage (from project root):
#   .\build_exe.ps1
# Output:
#   dist\ASharePlanner.exe                         (single-file GUI app, double-click to run, no console window)
#   dist\ASharePlanner-onefile-Windows-x64.zip     (same exe, zipped for distribution)
# Notes:
#   - Uses .venv\Scripts\python.exe; installs pyinstaller if missing.
#   - TEMP/TMP are redirected to .\.tmp because the system temp dir may be read-only for the current user.
#   - config.yaml is bundled inside the exe; on first run it is extracted next to the exe if absent.
#   - Default launch = Tkinter desktop GUI. CLI mode: ASharePlanner.exe --action screen|track|test|status (redirect output to a file).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "venv not found: $py (run: py -3.12 -m venv .venv; pip install -r requirements.txt)" }

$tmp = Join-Path $root ".tmp"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$env:TEMP = $tmp
$env:TMP = $tmp
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"

& $py -m PyInstaller --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[build] installing pyinstaller ..."
    & $py -m pip install --quiet --timeout 30 --retries 2 --cache-dir "$tmp\pipcache" pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "pyinstaller install failed: $LASTEXITCODE" }
}

$cfg = Join-Path $root "config.yaml"
$dist = Join-Path $root "dist"
$oldDir = Join-Path $dist "ASharePlanner"
if (Test-Path $oldDir) { Remove-Item $oldDir -Recurse -Force }

# --windowed: no console window (GUI only). Hidden imports for the Tkinter UI pages.
& $py -m PyInstaller --noconfirm --clean --name ASharePlanner --onefile --windowed `
    --distpath $dist --workpath (Join-Path $root "build\pyinstaller-onefile") --specpath (Join-Path $root "build\pyinstaller-onefile") `
    --add-data "$cfg;." --collect-data tzdata `
    --hidden-import ashare_planner.ui.runner --hidden-import ashare_planner.ui.app --hidden-import ashare_planner.ui.pages `
    (Join-Path $root "main.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed: $LASTEXITCODE" }

$exe = Join-Path $dist "ASharePlanner.exe"

# Optional console build for command-line/script users: ASharePlanner-cli.exe --action screen|track|test|status
& $py -m PyInstaller --noconfirm --clean --name ASharePlanner-cli --onefile --console `
    --distpath $dist --workpath (Join-Path $root "build\pyinstaller-cli") --specpath (Join-Path $root "build\pyinstaller-cli") `
    --add-data "$cfg;." --collect-data tzdata `
    (Join-Path $root "main.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller CLI build failed: $LASTEXITCODE" }
$cliExe = Join-Path $dist "ASharePlanner-cli.exe"

$zip = Join-Path $dist "ASharePlanner-onefile-Windows-x64.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path $exe, $cliExe -DestinationPath $zip -CompressionLevel Optimal

Write-Host "[build] done ->" $exe
Get-Item $exe, $cliExe, $zip | Select-Object Name, Length, LastWriteTime
