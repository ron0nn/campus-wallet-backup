param(
    [Parameter(Mandatory, Position = 0)]
    [ValidateSet('Start', 'Demo', 'Test', 'Stop')]
    [string]$Action,
    [string]$RunId,
    [string]$EvidenceDirectory
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$api = 'http://127.0.0.1:8000'
$minio = 'http://127.0.0.1:9000'
# Official AWS CLI 2.43.3, pinned to the image used in the evidence run.
$awsImage = 'amazon/aws-cli@sha256:60216609894490414bd7b7e59738bd5fccbc885d131dd2d862c704766307c25d'

function New-Secret([int]$Length) {
    $bytes = New-Object byte[] $Length
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $random.GetBytes($bytes) } finally { $random.Dispose() }
    return (($bytes | ForEach-Object { '{0:x2}' -f $_ }) -join '')
}

function Invoke-Native {
    param([string]$Program, [string[]]$Arguments, [switch]$AllowFailure)
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false
    $output = @(& $Program @Arguments 2>&1 | ForEach-Object { "$_" })
    $code = $LASTEXITCODE
    $text = $output -join [Environment]::NewLine
    if ($code -ne 0 -and -not $AllowFailure) { throw "$Program exited $code. $text" }
    [pscustomobject]@{ ExitCode = $code; Text = $text }
}

function Invoke-S3 {
    param([string[]]$Arguments, [string]$Mount, [switch]$AllowFailure)
    $options = @('run','--rm','--network','campus-wallet-backup_default',
                 '-e','AWS_ACCESS_KEY_ID','-e','AWS_SECRET_ACCESS_KEY',
                 '-e','AWS_EC2_METADATA_DISABLED=true','-e','AWS_MAX_ATTEMPTS=2')
    if ($Mount) { $options += @('--mount',"type=bind,source=$Mount,target=/evidence") }
    $options += @($awsImage,'--endpoint-url','http://minio:9000','--region','us-east-1','--no-cli-pager')
    Invoke-Native 'docker' ($options + $Arguments) -AllowFailure:$AllowFailure
}

function Write-Evidence([string]$Text) {
    Write-Host $Text
    Add-Content -LiteralPath $transcript -Value $Text -Encoding UTF8
}

