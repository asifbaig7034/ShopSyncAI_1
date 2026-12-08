param([switch]$SkipRuntimeSetup, [switch]$Https)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$dataRoot = Join-Path $projectRoot 'data'
New-Item -ItemType Directory -Path $dataRoot -Force | Out-Null
$pythonExe = Join-Path $projectRoot '.venv\Scripts\python.exe'

function Assert-ExitCode([string]$Action) {
    if ($LASTEXITCODE -ne 0) { throw "$Action failed (exit $LASTEXITCODE)." }
}

if (-not (Test-Path -LiteralPath $pythonExe)) {
    python -m venv .venv
    Assert-ExitCode 'Python environment creation'
}
$requirements = Join-Path $projectRoot 'backend\requirements.txt'
$dependencyStamp = Join-Path $dataRoot 'dependencies.sha256'
$requirementsHash = (Get-FileHash -LiteralPath $requirements -Algorithm SHA256).Hash
if (-not (Test-Path -LiteralPath $dependencyStamp) -or (Get-Content -LiteralPath $dependencyStamp -Raw).Trim() -ne $requirementsHash) {
    & $pythonExe -m pip install --disable-pip-version-check -r $requirements
    Assert-ExitCode 'Backend dependency installation'
    Set-Content -LiteralPath $dependencyStamp -Value $requirementsHash
}
if (-not (Test-Path -LiteralPath (Join-Path $projectRoot 'frontend\node_modules\.bin\vite.cmd'))) {
    npm ci --prefix frontend --no-audit --no-fund
    Assert-ExitCode 'Frontend dependency installation'
}

if (-not (Test-Path -LiteralPath (Join-Path $projectRoot '.env'))) {
    & $pythonExe -c "from pathlib import Path; import secrets; from cryptography.fernet import Fernet; template=Path('.env.example').read_text(encoding='utf-8'); template=template.replace('CHANGE_ME_TO_A_LONG_RANDOM_LOCAL_TOKEN',secrets.token_urlsafe(32)); replacements={'MONGODB_URI=':'MONGODB_URI=mongodb://127.0.0.1:27017/?directConnection=true','LLM_PROVIDER=gemini':'LLM_PROVIDER=ollama','SMTP_HOST=':'SMTP_HOST=127.0.0.1','INTEGRATION_ENCRYPTION_KEY=':'INTEGRATION_ENCRYPTION_KEY='+Fernet.generate_key().decode()}; lines=[replacements.get(line,line) for line in template.splitlines()]; Path('.env').write_text('\n'.join(lines)+'\n',encoding='utf-8')"
    Assert-ExitCode 'Private local configuration creation'
    Write-Host 'Created private local configuration; existing configuration is preserved on later starts.'
}
if (-not (Test-Path -LiteralPath (Join-Path $projectRoot 'frontend\.env.local'))) {
    Copy-Item -LiteralPath (Join-Path $projectRoot 'frontend\.env.example') -Destination (Join-Path $projectRoot 'frontend\.env.local')
}

if (-not $SkipRuntimeSetup) {
    $configuredModel = & $pythonExe -c "from backend.app.core.config import get_settings; print(get_settings().ollama_model)"
    Assert-ExitCode 'Local model configuration'
    & $pythonExe -m backend.scripts.local_runtime start --model $configuredModel
    Assert-ExitCode 'Database and AI setup'
    & $pythonExe -m backend.scripts.migrate_order_ledger
    Assert-ExitCode 'Legacy order migration'
    & $pythonExe -m backend.scripts.warm_ollama
    Assert-ExitCode 'Real local AI warmup'
}

function Get-LocalResponse([string]$Url) {
    try {
        $request = [System.Net.HttpWebRequest]::CreateHttp($Url)
        $request.Proxy = $null
        $request.Timeout = 3000
        $response = $request.GetResponse()
        $response.Close()
        return $true
    } catch { return $false }
}

