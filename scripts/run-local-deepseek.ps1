$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot

if (-not $env:AI_PROVIDER) { $env:AI_PROVIDER = "deepseek" }
if (-not $env:DEEPSEEK_BASE_URL) { $env:DEEPSEEK_BASE_URL = "https://api.deepseek.com" }
if (-not $env:DEEPSEEK_MODEL) { $env:DEEPSEEK_MODEL = "deepseek-v4-flash" }
if (-not $env:DATABASE_URL) { $env:DATABASE_URL = "mysql+pymysql://mindbridge:mindbridge@127.0.0.1:13306/mindbridge?charset=utf8mb4" }
if (-not $env:REDIS_URL) { $env:REDIS_URL = "redis://127.0.0.1:16379/0" }
$env:KNOWLEDGE_VECTOR_ENABLED = "false"
$env:KNOWLEDGE_VECTOR_REQUIRED = "false"

$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPython) {
    $python = $venvPython
} else {
    $python = (Get-Command python -ErrorAction Stop).Source
}

& $python -c "from app.core.config import Settings; import sys; sys.exit(0 if Settings().deepseek_api_key.strip() else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "DEEPSEEK_API_KEY is not configured. Set it in the current PowerShell session or in .env."
}

docker compose up -d --wait mysql redis
if ($LASTEXITCODE -ne 0) {
    throw "MySQL or Redis failed to start. Run 'docker compose ps mysql redis' for details."
}

& $python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
exit $LASTEXITCODE
