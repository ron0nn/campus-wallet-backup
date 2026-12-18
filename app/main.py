import hashlib
import io
import json
import random
import time
import uuid
from contextlib import asynccontextmanager, contextmanager, suppress
from decimal import Decimal
from urllib.parse import quote

import psycopg
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .config import settings
from .db import connect, init_db, money
from .storage import copy_object, delete_object, get_bytes, put_bytes, s3

@asynccontextmanager
async def lifespan(_app):
    init_db()
    yield

app = FastAPI(title="Campus Wallet and File Recovery Lab", lifespan=lifespan)
MAX_FILE_BYTES = 5 * 1024 * 1024

class AccountIn(BaseModel):
    owner_name: str = Field(min_length=1, max_length=60)
    initial_balance: Decimal = Field(ge=0, le=999999)

class TransferIn(BaseModel):
    from_account: uuid.UUID
    to_account: uuid.UUID
    amount: Decimal = Field(gt=0, le=100000, decimal_places=2)

def require_admin(x_admin_token: str | None):
    if x_admin_token != settings.admin_token:
        raise HTTPException(status_code=401, detail="Valid X-Admin-Token is required")

@contextmanager
def storage_request(missing_status: int = 404, missing_detail: str = "Object not found"):
    try:
        yield
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "NotFound", "404"}:
            raise HTTPException(missing_status, missing_detail) from exc
        raise HTTPException(503, "Object storage is unavailable") from exc
    except BotoCoreError as exc:
        raise HTTPException(503, "Object storage is unavailable") from exc

def public_file(row):
    return {
        "file_id": str(row["file_id"]),
        "run_id": row["run_id"],
        "owner_name": row["owner_name"],
        "original_name": row["original_name"],
        "file_kind": row["file_kind"],
        "transfer_id": str(row["transfer_id"]) if row["transfer_id"] else None,
        "sha256": row["sha256"],
        "size_bytes": row["size_bytes"],
        "status": row["status"],
    }

def public_transfer(row, receipt=None):
    return {
        "transfer_id": str(row["transfer_id"]),
        "run_id": row["run_id"],
        "idempotency_key": row["idempotency_key"],
        "from_account": str(row["from_account"]),
        "to_account": str(row["to_account"]),
        "amount": money(row["amount"]),
        "status": row["status"],
        "receipt": public_file(receipt) if receipt else None,
    }

def get_transfer_with_receipt(transfer_id):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM transfers WHERE transfer_id=%s AND run_id=%s",
                    (transfer_id, settings.run_id))
        transfer = cur.fetchone()
        if not transfer:
            raise HTTPException(404, "Transfer not found")
        cur.execute("SELECT * FROM files WHERE transfer_id=%s", (transfer_id,))
        return public_transfer(transfer, cur.fetchone())

@app.get("/health")
def health():
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 AS ok")
            cur.fetchone()
        s3.head_bucket(Bucket=settings.s3_bucket)
        return {"status": "ok", "run_id": settings.run_id}
    except Exception as exc:
        raise HTTPException(503, f"Dependency unavailable: {type(exc).__name__}")

@app.post("/accounts", status_code=201)
def create_account(body: AccountIn, x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    account_id = uuid.uuid4()
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO accounts(account_id,run_id,owner_name,balance) VALUES (%s,%s,%s,%s)",
                (account_id, settings.run_id, body.owner_name, body.initial_balance),
            )
            conn.commit()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "This owner_name already exists in this run")
    return {"account_id": str(account_id), "owner_name": body.owner_name,
            "balance": money(body.initial_balance), "run_id": settings.run_id}

@app.get("/accounts")
def list_accounts():
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM accounts WHERE run_id=%s ORDER BY owner_name", (settings.run_id,))
        return [{"account_id": str(r["account_id"]), "owner_name": r["owner_name"],
                 "balance": money(r["balance"])} for r in cur.fetchall()]

