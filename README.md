# Campus Wallet, Receipt Backup and Recovery

CSS4004 Distributed and Cloud Computing reference project.

This repository combines two assessments in one system:

- **Endterm pre-defense (40 points):** file upload, S3 catalogue metadata, SHA-256 verification, backup, simulated original loss, and restore.
- **Final project (100 points):** atomic campus-wallet transfers, double-entry ledger entries, deterministic JSON receipts, receipt backup, three YugabyteDB nodes, two backup workers, lease recovery, Raft failure experiments, and a full local Docker Compose deployment.

## Architecture

FastAPI writes wallet and catalogue data to YugabyteDB YSQL. Ordinary uploads and generated wallet receipts are stored in MinIO, a self-hosted S3-compatible object store running on your own machine, under `originals/`. Backup workers copy objects to `backups/`, download them again, and compare SHA-256 hashes before marking jobs `VERIFIED`. Restore copies a verified backup to `restored/` and verifies the restored bytes.

A wallet transaction and its pending receipt metadata commit together in YugabyteDB. Receipt generation and S3 upload happen afterward in a worker. The receipt key and JSON content are deterministic, so retries do not create another financial transaction. Do not claim that YugabyteDB and S3 commit atomically.

## Prerequisites

- Python 3.12
- Docker with Docker Compose
- AWS CLI (used as an S3-compatible client for your local MinIO)
- A local MinIO object store (one Docker container in the Compose file, no cloud account needed)
- At least 8 GB free RAM for the final three-node local cluster
- Git

## Endterm on Windows

Start Docker Desktop with the Linux engine. In PowerShell, run these commands from the repository root. The first command creates `.env` with random local credentials and a private bucket if you are starting from a fresh clone.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File scripts/endterm.ps1 Start -RunId CWFB-REVIEWER-RUN01
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File scripts/endterm.ps1 Demo
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File scripts/endterm.ps1 Test
~~~

On the author's machine, `Start` uses the existing `.env` and `CWFB-BERGELDI-ARON-20261206-RUN01`. Run it without the `-RunId` parameter there.

`Start` waits for MinIO and one YugabyteDB node, checks the bucket through the official AWS CLI container, and starts FastAPI and `backup-worker-1`. The short `yb1-volume-init` container sets ownership of the named database volume to the database image's UID and GID before startup. The four long-running services use loopback host ports. APIs are at `http://127.0.0.1:8000`, with OpenAPI at `/docs` and the MinIO console at `http://127.0.0.1:9001`.

### Demonstration and evidence

1. Show `GET /health` with `status=ok` and the run ID. `POST /files?owner_name=student-a` uploads a small multipart file using the local `X-Admin-Token` header.
2. Show `GET /files/{file_id}`. The catalogue holds the owner, file name, size, SHA-256, and status. The worker claims a pending job and reads and checks both stored objects before recording `BACKED_UP` and `VERIFIED`.
3. Compare the sample hash with the independently downloaded backup. The run's three object namespaces are `originals/`, `backups/`, and `restored/`, each followed by `RUN_ID/file_id/filename`.
4. Run `scripts/simulate_loss.py` with the exact original key. Its guard checks the catalogue, verified job, and backup bytes. A signed S3 `HEAD` shows that the original is absent.
5. Show `POST /files/{file_id}/restore`, followed by `GET /files/{file_id}/download/restored`. The demo compares SHA-256 digests and the actual bytes.

`Demo` records the workflow in a fresh directory under `evidence/`. Its default `local-demo-` directories are ignored by Git. The assessed run and raw `pytest` output are saved under [evidence](evidence/). `Test` runs the tutorial's file integration test and the invalid-upload test. The report and five slides are under [report](report/).

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File scripts/endterm.ps1 Stop
~~~

This stops the project and keeps the MinIO and YugabyteDB volumes for another rehearsal. Keep local credentials in `.env`. The AWS CLI joins the project network and signs S3 requests to the local MinIO endpoint.

### Source and scope

The reference code comes from the course handout *Campus Wallet, Receipt Backup and Recovery — Full Lab Tutorial*, Part C. Endterm adaptations cover local startup, file validation, worker run isolation, restore verification, guarded loss simulation, and integration evidence. Codex assisted with implementation, test execution, and documentation. The assessed scenario uses one machine, one database node, and one backup worker.

