# Use this as the Task Scheduler action after a demo-only burn-in.
# It restarts the watcher if MT5, Windows, or the bridge disconnects.
param(
    [string]$Config = "config\live.toml",
    [int]$RestartDelaySeconds = 10
)

$ErrorActionPreference = "Continue"
while ($true) {
    & .\.venv\Scripts\fp-guard.exe --config $Config monitor --live --interval 5
    Write-Warning "Guard monitor exited. Restarting in $RestartDelaySeconds seconds."
    Start-Sleep -Seconds $RestartDelaySeconds
}
