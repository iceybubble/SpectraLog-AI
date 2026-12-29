<#
  SpectraLog AI - one-time Windows setup (PowerShell 5.1+, run as Administrator for the MongoDB service).
  Installs: Python venv + backend deps, Elasticsearch / Kibana / Logstash 8.15.3 (zip, under deploy\windows\tools),
            MongoDB Community Server (winget, runs as a Windows service) and MongoDB Compass.
  Usage:  powershell -ExecutionPolicy Bypass -File deploy\windows\setup.ps1 [-SkipElastic] [-SkipMongo]
#>
param([string]$ElasticVersion = "8.15.3", [switch]$SkipElastic, [switch]$SkipMongo)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path "$PSScriptRoot\..\.."
$Tools = Join-Path $PSScriptRoot "tools"
New-Item -ItemType Directory -Force -Path $Tools | Out-Null

Write-Host "==> Python backend" -ForegroundColor Cyan
$Backend = Join-Path $Root "backend"
if (-not (Test-Path "$Backend\.venv")) { py -3 -m venv "$Backend\.venv" }
& "$Backend\.venv\Scripts\python.exe" -m pip install --upgrade pip
& "$Backend\.venv\Scripts\python.exe" -m pip install -r "$Backend\requirements-dev.txt"
if (-not (Test-Path "$Backend\.env")) { Copy-Item "$Backend\.env.example" "$Backend\.env" }

if (-not $SkipElastic) {
  foreach ($product in "elasticsearch", "kibana", "logstash") {
    $dir = Join-Path $Tools "$product-$ElasticVersion"
    if (Test-Path $dir) { Write-Host "$product already installed"; continue }
    $zip = Join-Path $Tools "$product-$ElasticVersion.zip"
    $url = "https://artifacts.elastic.co/downloads/$product/$product-$ElasticVersion-windows-x86_64.zip"
    Write-Host "==> Downloading $url" -ForegroundColor Cyan
    Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
    Expand-Archive -Path $zip -DestinationPath $Tools -Force
    Remove-Item $zip
  }
  $esCfg = Join-Path $Tools "elasticsearch-$ElasticVersion\config\elasticsearch.yml"
  if (-not (Select-String -Path $esCfg -Pattern "spectralog" -Quiet)) {
    Add-Content $esCfg "`n# spectralog local dev`ndiscovery.type: single-node`nxpack.security.enabled: false`nxpack.security.http.ssl.enabled: false`n"
  }
  $jvm = Join-Path $Tools "elasticsearch-$ElasticVersion\config\jvm.options.d\heap.options"
  Set-Content $jvm "-Xms1g`n-Xmx1g"
  Copy-Item (Join-Path $Root "deploy\logstash\pipeline\spectralog.conf") (Join-Path $Tools "logstash-$ElasticVersion\config\spectralog.conf") -Force
}

if (-not $SkipMongo) {
  if (-not (Get-Service -Name MongoDB -ErrorAction SilentlyContinue)) {
    Write-Host "==> Installing MongoDB Community Server + Compass (winget)" -ForegroundColor Cyan
    winget install -e --id MongoDB.Server --accept-source-agreements --accept-package-agreements
  }
  winget install -e --id MongoDB.Compass.Full --accept-source-agreements --accept-package-agreements
  Start-Service MongoDB -ErrorAction SilentlyContinue
}
Write-Host "`nSetup complete. Start everything with: deploy\windows\start.ps1" -ForegroundColor Green
