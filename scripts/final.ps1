param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet('Start','Status','Accounts','Pay','Repeat','Race','Receipt','Lose','Restore',
                 'Audit','Test','Stop','Load','Lease','Leaders')]
    [string]$Action,
    [ValidateSet(1,5,10)][int]$Clients = 1
)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$session = Join-Path $project '.final-session.json'

function Invoke-WalletCompose {
    docker compose --env-file .env.final --profile cluster @args
    if ($LASTEXITCODE -ne 0) { throw "Compose failed ($LASTEXITCODE)" }
}

function Invoke-WalletStep {
    Invoke-WalletCompose exec -T api python scripts/final.py @args
}

function Wait-WalletHealth {
    $deadline = (Get-Date).AddSeconds(180)
    do {
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/health' -TimeoutSec 5
            if ($health.status -eq 'ok' -and $health.run_id -eq $runId) {
                $health | ConvertTo-Json -Compress
                return
            }
        } catch { Write-Verbose $_.Exception.Message }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    throw 'API readiness or run ID check failed.'
}

function Show-WalletLeaders {
    Get-Date -Format o
    Invoke-WalletCompose exec -T yb1 bin/ysqlsh -h yb1 -c 'SELECT host,port,node_type FROM yb_servers() ORDER BY host'
    Invoke-WalletCompose exec -T yb1 bin/yb-admin --master_addresses yb1:7100 list_all_tablet_servers
    foreach ($table in 'accounts','transfers','ledger_entries','files','backup_jobs') {
        Write-Output $table
        Invoke-WalletCompose exec -T yb1 bin/yb-admin --master_addresses yb1:7100 list_tablets ysql.yugabyte $table 0
    }
}

function Test-WalletLease {
    $previousDelay = $env:WORKER_DELAY_SECONDS
    try {
        $env:WORKER_DELAY_SECONDS = '10'
        Invoke-WalletCompose up -d --no-deps --force-recreate backup-worker-1 backup-worker-2
        # Either worker may claim a file. Only stop worker 1 after observing ownership.
        for ($try = 1; $try -le 6; $try++) {
            $upload = Invoke-WalletStep upload | ConvertFrom-Json
            $upload | ConvertTo-Json -Compress
            $deadline = (Get-Date).AddSeconds(40)
            do {
                $job = Invoke-WalletStep job $upload.file_id | ConvertFrom-Json
                if ($job.job -eq 'RUNNING') { break }
                Start-Sleep -Milliseconds 400
            } while ($job.job -eq 'PENDING' -and (Get-Date) -lt $deadline)
            if ($job.worker_id -eq 'worker-1' -and $job.job -eq 'RUNNING') { break }
        }
        if ($job.worker_id -ne 'worker-1' -or $job.job -ne 'RUNNING') {
            throw 'Could not observe worker 1 claiming a fresh upload.'
        }
        Get-Date -Format o
        $job | ConvertTo-Json -Compress
        Invoke-WalletCompose stop -t 1 backup-worker-1
        Invoke-WalletCompose ps -a backup-worker-1
        $deadline = (Get-Date).AddSeconds(75)
        do {
            Start-Sleep -Seconds 3
            $updated = Invoke-WalletStep job $upload.file_id | ConvertFrom-Json
            Get-Date -Format o
            $updated | Select-Object file_id,job,worker_id,attempts,lease_until | ConvertTo-Json -Compress
        } while ($updated.job -ne 'VERIFIED' -and (Get-Date) -lt $deadline)
        Invoke-WalletCompose logs --tail 60 backup-worker-2 | Select-String -SimpleMatch $upload.file_id | ForEach-Object { $_.Line }
        if ($updated.job -ne 'VERIFIED' -or $updated.worker_id -ne 'worker-2' -or
            $updated.attempts -le $job.attempts) { throw 'Lease recovery failed.' }
    } finally {
        $env:WORKER_DELAY_SECONDS = $previousDelay
        Invoke-WalletCompose up -d --no-deps --force-recreate backup-worker-1 backup-worker-2
    }
}

Push-Location -LiteralPath $project
try {
    $runId = ((Get-Content -LiteralPath '.env.final' | Where-Object { $_ -match '^RUN_ID=' }) -split '=',2)[1]
    if ($Action -in 'Pay','Repeat','Race','Receipt','Lose','Restore','Load') {
        $state = Get-Content -Raw -LiteralPath $session | ConvertFrom-Json
        if ($state.run -ne $runId) { throw 'Run Accounts for this run first.' }
    }
    switch ($Action) {
        'Start' {
            Invoke-WalletCompose up -d --wait --wait-timeout 300 yb1 yb2 yb3 minio
            Invoke-WalletCompose build api backup-worker-1 backup-worker-2
            Invoke-WalletCompose run --rm --no-deps -T api python scripts/final.py bucket
            Invoke-WalletCompose up -d --no-deps api
            Wait-WalletHealth
            Invoke-WalletCompose up -d --no-deps backup-worker-1 backup-worker-2
            Invoke-WalletCompose ps
        }
        'Status' {
            Invoke-WalletCompose ps
            Wait-WalletHealth
            Invoke-WalletCompose exec -T yb1 bin/ysqlsh -h yb1 -c 'SELECT host,port,node_type FROM yb_servers()'
        }
        'Accounts' {
            $accounts = Invoke-WalletStep accounts | ConvertFrom-Json
            $accounts | ConvertTo-Json
            @{run=$runId; sender=$accounts[0].account_id; receiver=$accounts[1].account_id
              race=$accounts[2].account_id; receipt=$null; transfer=$null} |
                ConvertTo-Json | Set-Content -LiteralPath $session -Encoding Ascii
        }
        'Pay' {
            $payment = Invoke-WalletStep pay $state.sender $state.receiver | ConvertFrom-Json
            $state.receipt = $payment.transfer.receipt.file_id
            $state.transfer = $payment.transfer.transfer_id
            $state | ConvertTo-Json | Set-Content -LiteralPath $session -Encoding Ascii
            $payment | ConvertTo-Json -Depth 6
        }
        'Repeat' {
            $repeat = Invoke-WalletStep repeat $state.sender $state.receiver | ConvertFrom-Json
            if ($repeat.transfer.transfer_id -ne $state.transfer) { throw 'Transfer ID changed.' }
            $repeat | ConvertTo-Json -Depth 6
        }
        'Race' { Invoke-WalletStep race $state.race $state.sender $state.receiver }
        'Receipt' { Invoke-WalletStep receipt $state.receipt }
        'Lose' { Invoke-WalletStep lose $state.receipt }
        'Restore' { Invoke-WalletStep restore $state.receipt }
        'Audit' { Invoke-WalletStep audit }
        'Test' { Invoke-WalletCompose exec -T api pytest -q tests/test_integration.py }
        'Load' {
            Invoke-WalletCompose exec -T -e "SENDER_ID=$($state.sender)" -e "RECEIVER_ID=$($state.receiver)" -e "CONCURRENCY=$Clients" -e REQUEST_COUNT=50 api python scripts/load_transfers.py
        }
        'Lease' { Test-WalletLease }
        'Leaders' { Show-WalletLeaders }
        'Stop' { Invoke-WalletCompose down }
    }
} finally {
    Pop-Location
}
