# Starts the Auto-Downloader web page at http://127.0.0.1:8800 (local only).
# Everything it needs is inside this folder; downloads go to D:\Auto-Downloads (see app\config.py).
$root = $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force "$root\data" | Out-Null
$env:PLAYWRIGHT_BROWSERS_PATH = "$root\runtime\browsers"
Write-Host "Open http://127.0.0.1:8800 in your browser. Press Ctrl+C to stop."
& "$root\runtime\python\python.exe" -m app.web
