"""Run one visible step at a time from the API container."""
import argparse
import hashlib
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
from botocore.exceptions import ClientError

from app.config import settings
from app.db import connect
from app.storage import get_bytes, s3
from scripts.simulate_loss import simulate_loss

client = httpx.Client(base_url="http://127.0.0.1:8000", timeout=45, trust_env=False)
admin = {"X-Admin-Token": settings.admin_token}


def show(data):
    print(json.dumps(data, default=str, indent=2), flush=True)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def api(path, **kwargs):
    response = client.post(path, headers=admin, **kwargs) if kwargs else client.get(path)
    response.raise_for_status()
    return response.json()


def create_accounts():
    suffix = uuid.uuid4().hex[:8]
    result = []
    for name, initial in [("Aron", 1000), ("Mira", 100), ("Race", 100)]:
        owner = f"{name}-{settings.run_id}-{suffix}"
        result.append(api("/accounts", json={"owner_name": owner, "initial_balance": initial}))
    return result


def balances(ids):
    return {a["account_id"]: a["balance"] for a in api("/accounts") if a["account_id"] in ids}


def pay(sender, receiver, amount, key):
    return client.post("/transfers", headers={**admin, "Idempotency-Key": key},
                       json={"from_account": sender, "to_account": receiver, "amount": amount})


def payment(sender, receiver, replay):
    key = f"pay-{sender}"
    before = balances([sender, receiver])
    result = pay(sender, receiver, "25.00", key)
    result.raise_for_status()
    transfer = result.json()
    after = balances([sender, receiver])
    ledger = api("/ledger/" + transfer["transfer_id"])
    show({"http": result.status_code, "before": before, "after": after,
          "transfer": transfer, "ledger": ledger})
    check(result.status_code == (200 if replay else 201), "Unexpected payment status")
    check(after == {sender: "975.00", receiver: "125.00"}, "Unexpected balances")
    if replay:
        check(before == after, "Replay changed balances")
    check(sorted((e["direction"], e["account_id"], e["amount"]) for e in ledger) ==
          [("CREDIT", receiver, "25.00"), ("DEBIT", sender, "25.00")], "Invalid journal")


def race(sender, left, right):
    gate = Barrier(2, timeout=10)

    def spend(receiver):
        gate.wait()
        response = pay(sender, receiver, "80.00", f"race-{sender}-{receiver}")
        return {"status": response.status_code, "receiver": receiver, "result": response.json()}

    before = balances([sender, left, right])
    check(before[sender] == "100.00", "Use a fresh race account")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(spend, [left, right]))
    after = balances([sender, left, right])
    with connect() as db:
        posted = db.execute("SELECT count(*) AS n FROM transfers WHERE from_account=%s",
                            (sender,)).fetchone()["n"]
    show({"before": before, "responses": results, "after": after, "posted": posted})
    check(sorted(item["status"] for item in results) == [201, 409] and posted == 1
          and after[sender] == "20.00", "Race invariant failed")


def lookup(file_id):
    with connect() as db:
        row = db.execute(
            "SELECT f.*, j.worker_id, j.status AS job, j.attempts, j.lease_until "
            "FROM files f LEFT JOIN backup_jobs j USING(file_id) "
            "WHERE f.run_id=%s AND f.file_id=%s", (settings.run_id, file_id)).fetchone()
    check(row, "Unknown file for this run")
    return row


def receipt(file_id):
    deadline = time.monotonic() + 90
    row = lookup(file_id)
    while row["job"] != "VERIFIED" and time.monotonic() < deadline:
        time.sleep(1)
        row = lookup(file_id)
    check(row["file_kind"] == "RECEIPT" and row["job"] == "VERIFIED", "Receipt unavailable")
    show(api("/files/" + file_id))
    original = get_bytes(row["original_key"])
    backup = get_bytes(row["backup_key"])
    data = json.loads(original)
    transfer = api("/transfers/" + str(row["transfer_id"]))
    ledger = api("/ledger/" + transfer["transfer_id"])
    check(all(data[k] == transfer[k] for k in
              ("run_id", "transfer_id", "from_account", "to_account", "amount")), "Wrong receipt")
    check(data["ledger"] == [{k: item[k] for k in ("account_id", "amount", "direction")}
                             for item in ledger], "Wrong ledger")
    check(original == backup and hashlib.sha256(original).hexdigest() == row["sha256"],
          "Receipt copies differ")
    show({"receipt": data, "original": row["original_key"], "backup": row["backup_key"],
          "original_sha256": hashlib.sha256(original).hexdigest(),
          "backup_sha256": hashlib.sha256(backup).hexdigest(), "identical": original == backup})