@app.post("/transfers", status_code=201)
def transfer(body: TransferIn, response: Response, idempotency_key: str = Header(alias="Idempotency-Key"),
             x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    if body.from_account == body.to_account:
        raise HTTPException(422, "Sender and receiver must be different")
    if not 3 <= len(idempotency_key) <= 100:
        raise HTTPException(422, "Idempotency-Key must contain 3–100 characters")

    for attempt in range(6):
        try:
            return post_transfer(body, idempotency_key, response)
        except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
            # Only retry transactions that the database has aborted.
            if attempt == 5:
                raise HTTPException(503, "Conflict persists. Retry with the same key.")
            time.sleep(random.uniform(0.01, 0.03) * 2**attempt)
        except psycopg.OperationalError as exc:
            raise HTTPException(503, "Database unavailable. Check the same key on retry.") from exc


def post_transfer(body, idempotency_key, response):
    with connect() as conn, conn.cursor() as cur:

        cur.execute("SELECT * FROM accounts WHERE account_id IN (%s,%s) AND run_id=%s "
                    "ORDER BY account_id FOR UPDATE",
                    (body.from_account, body.to_account, settings.run_id))
        rows = cur.fetchall()
        if len(rows) != 2:
            raise HTTPException(404, "Sender or receiver account not found")
        # A simultaneous request may have posted while this one waited for the locks.
        cur.execute("SELECT * FROM transfers WHERE run_id=%s AND idempotency_key=%s",
                    (settings.run_id, idempotency_key))
        existing = cur.fetchone()
        if existing:
            return replay_transfer(cur, existing, body, response)
        accounts = {r["account_id"]: r for r in rows}
        sender = accounts[body.from_account]
        if sender["balance"] < body.amount:
            raise HTTPException(409, "Insufficient balance")

        transfer_id, file_id = uuid.uuid4(), uuid.uuid4()
        try:
            cur.execute("UPDATE accounts SET balance=balance-%s WHERE account_id=%s",
                        (body.amount, body.from_account))
            cur.execute("UPDATE accounts SET balance=balance+%s WHERE account_id=%s",
                        (body.amount, body.to_account))
            cur.execute(
                "INSERT INTO transfers(transfer_id,run_id,idempotency_key,"
                "from_account,to_account,amount,status) "
                "VALUES (%s,%s,%s,%s,%s,%s,'RECEIPT_PENDING')",
                (transfer_id, settings.run_id, idempotency_key, body.from_account,
                 body.to_account, body.amount),
            )
            for account_id, direction in [(body.from_account, "DEBIT"), (body.to_account, "CREDIT")]:
                cur.execute("INSERT INTO ledger_entries(entry_id,transfer_id,"
                            "account_id,direction,amount) "
                            "VALUES (%s,%s,%s,%s,%s)",
                            (uuid.uuid4(), transfer_id, account_id, direction, body.amount))
            cur.execute(
                "INSERT INTO files(file_id,run_id,owner_name,original_name,"
                "file_kind,transfer_id,status) "
                "VALUES (%s,%s,%s,%s,'RECEIPT',%s,'PENDING')",
                (file_id, settings.run_id, "wallet-service",
                 f"receipt-{transfer_id}.json", transfer_id),
            )
            conn.commit()
        except psycopg.errors.UniqueViolation:
            conn.rollback()
            cur.execute("SELECT * FROM transfers WHERE run_id=%s AND idempotency_key=%s",
                        (settings.run_id, idempotency_key))
            existing = cur.fetchone()
            if not existing:
                raise
            return replay_transfer(cur, existing, body, response)
        return get_transfer_with_receipt(transfer_id)


def replay_transfer(cur, existing, body, response):
    if (existing["from_account"], existing["to_account"], existing["amount"]) != (
        body.from_account, body.to_account, body.amount
    ):
        raise HTTPException(409, "This key was used for a different transfer")
    response.status_code = 200
    cur.execute("SELECT * FROM files WHERE transfer_id=%s", (existing["transfer_id"],))
    return public_transfer(existing, cur.fetchone())

@app.get("/transfers/{transfer_id}")
def read_transfer(transfer_id: uuid.UUID):
    return get_transfer_with_receipt(transfer_id)

@app.get("/ledger/{transfer_id}")
def read_ledger(transfer_id: uuid.UUID):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT l.* FROM ledger_entries l JOIN transfers t USING(transfer_id) "
                    "WHERE transfer_id=%s AND t.run_id=%s ORDER BY direction",
                    (transfer_id, settings.run_id))
        rows = cur.fetchall()
        if not rows:
            raise HTTPException(404, "No ledger entries found")
        return [{"entry_id": str(r["entry_id"]), "account_id": str(r["account_id"]),
                 "direction": r["direction"], "amount": money(r["amount"])} for r in rows]