function Get-Sha256([string]$Path) {
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

Push-Location -LiteralPath $project
$savedAccess = $env:AWS_ACCESS_KEY_ID
$savedSecret = $env:AWS_SECRET_ACCESS_KEY
try {
    if (-not (Test-Path -LiteralPath '.env')) {
        if ($Action -ne 'Start' -or $RunId -cnotmatch '^CWFB-[A-Z0-9-]{5,57}[A-Z0-9]$' -or
            $RunId -in 'CWFB-STUDENT01-RUN01','CWFB-DEFAULT-RUN') {
            throw 'Start with a unique -RunId, for example CWFB-YOUR-NAME-RUN01.'
        }
        $settings = @(
            "RUN_ID=$RunId",
            "ADMIN_TOKEN=$(New-Secret 32)",
            'DATABASE_URL=postgresql://yugabyte:yugabyte@yb1:5433/yugabyte',
            "S3_BUCKET=$($RunId.ToLowerInvariant())",
            "S3_ENDPOINT_URL=$minio",
            'S3_ENDPOINT_URL_INTERNAL=http://minio:9000',
            "AWS_ACCESS_KEY_ID=cwfb-$(New-Secret 10)",
            "AWS_SECRET_ACCESS_KEY=$(New-Secret 24)",
            'WORKER_DELAY_SECONDS=0',
            'LEASE_SECONDS=15'
        )
        [IO.File]::WriteAllLines((Join-Path $project '.env'), $settings, [Text.UTF8Encoding]::new($false))
    }
    $settings = ConvertFrom-StringData (Get-Content -LiteralPath '.env' -Raw)
    if ($RunId -and $settings.RUN_ID -cne $RunId) { throw 'The existing .env uses a different RUN_ID.' }
    $run = $settings.RUN_ID
    $bucket = $settings.S3_BUCKET
    $env:AWS_ACCESS_KEY_ID = $settings.AWS_ACCESS_KEY_ID
    $env:AWS_SECRET_ACCESS_KEY = $settings.AWS_SECRET_ACCESS_KEY
    $securityHeader = @{ 'X-Admin-Token' = $settings.ADMIN_TOKEN }

    switch ($Action) {
        'Start' {
            (Invoke-Native 'docker' @('compose','up','-d','--wait','--wait-timeout','240','minio','yb1')).Text
            $ready = Invoke-WebRequest -Uri "$minio/minio/health/ready" -TimeoutSec 10 -UseBasicParsing
            if ($ready.StatusCode -ne 200) { throw 'MinIO is not ready.' }
            $bucketCheck = Invoke-S3 @('s3api','head-bucket','--bucket',$bucket) -AllowFailure
            if ($bucketCheck.ExitCode -ne 0) {
                if ($bucketCheck.Text -notmatch '\(404\)|Not Found|NoSuchBucket') { throw $bucketCheck.Text }
                (Invoke-S3 @('s3api','create-bucket','--bucket',$bucket)).Text
            }
            (Invoke-Native 'docker' @('compose','up','--build','-d','--wait','--wait-timeout','180','api','backup-worker-1')).Text
            (Invoke-Native 'docker' @('compose','ps')).Text
            Invoke-RestMethod -Uri "$api/health" | ConvertTo-Json -Compress
        }
        'Test' {
            $recoveryTest = 'tests/test_integration.py::test_upload_backup_loss_and_restore'
            $invalidTest = 'tests/test_integration.py::test_invalid_uploads_leave_no_catalogue_or_s3_object'
            foreach ($test in $recoveryTest, $invalidTest) {
                Write-Output "PS> docker compose exec -T api pytest -q $test"
                (Invoke-Native 'docker' @('compose','exec','-T','api','pytest','-q',$test)).Text
            }
        }
        'Stop' {
            (Invoke-Native 'docker' @('compose','down')).Text
        }
        'Demo' {
            if (-not $EvidenceDirectory) {
                $EvidenceDirectory = 'evidence/local-demo-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
            }
            $outputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($EvidenceDirectory)
            if (Test-Path -LiteralPath $outputPath) { throw 'Choose a new evidence directory.' }
            [IO.Directory]::CreateDirectory($outputPath) | Out-Null
            $transcript = Join-Path $outputPath 'workflow.txt'
            $sample = Join-Path $outputPath 'sample.txt'
            $backupCopy = Join-Path $outputPath 'backup-copy.txt'
            $restoredCopy = Join-Path $outputPath 'restored-copy.txt'
            $started = [DateTimeOffset]::Now
            [IO.File]::WriteAllText($sample, "Campus recovery evidence for $run" + [char]10)
            $expected = Get-Sha256 $sample
            $size = (Get-Item -LiteralPath $sample).Length
            $health = Invoke-RestMethod -Uri "$api/health"
            if ($health.status -ne 'ok' -or $health.run_id -cne $run) { throw 'API health/RUN_ID mismatch.' }
            Write-Evidence "GET /health $($health | ConvertTo-Json -Compress)"
            Write-Evidence ((Invoke-Native 'docker' @('compose','ps')).Text)

            Write-Evidence "POST /files?owner_name=student-a, multipart sample.txt"
            $upload = (Invoke-Native 'curl.exe' @('--noproxy','127.0.0.1','-fsS','-X','POST',
                '-H',"X-Admin-Token: $($settings.ADMIN_TOKEN)",'-F',"file=@$sample",
                "$api/files?owner_name=student-a")).Text | ConvertFrom-Json
            Write-Evidence ($upload | ConvertTo-Json -Compress)
            if ($upload.run_id -cne $run -or $upload.sha256 -cne $expected -or $upload.size_bytes -ne $size) {
                throw 'Upload metadata did not match the local sample.'
            }
            $fileId = [Guid]::Parse($upload.file_id).ToString()
            $at = [DateTimeOffset]::Now.AddSeconds(60)
            do {
                $entry = Invoke-RestMethod -Uri "$api/files/$fileId"
                if ($entry.file.status -eq 'BACKED_UP' -and $entry.backup_job.status -eq 'VERIFIED') { break }
                if ($entry.backup_job.status -eq 'FAILED' -or [DateTimeOffset]::Now -ge $at) {
                    throw "Backup verification did not finish: $($entry.backup_job.status)"
                }
                Start-Sleep -Seconds 1
            } while ($true)
            Write-Evidence "GET /files/$fileId $($entry | ConvertTo-Json -Depth 5 -Compress)"
            $workerOutput = (Invoke-Native 'docker' @('compose','logs','--tail','50','backup-worker-1')).Text
            Write-Evidence "Worker log for $fileId"
            $workerLines = @($workerOutput -split '\r?\n' | Where-Object { $_ -like "*$fileId*" })
            if (-not ($workerLines -match 'backup claimed') -or -not ($workerLines -match 'backup verified')) {
                throw 'Worker claim/verification lines were not found for this file.'
            }
            Write-Evidence ($workerLines -join [Environment]::NewLine)

            $originalKey = "originals/$run/$fileId/sample.txt"
            $backupKey = "backups/$run/$fileId/sample.txt"
            Write-Evidence 'Independent signed S3 listings'
            foreach ($prefix in "originals/$run/$fileId/","backups/$run/$fileId/") {
                Write-Evidence ((Invoke-S3 @('s3','ls',"s3://$bucket/$prefix",'--recursive')).Text)
            }
            Write-Evidence ((Invoke-S3 @('s3','cp',"s3://$bucket/$backupKey",'/evidence/backup-copy.txt',
                '--no-progress') -Mount $outputPath).Text)
            $backupSha = Get-Sha256 $backupCopy
            Write-Evidence "sample.txt        SHA-256 $expected"
            Write-Evidence "backup-copy.txt   SHA-256 $backupSha"
            if ($backupSha -cne $expected) { throw 'Independent backup hash mismatch.' }

            $privateStatus = (Invoke-Native 'curl.exe' @('--noproxy','127.0.0.1','-sS','-o','NUL','-w',
                '%{http_code}',"$minio/$bucket/$backupKey")).Text.Trim()
            Write-Evidence "Unsigned GET for the stored backup: HTTP $privateStatus"
            if ($privateStatus -ne '403') { throw 'MinIO did not reject an unsigned object read.' }

            Write-Evidence "PS> docker compose exec -T api python scripts/simulate_loss.py $originalKey"
            Write-Evidence ((Invoke-Native 'docker' @('compose','exec','-T','api','python',
                'scripts/simulate_loss.py',$originalKey)).Text)
            $missing = Invoke-S3 @('s3api','head-object','--bucket',$bucket,'--key',$originalKey) -AllowFailure
            Write-Evidence "Signed HEAD for deleted original: $($missing.Text)"
            if ($missing.ExitCode -eq 0 -or $missing.Text -notmatch '\(404\)|Not Found|NoSuchKey') {
                throw 'The exact original key was not confirmed absent.'
            }
            Invoke-S3 @('s3api','head-object','--bucket',$bucket,'--key',$backupKey) | Out-Null
            Write-Evidence 'Signed HEAD for the backup still succeeds.'

            $restored = Invoke-RestMethod -Uri "$api/files/$fileId/restore" -Method Post -Headers $securityHeader
            Write-Evidence "POST /files/$fileId/restore $($restored | ConvertTo-Json -Compress)"
            Invoke-Native 'curl.exe' @('--noproxy','127.0.0.1','-fsS',
                "$api/files/$fileId/download/restored",'-o',$restoredCopy) | Out-Null
            $restoredSha = Get-Sha256 $restoredCopy
            $exact = [Convert]::ToBase64String([IO.File]::ReadAllBytes($sample)) -ceq
                     [Convert]::ToBase64String([IO.File]::ReadAllBytes($restoredCopy))
            Write-Evidence "restored-copy.txt SHA-256 $restoredSha"
            if ($restored.status -ne 'RESTORED' -or $restoredSha -cne $expected -or -not $exact) {
                throw 'Restored file did not match the sample.'
            }
            Write-Evidence 'RESTORE TEST PASSED: original and restored bytes are identical.'
            [ordered]@{
                run_id = $run
                file_id = $fileId
                bucket = $bucket
                started = $started.ToString('o')
                ended = [DateTimeOffset]::Now.ToString('o')
                size_bytes = $size
                original_key = $originalKey
                backup_key = $backupKey
                restored_key = $restored.restored_key
                original_sha256 = $expected
                backup_sha256 = $backupSha
                restored_sha256 = $restoredSha
                original_head = 404
                unsigned_get = [int]$privateStatus
                catalogue_backup_status = $entry.file.status
                backup_job_status = $entry.backup_job.status
                restored_status = $restored.status
                bytes_identical = $exact
            } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $outputPath 'result.json') -Encoding UTF8
        }
    }
} finally {
    $env:AWS_ACCESS_KEY_ID = $savedAccess
    $env:AWS_SECRET_ACCESS_KEY = $savedSecret
    Pop-Location
}
