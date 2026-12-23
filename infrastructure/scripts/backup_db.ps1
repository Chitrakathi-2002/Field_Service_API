# Back up the stack's PostgreSQL database to .\backups\<db>_<UTC timestamp>.dump
#   powershell -File infrastructure\scripts\backup_db.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")
New-Item -ItemType Directory -Force backups | Out-Null
$db = (docker compose --env-file ..\.env exec -T db sh -c 'printf %s "$POSTGRES_DB"')
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$name = "${db}_${stamp}.dump"
# Dump inside the container, then copy the file out (PowerShell pipes would corrupt binary data).
docker compose --env-file ..\.env exec -T db sh -c "pg_dump -U `"`$POSTGRES_USER`" -d `"`$POSTGRES_DB`" -Fc --no-owner -f /tmp/$name && pg_restore --list /tmp/$name > /dev/null"
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }
docker compose --env-file ..\.env cp "db:/tmp/$name" "backups\$name"
docker compose --env-file ..\.env exec -T db rm -f "/tmp/$name"
$size = (Get-Item "backups\$name").Length
Write-Host "Backup written: backups\$name ($size bytes)"