def lose(file_id):
    row = lookup(file_id)
    check(row["file_kind"] == "RECEIPT" and row["status"] == "BACKED_UP",
          "Select a backed-up demo receipt")
    simulate_loss(row["original_key"])
    original = client.get(f"/files/{file_id}/download/original")
    backup = client.get(f"/files/{file_id}/download/backup")
    show({"deleted_key": row["original_key"], "original_http": original.status_code,
          "backup_http": backup.status_code, "catalogue": api("/files/" + file_id)})
    check(original.status_code == 404 and backup.status_code == 200, "Loss check failed")


def restore(file_id):
    row = lookup(file_id)
    restored = api(f"/files/{file_id}/restore", json={})
    result = client.get(f"/files/{file_id}/download/restored")
    result.raise_for_status()
    digest = hashlib.sha256(result.content).hexdigest()
    identical = result.content == get_bytes(row["backup_key"])
    show({"restored": restored, "catalogue_sha256": row["sha256"],
          "downloaded_sha256": digest, "bytes_equal_to_backup": identical})
    check(identical and digest == row["sha256"], "Restore failed")


def audit():
    with connect() as db:
        totals = db.execute(
            "SELECT count(*) AS accounts, sum(balance) AS total, min(balance) AS minimum "
            "FROM accounts WHERE run_id=%s", (settings.run_id,)).fetchone()
        invalid = db.execute("""
            SELECT t.transfer_id FROM transfers t LEFT JOIN ledger_entries l USING(transfer_id)
            WHERE t.run_id=%s GROUP BY t.transfer_id, t.from_account, t.to_account, t.amount
            HAVING count(l.entry_id)<>2 OR
                count(*) FILTER (WHERE l.direction='DEBIT' AND l.account_id=t.from_account
                    AND l.amount=t.amount)<>1 OR
                count(*) FILTER (WHERE l.direction='CREDIT' AND l.account_id=t.to_account
                    AND l.amount=t.amount)<>1
        """, (settings.run_id,)).fetchall()
        counts = db.execute("""
            SELECT count(*) AS transfers, count(j.job_id) FILTER (WHERE j.status='VERIFIED')
                AS verified_receipts FROM transfers t LEFT JOIN files f USING(transfer_id)
                LEFT JOIN backup_jobs j USING(file_id) WHERE t.run_id=%s
        """, (settings.run_id,)).fetchone()
    show({"run_id": settings.run_id, **totals, **counts, "invalid_journals": invalid})
    check(not invalid and (totals["minimum"] or 0) >= 0, "Reconciliation failed")


def bucket():
    try:
        s3.head_bucket(Bucket=settings.s3_bucket)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
        s3.create_bucket(Bucket=settings.s3_bucket)
    s3.head_bucket(Bucket=settings.s3_bucket)
    show({"run_id": settings.run_id, "bucket": settings.s3_bucket, "signed_head": 200})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["bucket", "accounts", "pay", "repeat", "race",
                                         "receipt", "lose", "restore", "audit", "upload", "job"])
    parser.add_argument("ids", nargs="*", type=uuid.UUID)
    args = parser.parse_args()
    ids = [str(item) for item in args.ids]
    if args.action == "bucket":
        bucket()
    elif args.action == "accounts":
        show(create_accounts())
    elif args.action in ("pay", "repeat"):
        payment(*ids, replay=args.action == "repeat")
    elif args.action == "race":
        race(*ids)
    elif args.action == "receipt":
        receipt(*ids)
    elif args.action == "lose":
        lose(*ids)
    elif args.action == "restore":
        restore(*ids)
    elif args.action == "audit":
        audit()
    elif args.action == "upload":
        show(api("/files?owner_name=Aron", files={"file": ("lease.txt", settings.run_id.encode())}))
    elif args.action == "job":
        show(lookup(*ids))


if __name__ == "__main__":
    main()