if (-not (Get-LocalResponse 'http://127.0.0.1:8000/api/health')) {
    $backend = Start-Process -FilePath $pythonExe -ArgumentList @('-m', 'uvicorn', 'backend.app.main:app', '--host', '127.0.0.1', '--port', '8000', '--reload', '--reload-dir', 'backend') -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dataRoot 'backend.stdout.log') -RedirectStandardError (Join-Path $dataRoot 'backend.stderr.log') -PassThru
    Set-Content -LiteralPath (Join-Path $dataRoot 'backend.pid') -Value $backend.Id
}
if (-not (Get-LocalResponse 'http://127.0.0.1:5173')) {
    $frontend = Start-Process -FilePath (Get-Command node.exe).Source -ArgumentList @('node_modules/vite/bin/vite.js') -WorkingDirectory (Join-Path $projectRoot 'frontend') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dataRoot 'frontend.stdout.log') -RedirectStandardError (Join-Path $dataRoot 'frontend.stderr.log') -PassThru
    Set-Content -LiteralPath (Join-Path $dataRoot 'frontend.pid') -Value $frontend.Id
}

$healthy = $false
for ($attempt = 0; $attempt -lt 30; $attempt++) {
    if ((Get-LocalResponse 'http://127.0.0.1:8000/api/health') -and (Get-LocalResponse 'http://127.0.0.1:5173')) { $healthy = $true; break }
    Start-Sleep -Seconds 1
}
if (-not $healthy) { throw "App startup failed. Inspect backend.stderr.log and frontend.stderr.log in $dataRoot." }
if ($Https) {
    & $pythonExe -m backend.scripts.local_https generate
    Assert-ExitCode 'Local HTTPS certificate setup'
    & $pythonExe -m backend.scripts.local_https check 2>$null
    if ($LASTEXITCODE -ne 0) {
        $httpsVariables = @('SHOPSYNC_HTTPS_CERT', 'SHOPSYNC_HTTPS_KEY', 'SHOPSYNC_FRONTEND_PORT', 'VITE_API_BASE_URL')
        $previousEnvironment = @{}
        foreach ($variable in $httpsVariables) { $previousEnvironment[$variable] = [Environment]::GetEnvironmentVariable($variable, 'Process') }
        try {
            $env:SHOPSYNC_HTTPS_CERT = Join-Path $dataRoot 'local-tls\localhost.pem'
            $env:SHOPSYNC_HTTPS_KEY = Join-Path $dataRoot 'local-tls\localhost-key.pem'
            $env:SHOPSYNC_FRONTEND_PORT = '5443'
            $env:VITE_API_BASE_URL = '/'
            $httpsFrontend = Start-Process -FilePath (Get-Command node.exe).Source -ArgumentList @('node_modules/vite/bin/vite.js') -WorkingDirectory (Join-Path $projectRoot 'frontend') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dataRoot 'frontend-https.stdout.log') -RedirectStandardError (Join-Path $dataRoot 'frontend-https.stderr.log') -PassThru
            Set-Content -LiteralPath (Join-Path $dataRoot 'frontend-https.pid') -Value $httpsFrontend.Id
        } finally {
            foreach ($variable in $httpsVariables) { [Environment]::SetEnvironmentVariable($variable, $previousEnvironment[$variable], 'Process') }
        }
        for ($attempt = 0; $attempt -lt 15; $attempt++) {
            & $pythonExe -m backend.scripts.local_https check 2>$null
            if ($LASTEXITCODE -eq 0) { break }
            Start-Sleep -Seconds 1
        }
        Assert-ExitCode 'Verified HTTPS application check'
    }
    Write-Host 'HTTPS owner setup: https://localhost:5443/owner'
    Write-Host "For browser trust, review and trust the local CA at $(Join-Path $dataRoot 'local-tls\ca.pem'). Windows trust was not modified."
}
Write-Host 'Customer shop: http://127.0.0.1:5173/'
Write-Host 'Owner setup:   http://127.0.0.1:5173/owner'
Write-Host 'Staff portal:  http://127.0.0.1:5173/staff'
Write-Host 'API docs:      http://127.0.0.1:8000/docs'
Write-Host 'Local test email inbox: http://127.0.0.1:8025'
