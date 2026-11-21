$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Api = Join-Path $Root "apps\api"
$Web = Join-Path $Root "apps\web"
$Python = Join-Path $Api ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) { throw "Backend environment not found. Run .\scripts\setup.ps1 first." }
if (-not (Test-Path (Join-Path $Web "node_modules"))) { throw "Frontend dependencies not found. Run .\scripts\setup.ps1 first." }

$apiCommand = "Set-Location '$Api'; & '.venv\Scripts\python.exe' -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass", "-Command", $apiCommand) | Out-Null

Set-Location $Web
Write-Host "RINGO SCRAPER UI: http://localhost:3000" -ForegroundColor Green
Write-Host "API docs:          http://127.0.0.1:8000/docs" -ForegroundColor Green
npm run dev
