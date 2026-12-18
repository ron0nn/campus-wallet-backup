import hashlib
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from contextlib import closing

import boto3
import httpx
import pytest
from botocore.exceptions import ClientError

from scripts.simulate_loss import LossSimulationError, simulate_loss

BASE = os.getenv("API_URL", "http://localhost:8000")
TOKEN = os.environ["ADMIN_TOKEN"]
RUN_ID = os.environ["RUN_ID"]
BUCKET = os.environ["S3_BUCKET"]
HEADERS = {"X-Admin-Token": TOKEN}
client = httpx.Client(base_url=BASE, timeout=30)
s3 = boto3.client(
    "s3",
    endpoint_url=os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000",
)

def account(name, balance):
    response = client.post("/accounts", json={"owner_name": f"{name}-{uuid.uuid4()}",
        "initial_balance": str(balance)}, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()["account_id"]

def transfer(sender, receiver, amount, key=None):
    return client.post("/transfers", json={"from_account": sender, "to_account": receiver,
        "amount": str(amount)}, headers={**HEADERS, "Idempotency-Key": key or str(uuid.uuid4())})

def wait_file(file_id, wanted, seconds=45):
    deadline = time.time() + seconds
    while time.time() < deadline:
        response = client.get(f"/files/{file_id}")
        if response.status_code == 200 and response.json()["file"]["status"] in wanted:
            return response.json()
        time.sleep(1)
    pytest.fail(f"File {file_id} did not reach {wanted}")

@pytest.fixture(scope="module")
def wallet():
    return account("sender", 1000), account("receiver", 50)

def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["run_id"] == RUN_ID

def test_wallet_transfer_and_idempotency(wallet):
    sender, receiver = wallet
    key = f"test-{uuid.uuid4()}"
    first = transfer(sender, receiver, 25, key)
    second = transfer(sender, receiver, 25, key)
    assert first.status_code == 201 and second.status_code == 200
    assert first.json()["transfer_id"] == second.json()["transfer_id"]
    assert transfer(sender, receiver, 26, key).status_code == 409


def test_concurrent_last_balance():
    sender = account("race", 100)
    receivers = [account("left", 0), account("right", 0)]
    gate = Barrier(2, timeout=10)

    def spend(receiver):
        gate.wait()
        return transfer(sender, receiver, 80)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(spend, receivers))
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert next(r for r in responses if r.status_code == 409).json()["detail"] == "Insufficient balance"
    balances = {item["account_id"]: item["balance"] for item in client.get("/accounts").json()}
    assert balances[sender] == "20.00"
    assert sorted(balances[key] for key in receivers) == ["0.00", "80.00"]

def test_two_ledger_entries(wallet):
    sender, receiver = wallet
    result = transfer(sender, receiver, 5).json()
    entries = client.get(f"/ledger/{result['transfer_id']}").json()
    assert len(entries) == 2
    assert {e["direction"] for e in entries} == {"DEBIT", "CREDIT"}

def test_insufficient_balance(wallet):
    sender, receiver = wallet
    poor = account("poor", 10)
    response = transfer(poor, receiver, 11)
    assert response.status_code == 409

def test_receipt_is_backed_up(wallet):
    sender, receiver = wallet
    result = transfer(sender, receiver, 3).json()
    file_id = result["receipt"]["file_id"]
    details = wait_file(file_id, {"BACKED_UP"})
    assert details["file"]["file_kind"] == "RECEIPT"
    assert details["backup_job"]["status"] == "VERIFIED"

def read_s3_object(key):
    response = s3.get_object(Bucket=BUCKET, Key=key)
    with closing(response["Body"]) as stream:
        return stream.read()


def test_upload_backup_loss_and_restore():
    owner = "pytest"
    filename = "evidence.txt"
    content = f"original evidence for {RUN_ID} {uuid.uuid4()}".encode()
    expected_sha256 = hashlib.sha256(content).hexdigest()
    response = client.post(
        "/files",
        params={"owner_name": owner},
        files={"file": (filename, content)},
        headers=HEADERS,
    )
    assert response.status_code == 201, response.text
    upload = response.json()
    file_id = upload["file_id"]
    assert upload["run_id"] == RUN_ID
    assert upload["sha256"] == expected_sha256
    assert upload["status"] == "UPLOADED"

    details = wait_file(file_id, {"BACKED_UP"})
    expected_metadata = {
        "file_id": file_id,
        "run_id": RUN_ID,
        "owner_name": owner,
        "original_name": filename,
        "file_kind": "UPLOAD",
        "sha256": expected_sha256,
        "size_bytes": len(content),
        "status": "BACKED_UP",
    }
    assert {key: details["file"][key] for key in expected_metadata} == expected_metadata
    assert details["backup_job"]["status"] == "VERIFIED"

    original_key = f"originals/{RUN_ID}/{file_id}/{filename}"
    backup_key = f"backups/{RUN_ID}/{file_id}/{filename}"
    original_bytes = read_s3_object(original_key)
    backup_bytes = read_s3_object(backup_key)
    assert original_bytes == backup_bytes == content
    assert hashlib.sha256(original_bytes).hexdigest() == expected_sha256
    assert hashlib.sha256(backup_bytes).hexdigest() == expected_sha256

    with pytest.raises(LossSimulationError, match="original object key in the current run"):
        simulate_loss(backup_key)

    simulate_loss(original_key)
    with pytest.raises(ClientError) as missing:
        s3.head_object(Bucket=BUCKET, Key=original_key)
    assert missing.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404
    assert read_s3_object(backup_key) == content

    response = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert response.status_code == 200, response.text
    restored = response.json()
    restored_key = f"restored/{RUN_ID}/{file_id}/{filename}"
    assert restored["file_id"] == file_id
    assert restored["status"] == "RESTORED"
    assert restored["restored_key"] == restored_key
    assert restored["sha256"] == expected_sha256

    details = wait_file(file_id, {"RESTORED"})
    assert details["file"]["sha256"] == expected_sha256
    assert details["backup_job"]["status"] == "VERIFIED"
    downloaded = client.get(f"/files/{file_id}/download/restored")
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == read_s3_object(restored_key) == content
    assert hashlib.sha256(downloaded.content).hexdigest() == expected_sha256


def test_invalid_uploads_leave_no_catalogue_or_s3_object():
    filename = f"invalid-{uuid.uuid4().hex}.txt"
    upload = {"file": (filename, b"not admitted")}
    unauthenticated = client.post("/files", files=upload)
    assert unauthenticated.status_code == 401, unauthenticated.text

    empty = client.post("/files", files={"file": (filename, b"")}, headers=HEADERS)
    assert empty.status_code == 422, empty.text

    too_large = client.post(
        "/files",
        files={"file": (filename, b"x" * (5 * 1024 * 1024 + 1))},
        headers=HEADERS,
    )
    assert too_large.status_code == 413, too_large.text

    invalid_owner = client.post(
        "/files", params={"owner_name": "   "}, files=upload, headers=HEADERS
    )
    assert invalid_owner.status_code == 422, invalid_owner.text

    catalogue = client.get("/files")
    assert catalogue.status_code == 200, catalogue.text
    assert all(row["original_name"] != filename for row in catalogue.json())
    pages = s3.get_paginator("list_objects_v2").paginate(
        Bucket=BUCKET, Prefix=f"originals/{RUN_ID}/"
    )
    for page in pages:
        assert all(not obj["Key"].endswith(f"/{filename}") for obj in page.get("Contents", []))
