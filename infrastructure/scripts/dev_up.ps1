# Start the development stack, wait for it to be healthy and print where everything is.
#   powershell -File infrastructure\scripts\dev_up.ps1             core services
#   powershell -File infrastructure\scripts\dev_up.ps1 -Monitoring + Prometheus/Grafana/Loki
param([switch]$Monitoring)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")
if (-not (Test-Path ..\.env)) { throw "Missing shared workspace .env: copy .env.example to the workspace root and fill in the blanks" }
$profileArgs = @()
if ($Monitoring) { $profileArgs = @("--profile", "monitoring") }
docker compose --env-file ..\.env @profileArgs up -d --build --wait --wait-timeout 180
if ($LASTEXITCODE -ne 0) { docker compose --env-file ..\.env @profileArgs ps; throw "Some services did not become healthy. See: docker compose --env-file ..\.env logs <service>" }
docker compose --env-file ..\.env @profileArgs ps
$port = ((Select-String -Path ..\.env -Pattern '^API_HOST_PORT=(\d+)').Matches.Groups[1].Value)
if (-not $port) { $port = "8000" }
Write-Host ""
Write-Host "API          http://localhost:$port/docs"
Write-Host "Readiness    http://localhost:$port/api/v1/health/ready"
Write-Host "Mailpit      http://localhost:8025"
if ($Monitoring) { Write-Host "Grafana      http://localhost:3000   Prometheus http://localhost:9090" }
