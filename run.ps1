# ChangeMind AI — Windows / VS Code launcher
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path ".venv")) {
    # Prefer the py launcher: bare python/pip are often not on PATH.
    if (Get-Command py -ErrorAction SilentlyContinue) {
        py -m venv .venv
    } else {
        python -m venv .venv
    }
}
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
Write-Host "Dashboard: http://127.0.0.1:8000/" -ForegroundColor Green
& .\.venv\Scripts\python.exe -m uvicorn changemind.api:app --reload --port 8000
