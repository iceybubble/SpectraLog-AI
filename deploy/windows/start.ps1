<#
  Starts Elasticsearch, Kibana, Logstash (optional), checks MongoDB, then runs the FastAPI backend on :8000.
  Usage: powershell -ExecutionPolicy Bypass -File deploy\windows\start.ps1 [-NoKibana] [-NoLogstash] [-Frontend]
#>
param([string]$ElasticVersion = "8.15.3", [switch]$NoKibana, [switch]$NoLogstash, [switch]$Frontend)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path "$PSScriptRoot\..\.."
$Tools = Join-Path $PSScriptRoot "tools"

function Wait-Url($url, $name, $seconds = 180) {
  $deadline = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $deadline) {
    try { Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5 | Out-Null; Write-Host "$name is up"; return }
    catch { Start-Sleep -Seconds 3 }
  }
  throw "$name did not become ready at $url"
}

$es = Join-Path $Tools "elasticsearch-$ElasticVersion\bin\elasticsearch.bat"
try { Invoke-WebRequest http://localhost:9200 -UseBasicParsing -TimeoutSec 3 | Out-Null; Write-Host "Elasticsearch already running" }
catch {
  if (-not (Test-Path $es)) { throw "Elasticsearch not found. Run deploy\windows\setup.ps1 first." }
  Start-Process -FilePath $es -WindowStyle Minimized
  Wait-Url "http://localhost:9200/_cluster/health?wait_for_status=yellow&timeout=5s" "Elasticsearch"
}

$mongo = Get-Service -Name MongoDB -ErrorAction SilentlyContinue
if ($mongo -and $mongo.Status -ne "Running") { Start-Service MongoDB }
if (-not (Test-NetConnection localhost -Port 27017 -InformationLevel Quiet)) {
  throw "MongoDB is not listening on 27017. Install it with setup.ps1 or start mongod manually."
}
Write-Host "MongoDB is up (MongoDB Compass: mongodb://localhost:27017, database 'spectralog')"

if (-not $NoKibana) {
  Start-Process -FilePath (Join-Path $Tools "kibana-$ElasticVersion\bin\kibana.bat") -WindowStyle Minimized
  Write-Host "Kibana starting on http://localhost:5601 (index patterns: logs-*, alerts-*)"
}
if (-not $NoLogstash) {
  $ls = Join-Path $Tools "logstash-$ElasticVersion"
  Start-Process -FilePath "$ls\bin\logstash.bat" -ArgumentList "-f", "`"$ls\config\spectralog.conf`"" -WindowStyle Minimized
  Write-Host "Logstash listening on beats:5044 syslog:5514 http:8080"
}
if ($Frontend) {
  Start-Process -FilePath "cmd.exe" -ArgumentList "/k", "cd /d `"$Root\frontend`" && set VITE_USE_MOCK=false&& npm run dev"
}

Set-Location (Join-Path $Root "backend")
Write-Host "Starting SpectraLog API on http://localhost:8000 (docs: /docs)" -ForegroundColor Green
& ".\.venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port 8000
