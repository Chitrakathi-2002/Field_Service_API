# Restore a backup made by backup_db.ps1. DESTRUCTIVE: replaces the current database contents.
#   powershell -File infrastructure\scripts\restore_db.ps1 backups\field_service_db_20261222T020000Z.dump
param([Parameter(Mandatory = $true)][string]$File)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")
if (-not (Test-Path $File)) { throw "No such file: $File" }
$db = (docker compose exec -T db sh -c 'printf %s "$POSTGRES_DB"')
$confirm = Read-Host "This REPLACES all data in database '$db' with $File. Type the database name to continue"
if ($confirm -ne $db) { Write-Host "Aborted."; exit 1 }
$name = Split-Path $File -Leaf
docker compose stop api worker
docker compose cp $File "db:/tmp/$name"
docker compose exec -T db sh -c "pg_restore -U `"`$POSTGRES_USER`" -d `"`$POSTGRES_DB`" --clean --if-exists --no-owner --single-transaction /tmp/$name; rc=`$?; rm -f /tmp/$name; exit `$rc"
if ($LASTEXITCODE -ne 0) { docker compose up -d api worker; throw "pg_restore failed; database unchanged (single transaction)" }
docker compose up -d api worker
Write-Host "Restored $File into $db. Check: docker compose ps"
