param([switch]$Restart, [int]$Port = 8088, [string]$RedisUrl = 'redis://127.0.0.1:16379/0')
$ErrorActionPreference = 'Stop'
$repoPath = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$pythonPath = Join-Path $repoPath '.local/venvs/redis-serving/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw 'Create .local/venvs/redis-serving and install scripts/data_catalog/requirements.txt first.'
}
$pidPath = Join-Path $repoPath '.local/kitti-ingest/preview.pid'
if (Test-Path -LiteralPath $pidPath) {
    $readerProcessId = [int](Get-Content -LiteralPath $pidPath)
    $reader = Get-CimInstance Win32_Process -Filter "ProcessId=$readerProcessId"
    if ($reader) {
        if (-not $Restart) { throw 'The catalog reader is running; use -Restart after uploads finish.' }
        if ($reader.CommandLine -notmatch 'scripts[/\\]kitti[/\\]preview.py') {
            throw 'The recorded process is not the catalog reader. Refusing to stop it.'
        }
        Push-Location $repoPath
        try {
            & $pythonPath -c "import sqlite3,json,pathlib,sys; p=pathlib.Path('.local/data-catalog/uploads/jobs.sqlite'); c=sqlite3.connect('file:'+str(p)+'?mode=ro',uri=True) if p.exists() else None; active=sum(json.loads(r[0])['status'] not in ('COMPLETED','FAILED') for r in c.execute('select body from jobs')) if c else 0; sys.exit(1 if active else 0)"
            if ($LASTEXITCODE -ne 0) { throw 'Active uploads exist; let them finish before restarting.' }
        } finally { Pop-Location }
        Stop-Process -Id $readerProcessId
    }
}
$logPath = Join-Path $repoPath '.local/data-catalog'
New-Item -ItemType Directory -Path $logPath -Force | Out-Null
$env:REDIS_URL = $RedisUrl
$env:DS2L_CACHE_NAMESPACE = 'ds2l:v1'
$process = Start-Process -FilePath $pythonPath -ArgumentList @('-u', 'scripts/kitti/preview.py', '--port', $Port) `
    -WorkingDirectory $repoPath -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $logPath 'reader.stdout.log') `
    -RedirectStandardError (Join-Path $logPath 'reader.stderr.log')
New-Item -ItemType Directory -Path (Split-Path -Parent $pidPath) -Force | Out-Null
Set-Content -LiteralPath $pidPath -Value $process.Id
$ready = $false
$readyDeadline = (Get-Date).AddSeconds(15)
do {
    $process.Refresh()
    if ($process.HasExited) { throw "Catalog reader exited. Check $logPath/reader.stderr.log." }
    try {
        $health = Invoke-RestMethod "http://127.0.0.1:$Port/api/data-catalog/cache-status" -TimeoutSec 2
        $ready = $null -ne $health.enabled
    } catch { $ready = $false }
    if (-not $ready) { Start-Sleep -Milliseconds 200 }
} while (-not $ready -and (Get-Date) -lt $readyDeadline)
if (-not $ready) { throw "Catalog reader did not become ready. Check $logPath/reader.stderr.log." }
Write-Output "Catalog reader started: PID $($process.Id), localhost:$Port, Redis cache enabled."
