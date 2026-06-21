# Run from the repository root on the Windows VPS, once.
$ErrorActionPreference = "Stop"

py -3.11 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -e ".[dev]"

Write-Host "Installed. Copy config\challenge.toml to config\live.toml and run fp-guard doctor."
