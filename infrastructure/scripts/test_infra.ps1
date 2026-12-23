# Run the infrastructure tests against the running development stack.
#   powershell -File infrastructure\scripts\test_infra.ps1              core checks
#   powershell -File infrastructure\scripts\test_infra.ps1 -Monitoring  + Prometheus/Grafana/Loki
# Note: these restart and briefly stop the db container (persistence and recovery tests).
param([switch]$Monitoring)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")
$p = @("--profile", "test")
if ($Monitoring) { $p = @("--profile", "monitoring", "--profile", "test") }
docker compose --env-file ..\.env @p run --rm --build infra-tests
exit $LASTEXITCODE