@app.post("/files", status_code=201)
async def upload_file(owner_name: str = "student", file: UploadFile = File(...),
                      x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    owner_name = owner_name.strip()
    if not 1 <= len(owner_name) <= 60:
        raise HTTPException(422, "owner_name must be between 1 and 60 characters")
    filename = file.filename or ""
    if (not filename.strip() or filename in {".", ".."} or "/" in filename
            or "\\" in filename or any(ord(char) < 32 for char in filename)
            or len(filename.encode("utf-8")) > 255):
        raise HTTPException(422, "A valid filename without path components is required")
    data = await file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, "Maximum file size is 5 MiB")
    if not data:
        raise HTTPException(422, "Empty files are not allowed")
    file_id = uuid.uuid4()
    key = f"originals/{settings.run_id}/{file_id}/{filename}"
    with storage_request():
        digest = put_bytes(key, data)
    commit_attempted = False
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO files(file_id,run_id,owner_name,original_name,"
                "file_kind,original_key,sha256,size_bytes,status) "
                "VALUES (%s,%s,%s,%s,'UPLOAD',%s,%s,%s,'UPLOADED')",
                (file_id, settings.run_id, owner_name, filename, key, digest, len(data)),
            )
            cur.execute("INSERT INTO backup_jobs(job_id,file_id,status) VALUES (%s,%s,'PENDING')",
                        (uuid.uuid4(), file_id))
            commit_attempted = True
            conn.commit()
    except psycopg.Error as exc:
        # A lost commit response can mean the catalogue transaction succeeded.
        if not commit_attempted:
            with suppress(BotoCoreError, ClientError):
                delete_object(key)
        raise HTTPException(503, "File catalogue is unavailable") from exc
    return {"file_id": str(file_id), "sha256": digest, "size_bytes": len(data),
            "status": "UPLOADED", "run_id": settings.run_id}

@app.get("/files")
def list_files():
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM files WHERE run_id=%s ORDER BY created_at DESC", (settings.run_id,))
        return [public_file(r) for r in cur.fetchall()]

@app.get("/files/{file_id}")
def file_details(file_id: uuid.UUID):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM files WHERE file_id=%s AND run_id=%s", (file_id, settings.run_id))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "File not found")
        cur.execute("SELECT status,worker_id,attempts,last_error "
                    "FROM backup_jobs WHERE file_id=%s", (file_id,))
        return {"file": public_file(row), "backup_job": cur.fetchone()}

@app.get("/files/{file_id}/download/{copy_kind}")
def download_file(file_id: uuid.UUID, copy_kind: str):
    if copy_kind not in {"original", "backup", "restored"}:
        raise HTTPException(422, "copy_kind must be original, backup, or restored")
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM files WHERE file_id=%s AND run_id=%s", (file_id, settings.run_id))
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, "File not found")
    key = row[f"{copy_kind}_key"]
    if not key:
        raise HTTPException(404, f"No {copy_kind} copy is available")
    with storage_request(missing_detail=f"No {copy_kind} copy is available"):
        data = get_bytes(key)
    filename = quote(row["original_name"], safe="")
    return Response(data, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
    })

@app.post("/files/{file_id}/restore")
def restore_file(file_id: uuid.UUID, x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT f.*,j.status AS job_status FROM files f "
                    "JOIN backup_jobs j ON j.file_id=f.file_id "
                    "WHERE f.file_id=%s AND f.run_id=%s", (file_id, settings.run_id))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "File or backup job not found")
        if row["job_status"] != "VERIFIED" or not row["backup_key"]:
            raise HTTPException(409, "A verified backup is required")
        restored_key = f"restored/{settings.run_id}/{file_id}/{row['original_name']}"
        with storage_request(409, "Verified backup object is missing"):
            backup = get_bytes(row["backup_key"])
            if hashlib.sha256(backup).hexdigest() != row["sha256"]:
                raise HTTPException(409, "Backup checksum does not match catalogue")
            copy_object(row["backup_key"], restored_key)
        with storage_request(503, "Restored object could not be read"):
            restored = get_bytes(restored_key)
        if hashlib.sha256(restored).hexdigest() != row["sha256"]:
            raise HTTPException(500, "Restored checksum does not match catalogue")
        cur.execute("UPDATE files SET restored_key=%s,status='RESTORED',"
                    "updated_at=now() WHERE file_id=%s AND run_id=%s",
                    (restored_key, file_id, settings.run_id))
        conn.commit()
    return {"file_id": str(file_id), "status": "RESTORED", "restored_key": restored_key,
            "sha256": row["sha256"]}
