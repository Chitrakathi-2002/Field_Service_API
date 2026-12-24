# Put the current code on a temporary public link, for testing with people elsewhere.
#   powershell -ExecutionPolicy Bypass -File infrastructure\scripts\demo_up.ps1
#   ... -SkipBuild   reuse the last web build (when only the link has to be opened again)
# The link changes every time. Stop with demo_down.ps1.
#   ... -NoLink      start it on this PC only, without the public link
#   ... -Theme v2    show another colour theme (not together with -SkipBuild)
param([switch]$SkipBuild, [switch]$NoLink, [string]$Theme = "")
$ErrorActionPreference = "Stop"
if ($SkipBuild -and $Theme) { throw "The theme is part of the web build: leave out -SkipBuild." }
$env:APP_THEME = $Theme          # for the PDF and Excel files
Set-Location (Join-Path $PSScriptRoot "..\..")
$envFile = ".env.demo"
$compose = @("compose", "--env-file", $envFile, "-f", "docker-compose.demo.yml")

function New-Secret([int]$Length) {
  $chars = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789".ToCharArray()
  $bytes = New-Object byte[] $Length
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  $rng.GetBytes($bytes)
  $rng.Dispose()
  -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}

if (-not (Test-Path $envFile)) {
  $lines = @(
    "# Secrets of the demo only. Created by demo_up.ps1; git ignores this file. Do not share it.",
    "DEMO_DB_PASSWORD=$(New-Secret 32)",
    "DEMO_JWT_SECRET=$(New-Secret 64)",
    "",
    "# Sign-in passwords of the demo accounts",
    "DEMO_ADMIN_PASSWORD=$(New-Secret 10)@Ad7",
    "DEMO_SUPERVISOR_PASSWORD=$(New-Secret 10)@Su7",
    "DEMO_EXEC_PASSWORD=$(New-Secret 10)@Ex7",
    "DEMO_EXEC2_PASSWORD=$(New-Secret 10)@Ex8"
  )
  [System.IO.File]::WriteAllLines((Join-Path (Get-Location) $envFile), $lines)
}

$web = "..\Field_Service_App\build\web_demo"
if (-not $SkipBuild -or -not (Test-Path "$web\index.html")) {
  Push-Location ..\Field_Service_App
  try {
    # The API address is relative, so the same build works on every link.
    flutter build web --release --no-web-resources-cdn --output build/web_demo `
      --dart-define=API_BASE_URL=/api/v1 --dart-define=APP_ENV=demo "--dart-define=APP_THEME=$Theme"
    if ($LASTEXITCODE -ne 0) { throw "The web app did not build." }
  } finally { Pop-Location }
}

docker @compose up -d --build --wait --wait-timeout 180
if ($LASTEXITCODE -ne 0) { throw "The demo did not start. See: docker $compose logs" }
docker @compose run --rm seed
if ($LASTEXITCODE -ne 0) { throw "The demo accounts were not prepared, so the link was not opened." }

if ($NoLink) {
  Write-Host "The demo runs on this PC only: http://localhost:8088"
  exit 0
}

docker @compose up -d --no-deps --force-recreate tunnel
if ($LASTEXITCODE -ne 0) { throw "The link did not start." }
$link = $null
for ($i = 0; $i -lt 30 -and -not $link; $i++) {
  Start-Sleep -Seconds 2
  $found = docker @compose logs --no-log-prefix tunnel | Select-String -Pattern "https://[a-z0-9]+(-[a-z0-9]+)+\.trycloudflare\.com"
  if ($found) { $link = $found[0].Matches[0].Value }
}
if (-not $link) { throw "Cloudflare gave no link. See: docker $compose logs tunnel" }

Write-Host ""
Write-Host "Public link   $link"
Write-Host "On this PC    http://localhost:8088"
Write-Host "Accounts      admin@ / supervisor@ / exec@ / exec2@fieldservice.com"
Write-Host "Passwords     Field_Service_API\$envFile"
Write-Host "The link can take a minute to open. Keep this PC awake and Docker running."
Write-Host "Turn it off   powershell -ExecutionPolicy Bypass -File infrastructure\scripts\demo_down.ps1"
