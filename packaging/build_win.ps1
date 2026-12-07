# Build dist\ObjectCreator\ObjectCreator.exe (one-folder).
# Usage: powershell -ExecutionPolicy Bypass -File packaging\build_win.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
& $py -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing PyInstaller..."
    if (Get-Command uv -ErrorAction SilentlyContinue) { uv pip install --python $py -r requirements-dev.txt }
    else { & $py -m pip install -r requirements-dev.txt }
}
if (Test-Path "dist\ObjectCreator") { Remove-Item -Recurse -Force "dist\ObjectCreator" }
& $py -m PyInstaller packaging\ObjectCreator.spec --noconfirm --distpath dist --workpath build\pyi
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
$exe = Join-Path $root "dist\ObjectCreator\ObjectCreator.exe"
if (-not (Test-Path $exe)) { throw "exe not produced" }
$mb = [math]::Round(((Get-ChildItem "dist\ObjectCreator" -Recurse | Measure-Object Length -Sum).Sum / 1MB), 1)
Write-Host "Built $exe  ($mb MB folder)"
Write-Host "Launch: $exe  (no console; starts the local server and opens the browser)"
Write-Host "Self-test: $exe --selftest  (exit 0 = OK, log: selftest.log next to the exe)"
