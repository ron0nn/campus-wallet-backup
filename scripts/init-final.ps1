param([Parameter(Mandatory=$true)][ValidatePattern('^CWFB-[A-Z0-9-]{6,50}$')][string]$RunId)
$ErrorActionPreference = 'Stop'
$path = Join-Path (Split-Path -Parent $PSScriptRoot) '.env.final'
if (Test-Path -LiteralPath $path) { throw 'Existing .env.final retained.' }
function New-WalletSecret([int]$Length) {
    $bytes = New-Object byte[] $Length
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return (($bytes | ForEach-Object { '{0:x2}' -f $_ }) -join '')
}
@(
    'COMPOSE_PROJECT_NAME=campus-wallet-final'
    "RUN_ID=$RunId"
    "S3_BUCKET=$($RunId.ToLowerInvariant())"
    "ADMIN_TOKEN=$(New-WalletSecret 32)"
    "AWS_ACCESS_KEY_ID=cwfb-$(New-WalletSecret 10)"
    "AWS_SECRET_ACCESS_KEY=$(New-WalletSecret 24)"
    'DATABASE_URL=postgresql://yugabyte:yugabyte@yb1:5433,yb2:5433,yb3:5433/yugabyte?target_session_attrs=any&connect_timeout=3'
    'S3_ENDPOINT_URL_INTERNAL=http://minio:9000'
    'WORKER_DELAY_SECONDS=0'
    'LEASE_SECONDS=15'
    'YB_FLAGS=--master_flags=num_cpus=2,memory_limit_hard_bytes=402653184 --tserver_flags=num_cpus=2,memory_limit_hard_bytes=805306368'
) | Set-Content -LiteralPath $path -Encoding Ascii
