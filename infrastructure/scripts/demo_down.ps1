# Close the public link and stop the demo. Its data stays for the next demo_up.ps1.
#   ... -LinkOnly   close only the link; the demo keeps running on this PC
param([switch]$LinkOnly)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")
$compose = @("compose", "--env-file", ".env.demo", "-f", "docker-compose.demo.yml", "--profile", "link")
if ($LinkOnly) { docker @compose rm --stop --force tunnel } else { docker @compose down }
if ($LASTEXITCODE -ne 0) { throw "The demo did not stop. See: docker ps" }
Write-Host "The public link is closed."
