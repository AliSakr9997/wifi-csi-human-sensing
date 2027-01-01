$ErrorActionPreference = 'Stop'

$pcDir = $PSScriptRoot
$python = Join-Path $pcDir '.venv\Scripts\python.exe'
$dashboard = Join-Path $pcDir 'sgpcard.py'
$url = 'http://127.0.0.1:8799/index.html'

if (-not (Test-Path -LiteralPath $python)) {
    throw "Project Python environment not found: $python"
}

$listening = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalPort -in 8799, 8800 })
$ports = @($listening | Select-Object -ExpandProperty LocalPort -Unique)
if ($ports.Count -eq 0) {
    Start-Process -FilePath $python -ArgumentList @('-u', $dashboard, '--no-discover', '--no-browser') `
        -WorkingDirectory $pcDir -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $pcDir 'sgpcard.log') `
        -RedirectStandardError (Join-Path $pcDir 'sgpcard.err.log') | Out-Null
} elseif (-not (($ports -contains 8799) -and ($ports -contains 8800))) {
    throw "Only one dashboard port is listening (found: $($ports -join ', ')). Close the partial SGPCard server and rerun this launcher."
}

$deadline = (Get-Date).AddSeconds(10)
do {
    Start-Sleep -Milliseconds 250
    $ready = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalPort -in 8799, 8800 } |
        Select-Object -ExpandProperty LocalPort -Unique)
} until ((($ready -contains 8799) -and ($ready -contains 8800)) -or (Get-Date) -ge $deadline)

if (-not (($ready -contains 8799) -and ($ready -contains 8800))) {
    $errLog = Join-Path $pcDir 'sgpcard.err.log'
    if (Test-Path -LiteralPath $errLog) {
        Get-Content -Tail 30 $errLog
    }
    throw 'Dashboard did not open both local ports 8799 and 8800.'
}

Write-Host 'Dashboard: HTTP 8799 / WebSocket 8800'
Write-Host 'Cards: none (discovery disabled; no ESP probes sent)'
Write-Host "Opening $url"
Start-Process -FilePath $url
