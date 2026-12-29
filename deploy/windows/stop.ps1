# Stops the Elastic stack processes started by start.ps1 (MongoDB service keeps running).
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match "elasticsearch-|kibana-|logstash-|uvicorn app.main" } |
  ForEach-Object { Write-Host "Stopping $($_.ProcessId) $($_.Name)"; Stop-Process -Id $_.ProcessId -Force }
