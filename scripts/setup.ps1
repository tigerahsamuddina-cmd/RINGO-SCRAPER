$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Api = Join-Path $Root "apps\api"
$Web = Join-Path $Root "apps\web"

Write-Host "RINGO SCRAPER setup" -ForegroundColor Green

$Py = Get-Command python -ErrorAction SilentlyContinue
if (-not $Py) { throw "Python 3.11+ is required. Install it from https://www.python.org/downloads/ and reopen PowerShell." }
$pyVersion = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
$parts = $pyVersion.Split('.')
if ([int]$parts[0] -lt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 11)) { throw "Python 3.11 or newer is required. Detected $pyVersion." }

$Node = Get-Command node -ErrorAction SilentlyContinue
if (-not $Node) { throw "Node.js 20.9+ is required. Install it from https://nodejs.org/ and reopen PowerShell." }
$nodeVersion = & node -p "process.versions.node"
$nodeParts = $nodeVersion.Split('.')
if ([int]$nodeParts[0] -lt 20 -or ([int]$nodeParts[0] -eq 20 -and [int]$nodeParts[1] -lt 9)) { throw "Node.js 20.9 or newer is required. Detected $nodeVersion." }

Push-Location $Api
try {
  if (-not (Test-Path ".venv\Scripts\python.exe")) { python -m venv .venv }
  & ".venv\Scripts\python.exe" -m pip install --upgrade pip
  & ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }
} finally { Pop-Location }

Push-Location $Web
try {
  if (-not (Test-Path ".env.local")) { Copy-Item ".env.local.example" ".env.local" }
  npm install
} finally { Pop-Location }

Write-Host "Setup complete. Run .\scripts\start.ps1" -ForegroundColor Green
