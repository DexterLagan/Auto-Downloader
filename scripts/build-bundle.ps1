# Builds src-tauri\bundle\{python,app}: what the installer ships (embedded Python with the engine's packages, plus app\).
# Runs the same locally and in CI. Needs only PowerShell and internet access.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$out = Join-Path $root "src-tauri\bundle"
$py = Join-Path $out "python"
$cache = Join-Path $root "runtime\downloads"

$pyUrl = "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip"
$pySha = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"

New-Item -ItemType Directory -Force $cache | Out-Null
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory -Force $py | Out-Null

$zip = Join-Path $cache "python-embed.zip"
if (-not (Test-Path $zip) -or (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower() -ne $pySha) {
    Invoke-WebRequest $pyUrl -OutFile $zip -UseBasicParsing
}
if ((Get-FileHash $zip -Algorithm SHA256).Hash.ToLower() -ne $pySha) { throw "embedded Python zip failed its sha256 check" }
Expand-Archive $zip -DestinationPath $py -Force

# In the installed layout app\ sits next to python\, so the import path entry is `..` (a dev checkout uses runtime\python and `..\..`).
Set-Content (Join-Path $py "python313._pth") -Encoding ascii -Value @("python313.zip", ".", "..", "import site")

$getpip = Join-Path $cache "get-pip.py"
Invoke-WebRequest "https://bootstrap.pypa.io/get-pip.py" -OutFile $getpip -UseBasicParsing
& "$py\python.exe" $getpip --no-warn-script-location | Out-Null
if ($LASTEXITCODE) { throw "get-pip failed" }
& "$py\python.exe" -m pip install --no-warn-script-location --no-cache-dir -r (Join-Path $root "requirements.txt")
if ($LASTEXITCODE) { throw "pip install failed" }
$ErrorActionPreference = "Continue"   # pip prints warnings on stderr
& "$py\python.exe" -m pip uninstall -y pip 2>&1 | Out-Null
$ErrorActionPreference = "Stop"
Get-ChildItem $py -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

# The engine itself: only what the running app needs (no benchmark scripts).
$app = Join-Path $out "app"
New-Item -ItemType Directory -Force $app | Out-Null
Get-ChildItem (Join-Path $root "app") -File | Where-Object { $_.Name -notmatch '^(run_day3|day3_cases|test_day2)\.py$' } | Copy-Item -Destination $app

# Smoke test: the packages import from the bundle with the installed layout (cwd = bundle folder).
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("autodl-smoke-" + [guid]::NewGuid())
Push-Location $out
try {
    $env:AUTODL_HOME = $tmp; $env:AUTODL_ROOT = Join-Path $tmp "downloads"
    & "$py\python.exe" -c "import fastapi, uvicorn, playwright, app.web; print('bundle imports ok')"
    if ($LASTEXITCODE) { throw "bundle smoke test failed" }
} finally {
    Pop-Location; Remove-Item Env:AUTODL_HOME, Env:AUTODL_ROOT -ErrorAction SilentlyContinue
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem $out -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
}
"{0:N0} MB in {1}" -f ((Get-ChildItem $out -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), $out
