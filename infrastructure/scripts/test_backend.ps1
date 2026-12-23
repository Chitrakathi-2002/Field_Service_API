# Run the backend test suite inside the api container.
#   powershell -File infrastructure\scripts\test_backend.ps1             fast: in-memory SQLite
#   powershell -File infrastructure\scripts\test_backend.ps1 -Postgres   PostgreSQL + migrations
# PostgreSQL mode uses disposable databases field_service_test and field_service_test_migrations
# in the stack's db container (created if missing, wiped by the tests).
param([switch]$Postgres)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")
if ($Postgres) {
    foreach ($d in "field_service_test", "field_service_test_migrations") {
        docker compose --env-file ..\.env exec -T db sh -c "psql -U `"`$POSTGRES_USER`" -d postgres -tAc `"select 1 from pg_database where datname='$d'`" | grep -q 1 || createdb -U `"`$POSTGRES_USER`" $d"
    }
    docker compose --env-file ..\.env exec -T api sh -c 'export TEST_DATABASE_URL="${DATABASE_URL%/*}/field_service_test" TEST_MIGRATIONS_DATABASE_URL="${DATABASE_URL%/*}/field_service_test_migrations"; pytest -v'
} else {
    docker compose --env-file ..\.env exec -T api pytest -v
}
exit $LASTEXITCODE