- [AWS CLI container commands](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-docker.html)
- [YugabyteDB Docker quick start](https://docs.yugabyte.com/stable/quick-start/docker/)
- [MinIO upstream release used by the tutorial mirror](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z)

## Final defense on Windows

Use a clean checkout of `final-release` with Docker Desktop running in Linux mode.
Stop the Endterm stack before starting Final because both use the same local ports.
Keep the original volumes. The Final launcher uses project `campus-wallet-final`
and a separate ignored `.env.final` so the Endterm checkout stays usable.

Run the initializer **once** on a new machine with your own unique uppercase ID.
On a repeat deployment retain the existing local configuration and secrets.
The initializer creates random credentials, the three-host connection and local
memory settings for YugabyteDB. Allow approximately 8 GB free on the host.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File scripts/init-final.ps1 -RunId CWFB-YOURNAME-FINAL-01
function Start-WalletDemo { powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File scripts/final.ps1 @args }
Start-WalletDemo Start
Start-WalletDemo Status
Start-WalletDemo Accounts
Start-WalletDemo Pay
Start-WalletDemo Repeat
Start-WalletDemo Receipt
Start-WalletDemo Lose
Start-WalletDemo Restore
Start-WalletDemo Race
Start-WalletDemo Audit
~~~

Start waits for the three SQL servers and MinIO, builds the application images,
creates the private bucket if missing, and starts the API and two workers.
The API runs at http://127.0.0.1:8000 and the dashboard at http://127.0.0.1:15433.
Accounts records fresh UUIDs in the ignored .final-session.json. Pay uses 25 credits.
Repeat expects HTTP 200 and the same ID. Receipt checks both S3 objects against
the transfer and journal. Lose removes only the verified demo receipt's original.
Restore writes to restored/. Race uses a third account with 100 credits.
Run Accounts again for a fresh demonstration.

Run the following experiments separately. Lease temporarily recreates the workers
with a 10-second delay, stops the first worker after a claim, observes a second
attempt after the 15-second lease, and restores normal settings. Load sends 50
one-credit transfers using the demo accounts. Use 1, 5 and 10 clients in turn.

~~~powershell
Start-WalletDemo Lease
Start-WalletDemo Leaders
Start-WalletDemo Test
Start-WalletDemo Load -Clients 1
Start-WalletDemo Load -Clients 5
Start-WalletDemo Load -Clients 10
Start-WalletDemo Audit
~~~

For B6, record Audit and Leaders before testing. In another terminal during Load,
run `docker compose --env-file .env.final --profile cluster stop yb2`. Record
Leaders, the dashboard, load output and Audit. Start yb2 again and wait for three
live replicas. Only then stop yb2 and yb3 together. Try a transfer with a fresh
key, record the error, start both nodes and verify membership, the key, balances
and journals. A timeout has an unknown outcome until checked against the ledger.
Perform this only on the local test database.

For a persistence check run `Start-WalletDemo Stop` followed by `Start-WalletDemo Start`,
then compare Audit and the receipt catalogue with the earlier results. Stop uses down
without volume removal. Three containers share one host. A disk failure can affect
every database replica and both MinIO copies.

## Manual cluster settings for the tutorial

Set the multi-host connection string in `.env`:

```text
DATABASE_URL=postgresql://yugabyte:yugabyte@yb1:5433,yb2:5433,yb3:5433/yugabyte?target_session_attrs=any
```

Then start the remaining database nodes and second worker:

```bash
docker compose --profile cluster up -d yb2 yb3
docker compose --profile cluster up -d --build api backup-worker-1 backup-worker-2
```

Check membership through `yb_servers()`. Inspect Raft leadership in the YugabyteDB tablet UI. Leadership is per tablet; there is not one global database leader.

## Main API routes

| Method | Route | Purpose |
|---|---|---|
| GET | `/health` | Check YugabyteDB, MinIO (S3), and `RUN_ID` |
| POST | `/accounts` | Create a wallet account |
| GET | `/accounts` | List accounts for the current run |
| POST | `/transfers` | Make an idempotent atomic transfer |
| GET | `/transfers/{transfer_id}` | Read a transfer and receipt metadata |
| GET | `/ledger/{transfer_id}` | Read its DEBIT and CREDIT entries |
| POST | `/files` | Upload an ordinary file |
| GET | `/files` | List catalogue records for the current run |
| GET | `/files/{file_id}` | Read file and backup-job status |
| GET | `/files/{file_id}/download/{copy_kind}` | Download `original`, `backup`, or `restored` |
| POST | `/files/{file_id}/restore` | Restore from a verified backup |

Mutating routes require `X-Admin-Token`. Transfers also require a unique `Idempotency-Key` containing 3–100 characters.

## Integration tests

Run tests only against your own environment and test `RUN_ID`:

```bash
docker compose exec api pytest -q tests/test_integration.py
```

For the short endterm defense, run only:

```bash
docker compose exec api pytest -q tests/test_integration.py::test_upload_backup_loss_and_restore
```

The recovery test deletes only the original object in MinIO. Never delete the backup during the loss exercise.

## Load test

Set `SENDER_ID` and `RECEIVER_ID` to funded accounts with enough balance for every request. Use small transfers and unique idempotency keys:

```bash
export API_URL=http://localhost:8000
export SENDER_ID='your-sender-uuid'
export RECEIVER_ID='your-receiver-uuid'
export REQUEST_COUNT=50
export CONCURRENCY=5
docker compose exec -e API_URL -e ADMIN_TOKEN -e SENDER_ID -e RECEIVER_ID \
-e REQUEST_COUNT -e CONCURRENCY \
api python scripts/load_transfers.py
```

Run load tests only against your own local deployment. Save raw output for the report.

## Evidence and submission

Keep these directories in your repository:

- `evidence/`: run manifest, raw test output, SQL results, checksum comparisons, deployment identifiers, and failure experiment records.
- `report/`: concise endterm summary or final report.
- `slides/`: five endterm slides or 10–12 final slides.

Every final screenshot and report must be traceable to the same `RUN_ID` and Git commit. Do not invent successful writes during quorum loss or copy performance values from another run.

## Deployment summary

Deploy the same Compose file from your final Git tag on your own machine with docker compose --profile cluster up -d --build and the settings from .env. The MinIO object store ships in the same Compose stack, so no extra services are needed; keep strong MinIO credentials in .env and never commit them. Everything stays local: the API listens on http://localhost:8000, MinIO on http://localhost:9000, and the database and workers communicate over the private Compose network.

Persistent Docker volumes are not backups. The three database containers on one host demonstrate container/process failure, not host-level high availability.

## Security and integrity rules

- Never commit credentials, tokens, private keys, or `.env`.
- Do not expose ports 5433, 7000, 9000, or 15433 publicly.
- Keep the stack local: do not forward or expose its ports beyond your own machine.
- Recover the cluster fully between destructive experiments.
- Record software versions and disclose AI assistance.
- You must understand and be able to modify every part of the submitted code.
